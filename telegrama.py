"""Conexión con Telegram: avisos salientes, comandos y botones.

Decisiones de seguridad:
  - El token y los IDs autorizados solo llegan por variables de entorno (.env),
    nunca por config.ini, que se publica en el repositorio.
  - Se usa long-polling (getUpdates) en vez de webhook: no hay que exponer
    ningún puerto ni aceptar conexiones entrantes de Internet.
  - Un update solo se procesa si es un mensaje o una pulsación de botón en un
    chat privado cuyo remitente está en la lista blanca. Lo demás se descarta sin leer el texto y sin
    responder: contestar confirmaría a un desconocido que el bot está vivo.
  - Configuración incompleta o mal escrita = Telegram desactivado (falla en
    cerrado), nunca «aceptar a cualquiera».
  - El token va en la URL de la API; los errores que se registran nunca la
    incluyen.
  - Antes de ejecutar un botón que cambia algo se confirma su update. Si no, al
    reiniciar el propio DockerManager Telegram lo entregaría de nuevo al
    arrancar y entraría en un bucle de reinicios.

Este módulo solo sabe hablar con Telegram. Qué se avisa y qué responden los
comandos lo decide avisos.py; el menú de botones, menuTelegram.py.
"""

import html
import json
import logging
import queue
import re
import threading
import time
from typing import Any, Callable, NamedTuple, Protocol, Sequence
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)

urlApi = "https://api.telegram.org"
patronToken = re.compile(r"^\d{5,16}:[A-Za-z0-9_-]{30,64}$")

# Límite de sendMessage. Se recorta antes para no rozarlo.
maxCaracteres = 4000
# getUpdates con 20 mensajes cabe de sobra; el tope es por si la respuesta no es la esperada.
maxBytesRespuesta = 1024 * 1024
maxActualizacionesPorPeticion = 20

# Si Telegram pide esperar más que esto (flood control), se descarta el aviso:
# retener el hilo varios minutos atrasaría todos los demás.
maxEsperaReintentoSegundos = 60
esperaMinimaErrorSegundos = 5
esperaMaximaErrorSegundos = 300
intervaloRegistroDescartadosSegundos = 60
# Long-polling (30 s) más el timeout de la petición, con margen.
esperaRelevoSegundos = 50
# Cada acción de un botón ocupa un hilo mientras Docker responde.
maxAccionesSimultaneas = 5

# Tipos de update que se piden. Telegram ni siquiera envía los demás.
tiposActualizacion = ["message", "callback_query"]
# Un botón con este prefijo abre un mensaje nuevo en vez de editar el suyo.
prefijoMensajeNuevo = "+"
maxCaracteresLinea = 300

categoriasValidas = frozenset({"sistema", "contenedores", "seguridad", "actualizaciones", "recursos", "logs", "copias"})

# Lo primero del mensaje, para que se vea en la notificación del móvil.
marcasCriticidad = {"critico": "🔴 Crítico", "error": "🟠 Error", "advertencia": "🟡 Advertencia", "info": "🔵 Info"}

Boton = tuple[str, str]  # (texto, dato que devuelve Telegram al pulsarlo; 64 bytes como máximo)
Teclado = list[list[Boton]]  # filas de botones


class AvisoEnviado(NamedTuple):
    """Un aviso que ya se ha intentado enviar, para el historial del panel."""

    categoria: str
    texto: str  # sin etiquetas HTML
    entregados: int
    destinatarios: int
    criticidad: str = ""  # vacía si se deduce del texto (ver avisos.criticidad)


class Respuesta(NamedTuple):
    """Mensaje HTML con sus botones."""

    texto: str
    teclado: Teclado


Comandos = dict[str, Callable[[], str | Respuesta]]


class ManejadorPulsaciones(Protocol):
    """Lo que ``Receptor`` necesita del menú de botones."""

    def esAccion(self, datos: str) -> bool:
        """Si el botón cambia algo (y no solo consulta)."""

    def textoEnCurso(self, datos: str) -> str:
        """Texto mostrado mientras se ejecuta una acción."""

    def atender(self, datos: str) -> Respuesta:
        """Ejecuta lo que pide el botón y devuelve la pantalla resultante."""


class ErrorTelegram(Exception):
    """Fallo al llamar a la Bot API.

    Attributes:
        reintentarEn: Segundos que Telegram pide esperar (HTTP 429), o None.
        codigo: Código HTTP, o None si no hubo respuesta.
    """

    def __init__(self, mensaje: str, reintentarEn: float | None = None, codigo: int | None = None) -> None:
        super().__init__(mensaje)
        self.reintentarEn = reintentarEn
        self.codigo = codigo


class ConfiguracionInvalida(ValueError):
    """Token, IDs o categorías de Telegram mal configurados."""


def parsearIds(texto: str) -> frozenset[int]:
    """Convierte la lista de IDs autorizados del entorno en un conjunto.

    Solo se admiten IDs de usuario (positivos). Los negativos son grupos o
    canales, y un grupo autorizado daría acceso a todos sus miembros.

    Args:
        texto: IDs separados por comas, por ejemplo ``"123456789, 987654321"``.

    Returns:
        Conjunto de IDs. Vacío si el texto está vacío.

    Raises:
        ConfiguracionInvalida: Si algún valor no es un entero positivo.
    """
    ids: set[int] = set()
    for posicion, parte in enumerate(texto.split(","), start=1):
        parte = parte.strip()
        if not parte:
            continue
        # No se repite el valor en el mensaje: si alguien pega aquí el token
        # por error, acabaría en los logs.
        if not parte.isdigit() or int(parte) <= 0:
            raise ConfiguracionInvalida(
                f"TELEGRAM_IDS_PERMITIDOS: el valor {posicion} no es un ID de usuario (entero positivo)")
        ids.add(int(parte))
    return frozenset(ids)


def parsearCategorias(texto: str) -> frozenset[str]:
    """Convierte la lista de categorías de config.ini en un conjunto.

    Args:
        texto: Categorías separadas por comas.

    Returns:
        Conjunto de categorías válidas.

    Raises:
        ConfiguracionInvalida: Si alguna categoría no existe.
    """
    categorias = {parte.strip().lower() for parte in texto.split(",") if parte.strip()}
    desconocidas = categorias - categoriasValidas
    if desconocidas:
        raise ConfiguracionInvalida(
            f"[telegram] notificar: categorías desconocidas {sorted(desconocidas)}; "
            f"válidas: {sorted(categoriasValidas)}")
    return frozenset(categorias)


def escapar(valor: object) -> str:
    """Escapa un valor para insertarlo en un mensaje con ``parse_mode=HTML``."""
    return html.escape(str(valor), quote=False)


def recortar(texto: str, limite: int = maxCaracteres) -> str:
    """Recorta un mensaje al límite de Telegram sin partir una línea.

    Los mensajes abren y cierran sus etiquetas HTML en la misma línea, así que
    cortar por un salto de línea nunca deja una etiqueta o entidad a medias
    (Telegram rechazaría el mensaje entero).

    Args:
        texto: Mensaje completo.
        limite: Número máximo de caracteres.

    Returns:
        El texto original si cabe; si no, las líneas que caben más una marca.
    """
    if len(texto) <= limite:
        return texto
    marca = "\n[mensaje recortado]"
    corte = texto.rfind("\n", 0, limite - len(marca))
    if corte <= 0:
        # Una única línea enorme: sin saltos no hay corte seguro para el HTML.
        return escapar(html.unescape(texto)[: limite // 2]) + marca
    return texto[:corte] + marca


def _longitudTelegram(texto: str) -> int:
    # Telegram cuenta unidades UTF-16, no caracteres.
    return len(texto.encode("utf-16-le", errors="replace")) // 2


def bloquePre(lineas: list[str], limite: int = 3000) -> str:
    """Monta un bloque ``<pre>`` con las últimas líneas que caben.

    El bloque ocupa varias líneas, así que ``recortar`` lo dejaría sin cerrar
    y Telegram rechazaría el mensaje: hay que ajustarlo antes de montarlo.

    Args:
        lineas: Líneas sin escapar, de la más antigua a la más reciente.
        limite: Longitud máxima del contenido.

    Returns:
        El HTML del bloque. Si no cabe todo se descartan las más antiguas.
    """
    elegidas: list[str] = []
    ocupado = 0
    for linea in reversed(lineas):
        limpia = "".join(c for c in linea.replace("\t", "    ") if c.isprintable())
        if len(limpia) > maxCaracteresLinea:
            limpia = limpia[:maxCaracteresLinea] + "..."
        escapada = escapar(limpia)
        ocupado += _longitudTelegram(escapada) + 1
        if ocupado > limite and elegidas:
            break
        elegidas.append(escapada)
    return "<pre>" + "\n".join(reversed(elegidas)) + "</pre>"


def _marcado(teclado: Teclado) -> dict[str, Any]:
    return {"inline_keyboard": [[{"text": texto, "callback_data": datos} for texto, datos in fila]
                                for fila in teclado]}


class ClienteTelegram:
    """Adapter mínimo sobre la Bot API con urllib.

    Se usa la librería estándar porque solo hacen falta dos métodos y así no se
    añade ninguna dependencia.

    Args:
        token: Token del bot (``<id>:<clave>``).
        timeout: Segundos máximos de cada petición.
        abrir: Función compatible con ``urllib.request.urlopen`` (inyectable en tests).

    Raises:
        ConfiguracionInvalida: Si el token no tiene el formato esperado. Se
            valida porque va dentro de la ruta de la URL.
    """

    def __init__(self, token: str, timeout: float, abrir: Callable[..., Any] = urlopen) -> None:
        if not patronToken.match(token):
            raise ConfiguracionInvalida("TELEGRAM_BOT_TOKEN no tiene el formato <id>:<clave> que da @BotFather")
        self._token = token
        self._timeout = timeout
        self._abrir = abrir

    def llamar(self, metodo: str, datos: dict, timeout: float | None = None) -> Any:
        """Llama a un método de la Bot API.

        Args:
            metodo: Nombre del método (``sendMessage``, ``getUpdates``...).
            datos: Parámetros, enviados como JSON.
            timeout: Timeout de esta llamada; por defecto el del cliente.

        Returns:
            El campo ``result`` de la respuesta.

        Raises:
            ErrorTelegram: Si no hay respuesta o Telegram la rechaza.
        """
        peticion = Request(
            f"{urlApi}/bot{self._token}/{metodo}",
            data=json.dumps(datos).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self._abrir(peticion, timeout=timeout or self._timeout) as respuesta:
                cuerpo = json.loads(respuesta.read(maxBytesRespuesta).decode("utf-8"))
        except HTTPError as error:
            # `from None`: HTTPError guarda la URL, que contiene el token.
            raise self._errorHttp(metodo, error) from None
        except (TimeoutError, URLError, OSError, ValueError) as error:
            raise ErrorTelegram(f"{metodo}: sin respuesta válida de Telegram ({self._ocultar(error)})") from None
        if not isinstance(cuerpo, dict) or not cuerpo.get("ok"):
            descripcion = cuerpo.get("description") if isinstance(cuerpo, dict) else None
            raise ErrorTelegram(f"{metodo}: Telegram respondió un error ({self._ocultar(descripcion)})")
        return cuerpo.get("result")

    def enviarMensaje(self, chatId: int, texto: str, teclado: Teclado | None = None) -> None:
        """Envía un mensaje HTML a un chat, con botones si se indican.

        Raises:
            ErrorTelegram: Si el envío falla.
        """
        self.llamar("sendMessage", self._datosMensaje(chatId, texto, teclado))

    def editarMensaje(self, chatId: int, idMensaje: int, texto: str, teclado: Teclado | None = None) -> None:
        """Sustituye el texto y los botones de un mensaje del bot.

        Raises:
            ErrorTelegram: Si Telegram rechaza la edición.
        """
        try:
            self.llamar("editMessageText", {**self._datosMensaje(chatId, texto, teclado), "message_id": idMensaje})
        except ErrorTelegram as error:
            # Pulsar «Actualizar» sin que haya cambiado nada no es un fallo.
            if "message is not modified" not in str(error):
                raise

    def responderPulsacion(self, idPulsacion: str) -> None:
        """Da por recibida una pulsación (quita el indicador de carga del botón).

        Raises:
            ErrorTelegram: Si la pulsación ha caducado o no hay conexión.
        """
        self.llamar("answerCallbackQuery", {"callback_query_id": idPulsacion})

    def publicarComandos(self, chatId: int, comandos: Sequence[tuple[str, str]]) -> None:
        """Define los comandos que Telegram sugiere al escribir ``/`` en un chat.

        Se definen por chat y no para todo el mundo: un desconocido que abra
        el bot no debe ver qué sabe hacer.

        Args:
            chatId: Chat privado en el que se sugieren.
            comandos: Pares (nombre sin barra, descripción).

        Raises:
            ErrorTelegram: Si el usuario aún no ha abierto el chat o no hay conexión.
        """
        self.llamar("setMyCommands", {
            "commands": [{"command": nombre, "description": descripcion} for nombre, descripcion in comandos],
            "scope": {"type": "chat", "chat_id": chatId},
        })

    def confirmarActualizaciones(self, offset: int) -> None:
        """Marca como recibidos los updates anteriores a ``offset``.

        Solo se puede llamar desde el hilo de recepción: dos ``getUpdates`` a
        la vez dan HTTP 409. Los posteriores no se pierden.

        Raises:
            ErrorTelegram: Si la petición falla.
        """
        self.llamar("getUpdates", {"offset": offset, "timeout": 0, "limit": 1,
                                   "allowed_updates": tiposActualizacion})

    @staticmethod
    def _datosMensaje(chatId: int, texto: str, teclado: Teclado | None) -> dict[str, Any]:
        datos: dict[str, Any] = {
            "chat_id": chatId,
            "text": recortar(texto),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if teclado:
            datos["reply_markup"] = _marcado(teclado)
        return datos

    def obtenerBot(self) -> str:
        """Comprueba el token con ``getMe``.

        Returns:
            El usuario del bot (sin ``@``).

        Raises:
            ErrorTelegram: Si Telegram rechaza el token o no responde.
        """
        resultado = self.llamar("getMe", {})
        if not isinstance(resultado, dict) or not resultado.get("is_bot"):
            raise ErrorTelegram("getMe: la respuesta no corresponde a un bot")
        return str(resultado.get("username") or "")

    def obtenerActualizaciones(self, offset: int | None, esperaSegundos: int) -> list[dict]:
        """Long-polling de mensajes y pulsaciones nuevos.

        Args:
            offset: ID del primer update que interesa; confirma los anteriores.
            esperaSegundos: Cuánto mantiene Telegram la conexión abierta si no hay nada.

        Returns:
            Lista de updates (puede estar vacía).

        Raises:
            ErrorTelegram: Si la petición falla.
        """
        datos: dict[str, Any] = {
            "timeout": esperaSegundos,
            "limit": maxActualizacionesPorPeticion,
            "allowed_updates": tiposActualizacion,
        }
        if offset is not None:
            datos["offset"] = offset
        resultado = self.llamar("getUpdates", datos, timeout=esperaSegundos + self._timeout)
        return resultado if isinstance(resultado, list) else []

    def _errorHttp(self, metodo: str, error: HTTPError) -> ErrorTelegram:
        descripcion, reintentarEn = None, None
        try:
            cuerpo = json.loads(error.read(maxBytesRespuesta).decode("utf-8"))
            descripcion = cuerpo.get("description")
            reintentarEn = (cuerpo.get("parameters") or {}).get("retry_after")
        except (OSError, ValueError, AttributeError):
            pass  # cuerpo ilegible: basta con el código HTTP
        finally:
            error.close()
        return ErrorTelegram(f"{metodo}: HTTP {error.code} ({self._ocultar(descripcion)})",
                             reintentarEn=reintentarEn, codigo=error.code)

    def _ocultar(self, valor: object) -> str:
        return str(valor).replace(self._token, "<token>")


def textoPlano(texto: str) -> str:
    """Quita el formato HTML de un mensaje y deshace el escapado de ``escapar``."""
    return html.unescape(re.sub(r"</?[a-z][^<>]*>", "", texto))


class Notificador:
    """Cola de avisos salientes con un hilo que los envía.

    Quien avisa (una petición HTTP, el hilo de eventos de Docker) nunca espera
    a la red: deja el texto en la cola y sigue. La cola es acotada y los
    avisos repetidos dentro de una ventana se ignoran, para que un contenedor
    en bucle de reinicios no inunde el chat ni la memoria.

    Args:
        cliente: Cliente de la Bot API.
        destinatarios: IDs de chat que reciben los avisos.
        maxCola: Avisos pendientes como máximo; los que no caben se cuentan y se descartan.
        ventanaDuplicados: Segundos durante los que un aviso con la misma clave no se repite.
        intervaloEnvio: Pausa entre mensajes (Telegram limita a ~1 mensaje/s por chat).
        reloj: Fuente de tiempo monotónico (inyectable en tests).
        alEnviar: Recibe cada aviso después de intentar su envío, haya llegado o no.
    """

    def __init__(self, cliente: ClienteTelegram, destinatarios: frozenset[int], maxCola: int = 100,
                 ventanaDuplicados: float = 300.0, intervaloEnvio: float = 1.0,
                 reloj: Callable[[], float] = time.monotonic,
                 alEnviar: Callable[[AvisoEnviado], None] | None = None) -> None:
        self._cliente = cliente
        self._alEnviar = alEnviar
        self._destinatarios = destinatarios
        self._cola: queue.Queue[tuple] = queue.Queue(maxsize=maxCola)
        self._ventana = ventanaDuplicados
        self._intervalo = intervaloEnvio
        self._reloj = reloj
        self._recientes: dict[str, float] = {}
        self._descartados = 0
        self._cerrojo = threading.Lock()
        self._parada = threading.Event()
        self._hilo: threading.Thread | None = None

    def notificar(self, texto: str, clave: str | None = None, teclado: Teclado | None = None,
                  categoria: str = "", criticidad: str = "") -> bool:
        """Encola un aviso sin bloquear.

        Args:
            texto: Mensaje HTML (los valores dinámicos ya escapados con ``escapar``).
            clave: Identifica avisos equivalentes para no repetirlos; por defecto el propio texto.
            teclado: Botones que acompañan al aviso.
            categoria: Con la que se guarda en el historial.
            criticidad: Encabeza el mensaje y se guarda en el historial. Vacía, el mensaje no la muestra.

        Returns:
            True si se encoló; False si era un duplicado o la cola estaba llena.
        """
        clave = clave or texto
        with self._cerrojo:
            ahora = self._reloj()
            self._recientes = {k: t for k, t in self._recientes.items() if ahora - t < self._ventana}
            if clave in self._recientes:
                return False
            try:
                self._cola.put_nowait((categoria, criticidad, texto, teclado) if teclado else (categoria, criticidad, texto))
            except queue.Full:
                self._descartados += 1
                return False
            self._recientes[clave] = ahora
            return True

    def enviarSiguiente(self, espera: float | None = None) -> bool:
        """Saca un aviso de la cola y lo envía a todos los destinatarios.

        Args:
            espera: Segundos a esperar si la cola está vacía (None = sin límite).

        Returns:
            True si había un aviso; False si la cola seguía vacía.
        """
        try:
            categoria, criticidad, texto, *extra = self._cola.get(timeout=espera)
        except queue.Empty:
            return False
        with self._cerrojo:
            descartados, self._descartados = self._descartados, 0
        if descartados:
            texto += f"\n\n<i>{descartados} avisos descartados por exceso de mensajes.</i>"
        # En el historial va aparte: el panel la enseña a su manera.
        marca = marcasCriticidad.get(criticidad)
        mensaje = f"{marca} · {texto}" if marca else texto
        entregados = sum([self._enviarA(chatId, mensaje, *extra) for chatId in self._destinatarios])
        self._anotar(AvisoEnviado(categoria, textoPlano(recortar(texto)), entregados, len(self._destinatarios),
                                  criticidad))
        return True

    def _anotar(self, aviso: AvisoEnviado) -> None:
        if self._alEnviar is None:
            return
        try:
            self._alEnviar(aviso)
        except Exception:
            # Sin historial se sigue avisando: el hilo de envío no puede caer.
            logger.exception("No se pudo guardar un aviso de Telegram en el historial")

    def iniciar(self) -> None:
        """Arranca el hilo de envío (daemon)."""
        self._hilo = threading.Thread(target=self._bucle, name="telegram-envio", daemon=True)
        self._hilo.start()

    def detener(self) -> None:
        """Pide al hilo que termine tras enviar lo que quede en la cola."""
        self._parada.set()

    def _bucle(self) -> None:
        while not self._parada.is_set():
            # Espera acotada para poder ver la señal de parada aunque no haya avisos.
            if self.enviarSiguiente(espera=1.0):
                self._parada.wait(self._intervalo)
        # Al reconfigurar desde la web, el aviso de cambio va por el servicio
        # que se detiene: sin vaciar la cola se perdería.
        while self.enviarSiguiente(espera=0):
            pass

    def _enviarA(self, chatId: int, *mensaje: Any) -> bool:
        try:
            self._cliente.enviarMensaje(chatId, *mensaje)
            return True
        except ErrorTelegram as error:
            if not error.reintentarEn or error.reintentarEn > maxEsperaReintentoSegundos:
                logger.warning("No se pudo enviar un aviso por Telegram: %s", error)
                return False
            self._parada.wait(error.reintentarEn)
        try:
            self._cliente.enviarMensaje(chatId, *mensaje)
            return True
        except ErrorTelegram as error:
            logger.warning("No se pudo enviar un aviso por Telegram tras reintentar: %s", error)
            return False


def mensajeAutorizado(actualizacion: dict, idsPermitidos: frozenset[int]) -> dict | None:
    """Devuelve el mensaje solo si viene de un usuario autorizado por chat privado.

    El remitente se comprueba antes de mirar nada más: de un update no
    autorizado no se lee ni el texto.

    Args:
        actualizacion: Update tal como lo devuelve ``getUpdates``.
        idsPermitidos: Lista blanca de IDs de usuario.

    Returns:
        El mensaje, o None si hay que descartarlo.
    """
    mensaje = actualizacion.get("message")
    if not isinstance(mensaje, dict):
        return None
    return mensaje if _remitenteAutorizado(mensaje.get("from"), mensaje.get("chat"), idsPermitidos) else None


def pulsacionAutorizada(actualizacion: dict, idsPermitidos: frozenset[int]) -> dict | None:
    """Devuelve la pulsación de un botón solo si es de un usuario autorizado en su chat privado.

    Args:
        actualizacion: Update tal como lo devuelve ``getUpdates``.
        idsPermitidos: Lista blanca de IDs de usuario.

    Returns:
        El ``callback_query``, o None si hay que descartarlo.
    """
    pulsacion = actualizacion.get("callback_query")
    if not isinstance(pulsacion, dict):
        return None
    mensaje = pulsacion.get("message")
    if not isinstance(mensaje, dict):
        return None
    # Quien pulsa es el «from» de la pulsación; el del mensaje es el propio bot.
    return pulsacion if _remitenteAutorizado(pulsacion.get("from"), mensaje.get("chat"), idsPermitidos) else None


def _remitenteAutorizado(remitente: Any, chat: Any, idsPermitidos: frozenset[int]) -> bool:
    if not isinstance(remitente, dict):
        return False
    idRemitente = remitente.get("id")
    # type() y no isinstance(): True es un int y valdría como ID 1.
    if type(idRemitente) is not int or idRemitente not in idsPermitidos:
        return False
    if remitente.get("is_bot"):
        return False
    # Solo chat privado con el propio usuario: en un grupo responderíamos
    # delante de todos los miembros.
    return isinstance(chat, dict) and chat.get("type") == "private" and chat.get("id") == idRemitente


def extraerComando(texto: str) -> str:
    """Normaliza ``"/Estado@MiBot argumentos"`` a ``"/estado"``."""
    partes = texto.strip().split(maxsplit=1)
    if not partes:
        return ""
    return partes[0].split("@", 1)[0].lower()


class Receptor:
    """Recibe mensajes y pulsaciones por long-polling y atiende los autorizados.

    Args:
        cliente: Cliente de la Bot API.
        idsPermitidos: Lista blanca de IDs de usuario.
        comandos: ``{"/comando": función sin argumentos}``, que devuelve el texto HTML o una ``Respuesta``.
            Debe incluir ``"/ayuda"``, que responde a los comandos desconocidos.
        esperaSegundos: Duración del long-polling.
        antiguedadMaxima: Los mensajes más viejos se ignoran (enviados mientras
            la app estaba parada).
        reloj: Fuente de tiempo Unix (inyectable en tests).
        menu: Atiende los botones; sin él las pulsaciones se ignoran.
        comandosVisibles: Pares (nombre, descripción) que Telegram sugiere al escribir ``/``.
    """

    def __init__(self, cliente: ClienteTelegram, idsPermitidos: frozenset[int], comandos: Comandos,
                 esperaSegundos: int = 30, antiguedadMaxima: float = 300.0,
                 reloj: Callable[[], float] = time.time, menu: ManejadorPulsaciones | None = None,
                 comandosVisibles: Sequence[tuple[str, str]] = ()) -> None:
        if "/ayuda" not in comandos:
            raise ValueError("Los comandos deben incluir /ayuda")
        self._cliente = cliente
        self._ids = idsPermitidos
        self._comandos = comandos
        self._espera = esperaSegundos
        self._antiguedadMaxima = antiguedadMaxima
        self._reloj = reloj
        self._menu = menu
        self._comandosVisibles = comandosVisibles
        self._sinComandosPublicados = set(idsPermitidos) if comandosVisibles else set()
        self._accionesEnCurso: set[str] = set()
        self._cerrojoAcciones = threading.Lock()
        self._offset: int | None = None
        self._descartados = 0
        self._ultimoRegistro = 0.0
        self._parada = threading.Event()
        self._hilo: threading.Thread | None = None

    @property
    def offset(self) -> int | None:
        """Siguiente update que se pedirá a Telegram."""
        return self._offset

    def procesar(self, actualizaciones: list[dict]) -> None:
        """Atiende un lote de updates.

        El offset avanza también con los descartados: si no, Telegram los
        devolvería en cada petición.

        Args:
            actualizaciones: Lista devuelta por ``getUpdates``.
        """
        for actualizacion in actualizaciones:
            if not isinstance(actualizacion, dict):
                continue
            idActualizacion = actualizacion.get("update_id")
            if type(idActualizacion) is int:
                self._offset = max(self._offset or 0, idActualizacion + 1)
            pulsacion = pulsacionAutorizada(actualizacion, self._ids)
            if pulsacion is not None:
                self._atenderPulsacion(pulsacion)
                continue
            mensaje = mensajeAutorizado(actualizacion, self._ids)
            if mensaje is None:
                self._registrarDescartado(actualizacion)
                continue
            fecha = mensaje.get("date")
            if type(fecha) is not int or self._reloj() - fecha > self._antiguedadMaxima:
                continue
            # Al arrancar falla si el usuario aún no había abierto el chat.
            self._publicarComandos(mensaje["from"]["id"])
            self._atender(mensaje)

    def iniciar(self) -> None:
        """Arranca el hilo de long-polling (daemon)."""
        self._hilo = threading.Thread(target=self._bucle, name="telegram-recepcion", daemon=True)
        self._hilo.start()

    def detener(self) -> None:
        """Pide al hilo que termine al acabar la petición en curso."""
        self._parada.set()

    def esperarFin(self, timeout: float) -> None:
        """Espera a que el hilo termine (como mucho ``timeout`` segundos)."""
        if self._hilo is not None:
            self._hilo.join(timeout)

    def _publicarComandos(self, idUsuario: int) -> None:
        if idUsuario not in self._sinComandosPublicados:
            return
        try:
            self._cliente.publicarComandos(idUsuario, self._comandosVisibles)
            self._sinComandosPublicados.discard(idUsuario)
        except ErrorTelegram as error:
            logger.warning("Telegram: no se pudo publicar la lista de comandos (se reintenta con su próximo "
                           "mensaje): %s", error)

    def _bucle(self) -> None:
        for idUsuario in self._ids:
            self._publicarComandos(idUsuario)
        espera = esperaMinimaErrorSegundos
        while not self._parada.is_set():
            try:
                actualizaciones = self._cliente.obtenerActualizaciones(self._offset, self._espera)
                # El long-polling puede volver después de detenerlo (p. ej. al
                # quitar un ID desde la web): ese lote ya no se atiende con la
                # lista blanca antigua. Lo recoge el receptor nuevo.
                if self._parada.is_set():
                    return
                self.procesar(actualizaciones)
                espera = esperaMinimaErrorSegundos
            except ErrorTelegram as error:
                # 409 = hay otra instancia leyendo con el mismo token o un webhook activo.
                logger.warning("Telegram: %s. Reintento en %d s", error, espera)
                self._parada.wait(espera)
                espera = min(espera * 2, esperaMaximaErrorSegundos)

    def _atender(self, mensaje: dict) -> None:
        texto = mensaje.get("text")
        if not isinstance(texto, str):
            return
        comando = extraerComando(texto)
        manejador = self._comandos.get(comando, self._comandos["/ayuda"])
        try:
            respuesta = manejador()
        except Exception:
            # El manejador consulta Docker o el host; cualquier fallo se
            # registra y se contesta, pero no puede tumbar el hilo de recepción.
            logger.exception("Fallo al responder al comando de Telegram %s", comando)
            respuesta = "No se pudo obtener la información. Revisa los logs de DockerManager."
        argumentos = respuesta if isinstance(respuesta, Respuesta) else (respuesta,)
        self._responder(self._cliente.enviarMensaje, mensaje["chat"]["id"], *argumentos)

    @staticmethod
    def _responder(metodo: Callable[..., None], *argumentos: Any) -> None:
        try:
            metodo(*argumentos)
        except ErrorTelegram as error:
            logger.warning("No se pudo responder por Telegram: %s", error)

    def _atenderPulsacion(self, pulsacion: dict) -> None:
        datos = pulsacion.get("data")
        idMensaje = pulsacion["message"].get("message_id")
        if self._menu is None or not isinstance(datos, str) or type(idMensaje) is not int:
            return
        try:
            # Telegram rechaza las pulsaciones caducadas (hechas con la app
            # parada): si no la acepta, no se ejecuta nada.
            self._cliente.responderPulsacion(pulsacion.get("id"))
        except ErrorTelegram as error:
            logger.warning("Telegram: pulsación ignorada: %s", error)
            return
        chatId = pulsacion["from"]["id"]
        enMensajeNuevo = datos.startswith(prefijoMensajeNuevo)
        datos = datos.removeprefix(prefijoMensajeNuevo)
        if self._menu.esAccion(datos):
            self._iniciarAccion(chatId, idMensaje, datos)
            return
        pantalla = self._resolver(datos)
        if enMensajeNuevo:
            self._responder(self._cliente.enviarMensaje, chatId, *pantalla)
        else:
            self._responder(self._cliente.editarMensaje, chatId, idMensaje, *pantalla)

    def _iniciarAccion(self, chatId: int, idMensaje: int, datos: str) -> None:
        # En su propio hilo: Docker puede tardar y el bot debe seguir atendiendo.
        with self._cerrojoAcciones:
            # El doble toque de un botón no debe reiniciar dos veces.
            if datos in self._accionesEnCurso or len(self._accionesEnCurso) >= maxAccionesSimultaneas:
                return
            self._accionesEnCurso.add(datos)
        try:
            if self._offset is not None:
                self._cliente.confirmarActualizaciones(self._offset)
        except ErrorTelegram as error:
            self._terminarAccion(datos)
            logger.warning("Telegram: acción %s no ejecutada, no se pudo confirmar la pulsación: %s", datos, error)
            self._responder(self._cliente.editarMensaje, chatId, idMensaje,
                            "No se ha hecho nada: falló la conexión con Telegram. Vuelve a intentarlo.")
            return
        # WARNING porque es el nivel que se ve sin configurar logging: tiene
        # que quedar rastro de quién apagó o reinició un contenedor.
        logger.warning("Telegram: el usuario %d ejecuta %s", chatId, datos)
        self._responder(self._cliente.editarMensaje, chatId, idMensaje, self._menu.textoEnCurso(datos))
        threading.Thread(target=self._ejecutarAccion, args=(chatId, idMensaje, datos),
                         name="telegram-accion", daemon=True).start()

    def _ejecutarAccion(self, chatId: int, idMensaje: int, datos: str) -> None:
        try:
            pantalla = self._resolver(datos)
        finally:
            self._terminarAccion(datos)
        self._responder(self._cliente.editarMensaje, chatId, idMensaje, *pantalla)

    def _terminarAccion(self, datos: str) -> None:
        with self._cerrojoAcciones:
            self._accionesEnCurso.discard(datos)

    def _resolver(self, datos: str) -> Respuesta:
        try:
            return self._menu.atender(datos)
        except Exception:
            # Igual que en los comandos: un fallo no puede tumbar el hilo.
            logger.exception("Fallo al atender el botón de Telegram %s", datos)
            return Respuesta("No se pudo completar. Revisa los logs de DockerManager.", [])

    def _registrarDescartado(self, actualizacion: dict) -> None:
        # Se registra el ID (ayuda a configurar el propio) pero nunca el
        # contenido, y como mucho una línea por minuto para que nadie pueda
        # llenar los logs mandando mensajes.
        self._descartados += 1
        ahora = self._reloj()
        if ahora - self._ultimoRegistro < intervaloRegistroDescartadosSegundos:
            return
        mensaje = actualizacion.get("message") or actualizacion.get("callback_query")
        remitente = mensaje.get("from") if isinstance(mensaje, dict) else None
        idRemitente = remitente.get("id") if isinstance(remitente, dict) else None
        logger.warning("Telegram: %d mensajes descartados de remitentes no autorizados (último ID: %s)",
                       self._descartados, idRemitente if type(idRemitente) is int else "desconocido")
        self._descartados = 0
        self._ultimoRegistro = ahora


class ServicioTelegram:
    """Fachada que une notificador, receptor y el filtro por categorías.

    Args:
        notificador: Cola de avisos salientes.
        receptor: Receptor de comandos.
        categorias: Categorías de aviso activadas en config.ini.
    """

    def __init__(self, notificador: Notificador, receptor: Receptor, categorias: frozenset[str]) -> None:
        self._notificador = notificador
        self._receptor = receptor
        self._categorias = categorias

    def acepta(self, categoria: str) -> bool:
        """Indica si una categoría de avisos está activada."""
        return categoria in self._categorias

    def avisar(self, categoria: str, texto: str, clave: str | None = None, teclado: Teclado | None = None,
               criticidad: str = "") -> bool:
        """Encola un aviso si su categoría está activada.

        Args:
            categoria: Una de ``categoriasValidas``.
            texto: Mensaje HTML con los valores dinámicos escapados.
            clave: Clave de deduplicación (ver ``Notificador.notificar``).
            teclado: Botones que acompañan al aviso.
            criticidad: Ver ``Notificador.notificar``.

        Returns:
            True si se encoló.
        """
        if not self.acepta(categoria):
            return False
        return self._notificador.notificar(texto, clave, teclado, categoria, criticidad)

    def enviarPrueba(self, texto: str) -> bool:
        """Encola un mensaje de prueba sin filtrar por categoría.

        La prueba tiene que llegar aunque todas las categorías estén apagadas:
        lo que comprueba es la conexión, no la selección de avisos.

        Args:
            texto: Mensaje HTML con los valores dinámicos escapados.

        Returns:
            True si se encoló; False si la cola estaba llena o era un duplicado.
        """
        return self._notificador.notificar(texto, categoria="prueba")

    def notificarSiempre(self, texto: str, clave: str | None = None, criticidad: str = "") -> bool:
        """Encola un aviso sin filtrar por categoría (cambios de la propia configuración)."""
        return self._notificador.notificar(texto, clave, categoria="seguridad", criticidad=criticidad)

    def iniciar(self, anterior: "ServicioTelegram | None" = None) -> None:
        """Arranca los hilos de envío y recepción.

        Args:
            anterior: Servicio que se acaba de detener al reconfigurar. Dos
                lectores con el mismo token se pisan (HTTP 409), así que el
                receptor nuevo espera en segundo plano a que el anterior
                termine su long-polling.
        """
        self._notificador.iniciar()
        if anterior is None:
            self._receptor.iniciar()
            return

        def iniciarTrasAnterior() -> None:
            anterior._receptor.esperarFin(esperaRelevoSegundos)
            self._receptor.iniciar()

        threading.Thread(target=iniciarTrasAnterior, name="telegram-relevo", daemon=True).start()

    def detener(self) -> None:
        """Pide a los hilos que terminen."""
        self._notificador.detener()
        self._receptor.detener()


def construir(token: str, idsTexto: str, categoriasTexto: str, comandos: Comandos,
              timeout: float, menu: ManejadorPulsaciones | None = None,
              comandosVisibles: Sequence[tuple[str, str]] = (),
              alEnviar: Callable[[AvisoEnviado], None] | None = None) -> ServicioTelegram | None:
    """Factory: crea el servicio a partir de la configuración, o None si queda desactivado.

    Cualquier dato que falte o no sea válido desactiva Telegram entero, con un
    mensaje en el log que dice por qué.

    Args:
        token: Valor de ``TELEGRAM_BOT_TOKEN``.
        idsTexto: Valor de ``TELEGRAM_IDS_PERMITIDOS``.
        categoriasTexto: ``[telegram] notificar`` de config.ini.
        comandos: Comandos de texto (ver ``Receptor``).
        timeout: Timeout de las peticiones a la Bot API.
        menu: Atiende los botones (ver ``Receptor``).
        comandosVisibles: Comandos que Telegram sugiere al escribir ``/`` (ver ``Receptor``).
        alEnviar: Recibe cada aviso enviado (ver ``Notificador``).

    Returns:
        El servicio sin arrancar, o None.
    """
    if not token and not idsTexto:
        logger.info("Telegram desactivado: TELEGRAM_BOT_TOKEN y TELEGRAM_IDS_PERMITIDOS no están definidos")
        return None
    if not token or not idsTexto:
        logger.warning("Telegram desactivado: hacen falta TELEGRAM_BOT_TOKEN y TELEGRAM_IDS_PERMITIDOS")
        return None
    try:
        ids = parsearIds(idsTexto)
        categorias = parsearCategorias(categoriasTexto)
        cliente = ClienteTelegram(token, timeout)
    except ConfiguracionInvalida as error:
        logger.error("Telegram desactivado: %s", error)
        return None
    if not ids:
        logger.warning("Telegram desactivado: TELEGRAM_IDS_PERMITIDOS no contiene ningún ID")
        return None
    logger.info("Telegram activado para %d usuario(s); avisos: %s", len(ids), ", ".join(sorted(categorias)))
    receptor = Receptor(cliente, ids, comandos, menu=menu, comandosVisibles=comandosVisibles)
    return ServicioTelegram(Notificador(cliente, ids, alEnviar=alEnviar), receptor, categorias)
