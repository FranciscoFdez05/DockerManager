"""Tests del menú de botones de Telegram y de los avisos de errores en logs (sin red ni Docker)."""

import os
import re
import sys
import threading

import docker.errors
import pytest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)

import avisos  # noqa: E402
import menuTelegram  # noqa: E402
import telegrama  # noqa: E402

USUARIO = 111111
AHORA = 1_800_000_000
ID_WEB = "a" * 64
ID_PROXY = "b" * 64
WEB, PROXY = ID_WEB[:12], ID_PROXY[:12]


# ── Fakes ─────────────────────────────────────────────────────────────────────
class ContenedorFalso:
    def __init__(self, idContenedor=ID_WEB, name="web", status="running", logs=b"", salud=None, error=None):
        self.id, self.name, self.status = idContenedor, name, status
        self._logs, self._error = logs, error
        self.llamadas = []
        self.opcionesLogs = {}
        self.attrs = {"State": {"StartedAt": "2026-01-01T00:00:00Z", "ExitCode": 3, "Health": salud},
                      "Config": {"Image": "nginx:1"}, "RestartCount": 2}

    def _accion(self, nombre, estado):
        if self._error:
            raise self._error
        self.llamadas.append(nombre)
        self.status = estado

    def start(self):
        self._accion("start", "running")

    def stop(self):
        self._accion("stop", "exited")

    def restart(self):
        self._accion("restart", "running")

    def unpause(self):
        self._accion("unpause", "running")

    def reload(self):
        pass

    def logs(self, **kwargs):
        self.opcionesLogs = kwargs
        return self._logs


class DockerFalso:
    def __init__(self, *contenedores):
        self._contenedores = contenedores
        self.containers = self

    def get(self, idContenedor):
        for contenedor in self._contenedores:
            if contenedor.id.startswith(idContenedor):
                return contenedor
        raise docker.errors.NotFound("no existe")


class ClienteFalso:
    """Cliente de Telegram que apunta en ``orden`` todo lo que se le pide."""

    def __init__(self, fallaAl=None):
        self.orden = []
        self.fallaAl = fallaAl

    def _anotar(self, metodo, *datos):
        if metodo == self.fallaAl:
            raise telegrama.ErrorTelegram(f"{metodo}: query is too old", codigo=400)
        self.orden.append((metodo, *datos))

    def enviarMensaje(self, chatId, texto, teclado=None):
        self._anotar("enviar", chatId, texto, teclado)

    def editarMensaje(self, chatId, idMensaje, texto, teclado=None):
        self._anotar("editar", chatId, idMensaje, texto, teclado)

    def responderPulsacion(self, idPulsacion):
        self._anotar("responder", idPulsacion)

    def confirmarActualizaciones(self, offset):
        self._anotar("confirmar", offset)

    def metodos(self):
        return [llamada[0] for llamada in self.orden]


def crearMenu(*contenedores, listado=()):
    cliente = DockerFalso(*contenedores)
    return menuTelegram.MenuContenedores(lambda: list(listado), lambda: cliente,
                                         lambda _id, nombre: nombre == "proxy")


def crearReceptor(cliente, menu):
    comandos = avisos.crearComandos("1.0", lambda: [], lambda: {}, menu.lista)
    return telegrama.Receptor(cliente, frozenset({USUARIO}), comandos, reloj=lambda: AHORA, menu=menu)


def pulsacion(datos, remitente=USUARIO, chatId=None, tipo="private", idUpdate=7):
    return {"update_id": idUpdate, "callback_query": {
        "id": "p1", "from": {"id": remitente, "is_bot": False}, "data": datos,
        "message": {"message_id": 50, "from": {"id": 999, "is_bot": True},
                    "chat": {"id": remitente if chatId is None else chatId, "type": tipo}}}}


def esperarAcciones():
    for hilo in threading.enumerate():
        if hilo.name == "telegram-accion":
            hilo.join(5)


def datosDe(respuesta):
    return [datos for fila in respuesta.teclado for _, datos in fila]


# ── Pantallas ─────────────────────────────────────────────────────────────────
def test_lista_pagina_y_ordena():
    listado = [{"id": f"{i:012x}", "name": f"c{i:02}", "status": "running"} for i in reversed(range(23))]
    menu = crearMenu(listado=listado)
    primera = menu.lista()
    assert primera.teclado[0][0] == ("c00 - en marcha", "ficha:000000000000")
    assert "lista:1" in datosDe(primera)
    assert len(menu.lista(2).teclado) == 3 + 2
    assert menu.lista(99) == menu.lista(2)  # página que ya no existe
    assert all(len(datos.encode()) <= 64 for datos in datosDe(primera))


def listadoConGrupos():
    def c(i, nombre, proyecto=None, **extra):
        return {"id": f"{i:012x}", "name": nombre, "project": proyecto, "status": "running", **extra}

    return [c(1, "PorfolioManager", "porfoliomanager"),
            c(2, "PorfolioManager-caddy", "porfoliomanager", health="unhealthy"),
            c(3, "permisos", "porfoliomanager", status="exited", finalizado=True),
            c(4, "osintelegrambot"), c(5, "web-a"), c(6, "web_b", status="exited")]


def test_lista_muestra_un_boton_por_grupo():
    respuesta = crearMenu(listado=listadoConGrupos()).lista()
    textos = [fila[0][0] for fila in respuesta.teclado]
    assert textos == ["osintelegrambot - en marcha", "porfoliomanager - 2/2 en marcha, 1 con fallos",
                      "web - 1/2 en marcha", "Actualizar"]
    assert respuesta.teclado[0][0][1] == "ficha:000000000004"  # un solo contenedor: directo a su ficha
    assert "4/5 en marcha" in respuesta.texto


def test_grupo_muestra_sus_contenedores_y_vuelve():
    menu = crearMenu(listado=listadoConGrupos())
    datos = menu.lista().teclado[1][0][1]
    assert not menu.esAccion(datos)
    respuesta = menu.atender(datos)
    assert [fila[0][0] for fila in respuesta.teclado[:-1]] == [
        "permisos - finalizado", "PorfolioManager - en marcha", "PorfolioManager-caddy - con fallos"]
    assert "lista:0" in datosDe(respuesta)


def test_grupo_largo_se_pagina():
    menu = crearMenu(listado=[{"id": f"{i:012x}", "name": f"app-{i:02}", "status": "running"} for i in range(12)])
    datos = menu.lista().teclado[0][0][1]
    siguiente = menu.atender(datos).teclado[-2][0][1]
    assert siguiente == f"{datos}.1" and len(siguiente.encode()) <= 64
    assert [fila[0][0] for fila in menu.atender(siguiente).teclado[:2]] == ["app-10 - en marcha", "app-11 - en marcha"]


def test_grupo_que_ya_no_existe_lleva_a_la_lista():
    menu = crearMenu(listado=listadoConGrupos())
    assert menu.atender("grupo:ffffffffffff") == menu.lista()


def test_ficha_vuelve_a_su_grupo():
    contenedor = ContenedorFalso(name="PorfolioManager")
    contenedor.attrs["Config"]["Labels"] = {menuTelegram.etiquetaProyecto: "porfoliomanager"}
    menu = crearMenu(contenedor, listado=listadoConGrupos())
    assert menu.lista().teclado[1][0][1] in datosDe(menu.atender(f"ficha:{WEB}"))


def test_lista_vacia():
    assert crearMenu().lista().texto == "No hay contenedores."


@pytest.mark.parametrize("estado, esperados, ausentes", [
    ("running", {f"apagar:{WEB}", f"reiniciar:{WEB}"}, {f"encender:{WEB}"}),
    ("exited", {f"encender:{WEB}"}, {f"apagar:{WEB}", f"reiniciar:{WEB}"}),
    ("paused", {f"encender:{WEB}"}, {f"apagar:{WEB}"}),
])
def test_ficha_ofrece_solo_lo_que_procede(estado, esperados, ausentes):
    datos = set(datosDe(crearMenu(ContenedorFalso(status=estado)).atender(f"ficha:{WEB}")))
    assert esperados <= datos
    assert not ausentes & datos


def test_logs_escapados_y_dentro_del_limite():
    logs = ("\x1b[31m<script>&" + "x" * 1000 + "\x1b[0m\n").encode() * 40 + b"ultima"
    texto = crearMenu(ContenedorFalso(logs=logs)).atender(f"logs:{WEB}").texto
    assert len(texto) < telegrama.maxCaracteres
    assert texto.endswith("ultima</pre>")
    assert "<script>" not in texto and "\x1b" not in texto


def test_fallos_muestra_salud_y_logs():
    salud = {"Status": "unhealthy", "FailingStreak": 4, "Log": [{"ExitCode": 1, "Output": "puerto <cerrado>"}]}
    logs = b"2026-01-01T00:00:00Z ERROR: sin base de datos\n2026-01-01T00:00:01Z INFO: ok\n"
    texto = crearMenu(ContenedorFalso(salud=salud, logs=logs)).atender(f"fallos:{WEB}").texto
    assert "puerto &lt;cerrado&gt;" in texto
    assert "sin base de datos" in texto and "INFO" not in texto


def test_fallos_de_las_ultimas_24_horas_o_todos(monkeypatch):
    monkeypatch.setattr(menuTelegram.fallos.time, "time", lambda: AHORA)
    contenedor = ContenedorFalso()
    menu = crearMenu(contenedor)

    recientes = menu.atender(f"fallos:{WEB}")
    assert contenedor.opcionesLogs["since"] == AHORA - 24 * 3600
    assert "últimas 24 horas" in recientes.texto
    assert datosDe(recientes) == [f"fallosTodos:{WEB}", f"fallos:{WEB}", f"ficha:{WEB}"]

    todos = menu.atender(f"fallosTodos:{WEB}")
    assert "since" not in contenedor.opcionesLogs
    assert "24 horas" not in todos.texto
    # «Actualizar» no cambia de periodo.
    assert datosDe(todos) == [f"fallos:{WEB}", f"fallosTodos:{WEB}", f"ficha:{WEB}"]


# ── Acciones ──────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("operacion", ["apagar", "reiniciar"])
def test_apagar_y_reiniciar_piden_confirmacion(operacion):
    contenedor = ContenedorFalso()
    menu = crearMenu(contenedor)
    assert not menu.esAccion(f"{operacion}:{WEB}")
    assert f"{operacion}Si:{WEB}" in datosDe(menu.atender(f"{operacion}:{WEB}"))
    assert contenedor.llamadas == []


@pytest.mark.parametrize("operacion, estado, llamada", [
    ("encender", "exited", "start"), ("encender", "paused", "unpause"),
    ("apagarSi", "running", "stop"), ("reiniciarSi", "running", "restart"),
])
def test_acciones(operacion, estado, llamada):
    contenedor = ContenedorFalso(status=estado)
    menu = crearMenu(contenedor)
    assert menu.esAccion(f"{operacion}:{WEB}")
    menu.atender(f"{operacion}:{WEB}")
    assert contenedor.llamadas == [llamada]


def test_protegido_no_se_apaga_ni_con_un_boton_antiguo():
    contenedor = ContenedorFalso(ID_PROXY, "proxy")
    menu = crearMenu(contenedor)
    assert f"apagar:{PROXY}" not in datosDe(menu.atender(f"ficha:{PROXY}"))
    assert "protegido" in menu.atender(f"apagarSi:{PROXY}").texto
    assert contenedor.llamadas == []
    menu.atender(f"reiniciarSi:{PROXY}")
    assert contenedor.llamadas == ["restart"]


def test_errores_de_docker_se_muestran():
    menu = crearMenu(ContenedorFalso(error=docker.errors.APIError("puerto <ocupado>")))
    assert "puerto &lt;ocupado&gt;" in menu.atender(f"reiniciarSi:{WEB}").texto
    assert "ya no existe" in menu.atender("ficha:cccccccccccc").texto


@pytest.mark.parametrize("datos", ["", "x", "borrar:" + WEB, "ficha:../../etc", "ficha:" + "a" * 64])
def test_datos_desconocidos(datos):
    menu = crearMenu(ContenedorFalso())
    assert not menu.esAccion(datos)
    assert "ya no es válido" in menu.atender(datos).texto


# ── Pulsaciones en el receptor ────────────────────────────────────────────────
@pytest.mark.parametrize("texto", ["Dockers", "dockers", "/dockers", " DOCKERS "])
def test_escribir_dockers_abre_el_menu(texto):
    cliente = ClienteFalso()
    menu = crearMenu(listado=[{"id": WEB, "name": "web", "status": "running"}])
    crearReceptor(cliente, menu).procesar([{"update_id": 1, "message": {
        "message_id": 1, "from": {"id": USUARIO, "is_bot": False}, "chat": {"id": USUARIO, "type": "private"},
        "date": AHORA, "text": texto}}])
    assert cliente.orden[0][3][0] == [("web - en marcha", f"ficha:{WEB}")]


@pytest.mark.parametrize("kwargs", [{"remitente": 222}, {"tipo": "group", "chatId": -5}, {"chatId": 222}])
def test_pulsacion_no_autorizada_se_descarta(kwargs):
    cliente, contenedor = ClienteFalso(), ContenedorFalso()
    receptor = crearReceptor(cliente, crearMenu(contenedor))
    receptor.procesar([pulsacion(f"reiniciarSi:{WEB}", **kwargs)])
    esperarAcciones()
    assert cliente.orden == [] and contenedor.llamadas == []
    assert receptor.offset == 8


def test_consulta_edita_el_mensaje():
    cliente = ClienteFalso()
    crearReceptor(cliente, crearMenu(ContenedorFalso())).procesar([pulsacion(f"ficha:{WEB}")])
    assert cliente.metodos() == ["responder", "editar"]


def test_boton_de_un_aviso_abre_mensaje_nuevo():
    cliente = ClienteFalso()
    datos = menuTelegram.tecladoAviso(ID_WEB)[0][0][1]
    crearReceptor(cliente, crearMenu(ContenedorFalso(logs=b"hola"))).procesar([pulsacion(datos)])
    assert cliente.metodos() == ["responder", "enviar"]


def test_accion_confirma_el_update_antes_de_tocar_docker():
    # Si DockerManager se reinicia a sí mismo sin confirmarlo, recibiría otra
    # vez la pulsación al arrancar y entraría en bucle.
    cliente, contenedor = ClienteFalso(), ContenedorFalso()
    contenedor.restart = lambda: cliente.orden.append(("docker",))
    crearReceptor(cliente, crearMenu(contenedor)).procesar([pulsacion(f"reiniciarSi:{WEB}")])
    esperarAcciones()
    assert cliente.metodos() == ["responder", "confirmar", "editar", "docker", "editar"]
    assert cliente.orden[1] == ("confirmar", 8)


@pytest.mark.parametrize("fallaAl", ["responder", "confirmar"])
def test_pulsacion_caducada_o_sin_confirmar_no_ejecuta(fallaAl):
    contenedor = ContenedorFalso()
    crearReceptor(ClienteFalso(fallaAl), crearMenu(contenedor)).procesar([pulsacion(f"apagarSi:{WEB}")])
    esperarAcciones()
    assert contenedor.llamadas == []


def test_doble_toque_ejecuta_una_vez_y_no_bloquea():
    cliente, contenedor = ClienteFalso(), ContenedorFalso()
    seguir, veces = threading.Event(), []

    def restart():
        veces.append(1)
        seguir.wait(5)

    contenedor.restart = restart
    receptor = crearReceptor(cliente, crearMenu(contenedor))
    receptor.procesar([pulsacion(f"reiniciarSi:{WEB}", idUpdate=1), pulsacion(f"reiniciarSi:{WEB}", idUpdate=2),
                       pulsacion(f"ficha:{WEB}", idUpdate=3)])
    assert any("Estado:" in str(llamada) for llamada in cliente.orden)  # atiende con la acción a medias
    seguir.set()
    esperarAcciones()
    assert len(veces) == 1
    receptor.procesar([pulsacion(f"reiniciarSi:{WEB}", idUpdate=4)])  # al terminar se puede repetir
    esperarAcciones()
    assert len(veces) == 2


def test_fallo_inesperado_no_tumba_el_hilo():
    cliente = ClienteFalso()
    menu = crearMenu()
    menu.atender = lambda datos: 1 / 0
    crearReceptor(cliente, menu).procesar([pulsacion(f"ficha:{WEB}")])
    assert "No se pudo completar" in cliente.orden[-1][3]


# ── Cliente de la Bot API ─────────────────────────────────────────────────────
def clienteGrabado(monkeypatch, error=None):
    cliente = telegrama.ClienteTelegram("123456789:" + "x" * 35, timeout=5)
    llamadas = []

    def llamar(metodo, datos, timeout=None):
        llamadas.append((metodo, datos))
        if error:
            raise error

    monkeypatch.setattr(cliente, "llamar", llamar)
    return cliente, llamadas


def test_teclado_en_formato_de_la_api(monkeypatch):
    cliente, llamadas = clienteGrabado(monkeypatch)
    cliente.editarMensaje(1, 50, "hola", [[("Logs", "logs:ab")]])
    metodo, datos = llamadas[0]
    assert metodo == "editMessageText" and datos["message_id"] == 50
    assert datos["reply_markup"] == {"inline_keyboard": [[{"text": "Logs", "callback_data": "logs:ab"}]]}


def test_editar_sin_cambios_no_es_un_error(monkeypatch):
    igual = telegrama.ErrorTelegram("editMessageText: HTTP 400 (Bad Request: message is not modified)", codigo=400)
    clienteGrabado(monkeypatch, igual)[0].editarMensaje(1, 2, "x")
    with pytest.raises(telegrama.ErrorTelegram):
        clienteGrabado(monkeypatch, telegrama.ErrorTelegram("otro"))[0].editarMensaje(1, 2, "x")


# ── Comandos sugeridos al escribir «/» ────────────────────────────────────────
def test_comandos_visibles_son_validos_y_existen():
    comandos = avisos.crearComandos("1.0", lambda: [], lambda: {}, crearMenu().lista)
    for nombre, descripcion in avisos.comandosVisibles:
        assert f"/{nombre}" in comandos and f"/{nombre} - " in avisos.textoAyuda()
        assert re.fullmatch(r"[a-z0-9_]{1,32}", nombre) and 1 <= len(descripcion) <= 256  # límites de la API


def test_publicar_comandos_solo_en_el_chat_indicado(monkeypatch):
    cliente, llamadas = clienteGrabado(monkeypatch)
    cliente.publicarComandos(5, [("ayuda", "esta ayuda")])
    assert llamadas == [("setMyCommands", {"commands": [{"command": "ayuda", "description": "esta ayuda"}],
                                           "scope": {"type": "chat", "chat_id": 5}})]


def test_comandos_se_publican_al_arrancar_y_se_reintentan_con_el_primer_mensaje():
    class ClienteComandos(ClienteFalso):
        def publicarComandos(self, chatId, comandos):
            self._anotar("publicar", chatId)

        def obtenerActualizaciones(self, offset, espera):
            receptor.detener()
            return []

    cliente = ClienteComandos(fallaAl="publicar")  # el usuario aún no ha abierto el chat
    receptor = telegrama.Receptor(cliente, frozenset({USUARIO}), {"/ayuda": avisos.textoAyuda},
                                  reloj=lambda: AHORA, comandosVisibles=avisos.comandosVisibles)
    receptor.iniciar()
    receptor.esperarFin(5)
    assert cliente.orden == []
    cliente.fallaAl = None
    mensaje = {"update_id": 1, "message": {"from": {"id": USUARIO}, "chat": {"id": USUARIO, "type": "private"},
                                           "date": AHORA, "text": "/start"}}
    receptor.procesar([mensaje, mensaje])
    assert cliente.metodos() == ["publicar", "enviar", "enviar"]


# ── Errores en los logs ───────────────────────────────────────────────────────
class ApiLogsFalsa:
    def __init__(self):
        self.api = self
        self.texto = b""
        self.desde = []
        self.error = None
        self.estado = "running"

    def containers(self):
        return [{"Id": ID_WEB, "Names": ["/web"], "State": self.estado}]

    def logs(self, idContenedor, **kwargs):
        self.desde.append(kwargs["since"])
        if self.error:
            raise self.error
        return self.texto


@pytest.fixture
def vigilancia():
    momento = [1000.0]
    api = ApiLogsFalsa()
    vigilante = avisos.VigilanteLogs(lambda: api, menuTelegram.tecladoAviso, espera=1800, reloj=lambda: momento[0])
    return vigilante, api, momento


def test_logs_avisa_una_vez_y_acumula_durante_la_espera(vigilancia):
    vigilante, api, momento = vigilancia
    api.texto = b"2026-01-01T00:00:00Z ERROR: <uno>\n2026-01-01T00:00:00Z INFO: bien\n"
    momento[0] = 1060.0
    (clave, texto, teclado, _), = vigilante.comprobar()
    assert clave == f"logs:{ID_WEB}" and "1 línea" in texto and "&lt;uno&gt;" in texto and "bien" not in texto
    assert teclado[0][0] == ("Logs", f"+logs:{WEB}")
    momento[0] = 1120.0
    assert vigilante.comprobar() == []
    api.texto = b""
    momento[0] = 1060.0 + 1800
    assert "1 línea" in vigilante.comprobar()[0][1]  # lo acumulado no se pierde
    momento[0] += 1800
    assert vigilante.comprobar() == []
    assert api.desde[:2] == [1000.0, 1060.0]  # solo lo escrito desde la pasada anterior


def test_logs_ignora_parados_y_drivers_ilegibles(vigilancia, caplog):
    vigilante, api, _ = vigilancia
    api.error = docker.errors.APIError("driver none")
    assert vigilante.comprobar() == vigilante.comprobar() == []
    assert caplog.text.count("No se pueden vigilar") == 1
    api.estado = "exited"
    api.desde.clear()
    assert vigilante.comprobar() == []
    assert api.desde == []


def test_avisos_de_eventos_llevan_botones():
    emitidos = []
    vigilante = avisos.Vigilancia(lambda *args: emitidos.append(args), intervalo=60, esperaReintento=0)

    def eventos():
        yield {"Type": "container", "Action": "oom", "Actor": {"ID": ID_WEB, "Attributes": {"name": "web"}}}
        vigilante.detener()

    vigilante.vigilarEventos(eventos, avisos.ProcesadorEventosDocker(3, 600), menuTelegram.tecladoAviso)
    vigilante._bucleEventos()
    assert emitidos[0][3] == menuTelegram.tecladoAviso(ID_WEB)


def test_notificador_envia_los_botones():
    cliente = ClienteFalso()
    notificador = telegrama.Notificador(cliente, frozenset({1}))
    notificador.notificar("caido", teclado=[[("Logs", "+logs:ab")]])
    notificador.enviarSiguiente(0)
    assert cliente.orden == [("enviar", 1, "caido", [[("Logs", "+logs:ab")]])]


# ── Integración y despliegue ──────────────────────────────────────────────────
def test_dockermanager_no_se_puede_apagar_a_si_mismo(monkeypatch):
    import main

    monkeypatch.setattr(main.socket, "gethostname", lambda: WEB)
    assert main._noDetenibleDesdeTelegram(ID_WEB, "dockermanager")
    assert not main._noDetenibleDesdeTelegram(ID_PROXY, "otro")
    assert main._noDetenibleDesdeTelegram(ID_PROXY, "dockermanager-caddy")


@pytest.mark.parametrize("fichero", ["Dockerfile", "install.sh"])
def test_el_modulo_se_copia_al_desplegar(fichero):
    with open(os.path.join(RAIZ, fichero), encoding="utf-8") as contenido:
        assert "menuTelegram.py" in contenido.read()
