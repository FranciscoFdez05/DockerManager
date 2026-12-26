from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Query, Request, Response
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from fastapi.middleware.gzip import GZipMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import HTTPConnection
import docker
import docker.errors
import asyncio
import threading
import queue as thread_queue
import json
import psutil
import socket
import os
import secrets
import select as sel
import bcrypt
from collections import defaultdict
from datetime import datetime, timezone
from functools import lru_cache
from typing import Callable
import config as cfg_ini
import actualizacion
import servidor
import limpieza
import telegrama
import avisos
import menuTelegram
import configTelegram
import ajustes
import seguridad
import tls
import registro
import conexiones
import auditoria
import tareas
import procesos
import trafico
import fallos
import estadoContenedor
import copias
import eventos
import seguidorLogs
import almacenCopias
import consumo
import copiasProgramadas
import imagenesNuevas
import limites
import proyectosCompose
import restauracion
import totp
import segno
import logging
import sqlite3
import time
from clienteDocker import proveedor as dockerProveedor
from contextlib import asynccontextmanager
from version import __version__


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Arranca y detiene los hilos de Telegram y del registro de actividad junto con la app."""
    _iniciarTelegram()
    _iniciarRegistro()
    _iniciarEventos()
    _iniciarCopias()
    _iniciarVigilanciaContenedores()
    # En un hilo: espera a que Caddy escuche sin retrasar el arranque.
    _servicioTls.convergerEnSegundoPlano()
    yield
    _detenerVigilanciaContenedores()
    _detenerCopias()
    # Antes que el registro: es donde escribe.
    _detenerEventos()
    _detenerRegistro()
    _detenerTelegram()
    dockerProveedor.cerrar()


app = FastAPI(title="DockerManager", version=__version__, lifespan=lifespan)

# ── Configuración persistente ─────────────────────────────────────────────────
DATA_DIR = cfg_ini.DATA_DIR
CONFIG_FILE = os.path.join(DATA_DIR, "config.json")
SESSION_FILE = os.path.join(DATA_DIR, "session.json")

# Caché en memoria de config.json: el middleware lo consulta en cada petición.
_credenciales = seguridad.AlmacenCredenciales(CONFIG_FILE)


def load_config() -> dict | None:
    return _credenciales.cargar()


def save_config(cfg: dict):
    _credenciales.guardar(cfg)


_segundoFactor = totp.SegundoFactor(load_config, save_config)


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(cfg_ini.BCRYPT_COST)).decode("utf-8")


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))
    except ValueError:  # hash vacío o corrupto
        return False


@lru_cache(maxsize=1)
def _hash_relleno() -> str:
    """Hash con el mismo coste que el real, para comparar cuando el usuario no
    existe: así el login tarda lo mismo y no revela qué usuarios son válidos."""
    return hash_password(secrets.token_hex(16))


# ── Sesión ────────────────────────────────────────────────────────────────────
# Un único token, regenerado en cada login. En DATA_DIR se guarda su HMAC con
# SECRET_KEY (la genera docker-up.sh en el .env) y su caducidad: la sesión
# sobrevive a los reinicios y el logout la invalida de verdad. Sin SECRET_KEY,
# cada reinicio cierra la sesión.
_sesion = seguridad.GestorSesion(SESSION_FILE, os.getenv("SECRET_KEY", ""), cfg_ini.SESSION_MAX_AGE_SECONDS)


def _sesion_valida(token: str | None) -> bool:
    return _sesion.valida(token)


def _new_token() -> str:
    return _sesion.crear()


# Una cookie por esquema, como en httpWebServer. Por HTTPS va con Secure y otro
# nombre; por el puerto HTTP (siempre en claro, el acceso de rescate) sin
# Secure. Con un solo nombre, la Secure emitida por HTTPS impediría al navegador
# guardar la de HTTP (las cookies no distinguen puertos) y el login por HTTP
# entraría en bucle.
SUFIJO_COOKIE_HTTPS = "_https"


def _es_https(conexion: HTTPConnection) -> bool:
    """True si el navegador llegó por HTTPS (vale para peticiones y WebSockets).

    Sin extremo TCP ni URL (un objeto parcial) se trata como HTTP: es la
    cookie sin Secure, la del acceso que siempre existe.
    """
    cliente = getattr(conexion, "client", None)
    esquema = getattr(getattr(conexion, "url", None), "scheme", "")
    return seguridad.esConexionHttps(cliente.host if cliente else None,
                                     conexion.headers, list(_proxies_confiables), esquema)


def _nombre_cookie(conexion: HTTPConnection) -> str:
    base = cfg_ini.SESSION_COOKIE_NAME
    return base + SUFIJO_COOKIE_HTTPS if _es_https(conexion) else base


def _cookie_sesion(conexion: HTTPConnection) -> str | None:
    return conexion.cookies.get(_nombre_cookie(conexion))


def _set_session_cookie(response: Response, token: str, request: Request) -> None:
    response.set_cookie(_nombre_cookie(request), token, httponly=True, samesite="strict",
                        max_age=cfg_ini.SESSION_MAX_AGE_SECONDS, secure=_es_https(request))


# ── Rate limiting anti-fuerza-bruta ───────────────────────────────────────────
MAX_ATTEMPTS = cfg_ini.MAX_LOGIN_ATTEMPTS
LOCKOUT_MIN = cfg_ini.LOCKOUT_MINUTES
_limitador = seguridad.LimitadorIntentos(MAX_ATTEMPTS, LOCKOUT_MIN * 60)
_proxies_confiables = seguridad.ProxiesConfiables(cfg_ini.proxiesConfiables)


def _is_locked(ip: str) -> bool:
    return _limitador.bloqueada(ip)


def _record_fail(ip: str):
    _limitador.registrarFallo(ip)


def _clear_attempts(ip: str):
    _limitador.limpiar(ip)


def _client_ip(request: Request) -> str:
    return seguridad.ipCliente(request.client.host if request.client else None,
                               request.headers, list(_proxies_confiables))


# ── Middleware: cabeceras de seguridad ────────────────────────────────────────
class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        if not request.url.path.startswith(("/api", "/ws")):
            # Revalidar siempre los estáticos: sin esto el navegador sigue sirviendo
            # un app.js antiguo tras actualizar y la interfaz nueva no aparece.
            response.headers["Cache-Control"] = "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        # "0" desactiva el filtro XSS heredado: el modo block permitía filtrar
        # información entre orígenes y la protección real ya la da la CSP.
        response.headers["X-XSS-Protection"] = "0"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        cdn = cfg_ini.CDN_JSDELIVR
        # «Comprobar en este aparato» (Ajustes > HTTPS) hace un fetch al puerto
        # HTTPS, que es otro origen: sin abrirlo aquí la CSP lo bloquearía.
        prueba = f" {_origen_prueba_https(request)}" if _servicioTls.gestionado() else ""
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            f"script-src 'self' 'unsafe-inline' {cdn}; "
            f"style-src 'self' 'unsafe-inline' {cdn}; "
            f"font-src 'self' {cdn} data:; "
            "img-src 'self' data:; "
            f"connect-src 'self' ws: wss:{prueba};"
        )
        return response


# ── Middleware: autenticación ─────────────────────────────────────────────────
class AuthMiddleware(BaseHTTPMiddleware):
    _PUBLIC = {"/api/auth/login", "/api/auth/status", "/api/auth/setup", "/api/health"}

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if not path.startswith("/api") or path in self._PUBLIC:
            return await call_next(request)
        cfg = load_config()
        if not cfg:
            return JSONResponse({"detail": "Setup requerido"}, status_code=403)
        if not _sesion_valida(_cookie_sesion(request)):
            return JSONResponse({"detail": "No autorizado"}, status_code=401)
        return await call_next(request)


app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(AuthMiddleware)
# app.js y style.css pesan decenas de KB; JSON pequeños no compensa comprimirlos.
app.add_middleware(GZipMiddleware, minimum_size=1024)


# ── Registro de actividad ─────────────────────────────────────────────────────
# Ver registro.py (SQLite), conexiones.py (sockets de cada contenedor) y
# auditoria.py (peticiones al panel). La base de datos se abre al primer uso.
logger = logging.getLogger(__name__)
_nombresContenedores = conexiones.NombresContenedores(lambda: dockerProveedor.obtener().api.containers(all=True))
_registro = registro.RegistroActividad(os.path.join(DATA_DIR, registro.nombreFichero),
                                       _nombresContenedores.resolver)
_lectorProc = conexiones.LectorProc()
_tareasRegistro: list[tareas.TareaPeriodica] = []
_escuchaEventos: eventos.EscuchaEventos | None = None
# None: la primera purga se hace en el primer volcado, sin depender del
# uptime del host (time.monotonic() puede empezar cerca de 0).
_purgaRegistro: dict[str, float | None] = {"ultima": None}
intervaloPurgaSegundos = 3600


def _registroAuditoria() -> registro.RegistroActividad | None:
    return _registro if cfg_ini.registroAuditoria else None


# El último middleware añadido es el más externo: así ve también lo que corta
# AuthMiddleware (401) y las cabeceras ya puestas no le afectan.
app.add_middleware(auditoria.MiddlewareAuditoria, obtenerRegistro=_registroAuditoria,
                   ipCliente=lambda ip, cabeceras: seguridad.ipCliente(ip, cabeceras, list(_proxies_confiables)))


def _mantenerRegistro() -> None:
    """Vuelca lo pendiente, aplica el tope de filas y, una vez por hora, borra lo caducado.

    El tope va en cada volcado y no con la purga horaria: una inundación de
    peticiones podría meter millones de filas en una hora.
    """
    _registro.volcar()
    _registro.limitarFilas(cfg_ini.registroMaxFilas)
    ahora = time.monotonic()
    ultima = _purgaRegistro["ultima"]
    if ultima is None or ahora - ultima >= intervaloPurgaSegundos:
        _purgaRegistro["ultima"] = ahora
        _registro.purgar(cfg_ini.registroRetencionDias)


def _motivoSinConexiones() -> str | None:
    """Por qué no se están muestreando las conexiones, o ``None`` si se hace."""
    if not cfg_ini.registroConexiones:
        return "Desactivado en config.ini ([registro] conexiones = false)"
    try:
        _lectorProc.comprobar()
    except conexiones.ProcNoDisponible as e:
        return str(e)
    return None


def _iniciarRegistro() -> None:
    """Arranca el volcado del registro y, si se puede, el muestreo de conexiones."""
    _tareasRegistro.append(tareas.TareaPeriodica("registro-volcado", _mantenerRegistro,
                                                 cfg_ini.registroVolcadoSegundos))
    motivo = _motivoSinConexiones()
    if motivo:
        logger.warning("Registro de conexiones inactivo: %s", motivo)
    else:
        muestreador = conexiones.Muestreador(dockerProveedor.obtener, _registro.registrarConexiones,
                                             _lectorProc, _nombresContenedores)
        _tareasRegistro.append(tareas.TareaPeriodica("registro-conexiones", muestreador.muestrear,
                                                     cfg_ini.registroIntervaloConexiones))
    for tarea in _tareasRegistro:
        tarea.iniciar()


def _abrirEventos(desde: str):
    # Cliente propio: la escucha retiene la conexión mientras la app esté en marcha.
    return docker.from_env().events(decode=True, filters={"type": "container"}, since=desde)


def _iniciarEventos() -> None:
    """Arranca el historial de eventos de los contenedores (ver eventos.py)."""
    global _escuchaEventos
    if cfg_ini.registroEventos:
        _escuchaEventos = eventos.EscuchaEventos(_abrirEventos, _registro.registrarEvento, _registro.ultimoEvento)
        _escuchaEventos.iniciar()


def _detenerEventos() -> None:
    if _escuchaEventos is not None:
        _escuchaEventos.detener()


def _detenerRegistro() -> None:
    for tarea in _tareasRegistro:
        tarea.detener()
    _tareasRegistro.clear()
    try:
        _registro.cerrar()
    except sqlite3.Error as e:
        logger.error("No se pudo volcar el registro de actividad al apagar: %s", e)


# ── Health ────────────────────────────────────────────────────────────────────
@app.get("/api/health")
def health():
    """Público. Comprueba que la app puede hablar con el daemon de Docker; lo usan
    docker-update.sh y el HEALTHCHECK de la imagen para distinguir «el proceso está
    arriba» de «la aplicación funciona»."""
    try:
        dockerProveedor.obtener().ping()
    except Exception:
        return JSONResponse({"status": "error", "docker": False, "version": __version__}, status_code=503)
    return {"status": "ok", "docker": True, "version": __version__}


# ── Auth endpoints ────────────────────────────────────────────────────────────
@app.get("/api/auth/status")
def auth_status(request: Request):
    cfg = load_config()
    if not cfg:
        return {"setup_needed": True, "authenticated": False}
    authenticated = _sesion_valida(_cookie_sesion(request))
    return {"setup_needed": False, "authenticated": authenticated}


@app.post("/api/auth/setup")
def auth_setup(body: dict, response: Response, request: Request):
    if load_config():
        raise HTTPException(403, "La aplicación ya está configurada")

    username = (body.get("username") or "").strip()
    password = body.get("password") or ""
    confirm  = body.get("confirm") or ""

    if len(username) < 3 or len(username) > 32:
        raise HTTPException(400, "El usuario debe tener entre 3 y 32 caracteres")
    if not username.replace("_", "").replace("-", "").isalnum():
        raise HTTPException(400, "El usuario solo puede contener letras, números, _ y -")
    if len(password) < 8:
        raise HTTPException(400, "La contraseña debe tener al menos 8 caracteres")
    if password != confirm:
        raise HTTPException(400, "Las contraseñas no coinciden")

    # Dos setups simultáneos: solo el primero crea el usuario.
    if not _credenciales.crearSiNoExiste({"username": username, "password_hash": hash_password(password)}):
        raise HTTPException(403, "La aplicación ya está configurada")
    _avisar("seguridad", avisos.textoConfiguracionInicial(_client_ip(request)), "configuracion-inicial")
    _set_session_cookie(response, _new_token(), request)
    return {"ok": True}


@app.post("/api/auth/login")
def auth_login(body: dict, response: Response, request: Request):
    ip = _client_ip(request)
    if _is_locked(ip):
        raise HTTPException(429, f"Demasiados intentos fallidos. Espera {LOCKOUT_MIN} minutos.")

    cfg = load_config()
    if not cfg:
        raise HTTPException(503, "Setup no completado")

    username = body.get("username") or ""
    password = body.get("password") or ""

    # Timing-safe comparison para evitar timing attacks
    username_ok = secrets.compare_digest(username.encode("utf-8"), cfg.get("username", "").encode("utf-8"))
    # bcrypt se ejecuta siempre (con un hash de relleno si el usuario no
    # coincide): si no, el tiempo de respuesta delata qué usuarios existen.
    password_ok = verify_password(password, cfg.get("password_hash", "") if username_ok else _hash_relleno())
    password_ok = password_ok and username_ok

    if not username_ok or not password_ok:
        _record_fail(ip)
        if _is_locked(ip):
            _avisar("seguridad", avisos.textoBloqueo(ip, LOCKOUT_MIN), f"bloqueo:{ip}")
        raise HTTPException(401, "Credenciales incorrectas")

    if _segundoFactor.activo():
        codigo = body.get("codigo")
        if not codigo:
            # Contraseña correcta: aún no hay sesión, pero tampoco es un intento fallido.
            return JSONResponse({"detail": "Escribe el código de tu aplicación de verificación",
                                 "requiereCodigo": True}, status_code=401)
        if not _segundoFactor.comprobar(codigo):
            _record_fail(ip)
            if _is_locked(ip):
                _avisar("seguridad", avisos.textoBloqueo(ip, LOCKOUT_MIN), f"bloqueo:{ip}")
            return JSONResponse({"detail": "Código incorrecto", "requiereCodigo": True}, status_code=401)

    _clear_attempts(ip)
    _avisar("seguridad", avisos.textoLogin(ip), f"login:{ip}")
    token = _new_token()  # Regenerar token en cada login (anti session-fixation)
    _set_session_cookie(response, token, request)
    return {"ok": True}


@app.post("/api/auth/logout")
def auth_logout(response: Response):
    _sesion.invalidar()  # Invalida la sesión actual, también tras reiniciar
    response.delete_cookie(cfg_ini.SESSION_COOKIE_NAME)
    response.delete_cookie(cfg_ini.SESSION_COOKIE_NAME + SUFIJO_COOKIE_HTTPS)
    return {"ok": True}


@app.post("/api/auth/change-password")
def change_password(body: dict, request: Request, response: Response):
    cfg = load_config()
    if not cfg:
        raise HTTPException(503, "Sin configuración")

    current  = body.get("current") or ""
    new_pass = body.get("new_password") or ""
    confirm  = body.get("confirm") or ""

    if not verify_password(current, cfg["password_hash"]):
        raise HTTPException(401, "Contraseña actual incorrecta")
    if len(new_pass) < 8:
        raise HTTPException(400, "La nueva contraseña debe tener al menos 8 caracteres")
    if new_pass != confirm:
        raise HTTPException(400, "Las contraseñas no coinciden")

    cfg["password_hash"] = hash_password(new_pass)
    save_config(cfg)
    _avisar("seguridad", avisos.textoCambioPassword(_client_ip(request)), "cambio-password")
    # Token nuevo: si alguien había robado la cookie anterior, deja de valer.
    _set_session_cookie(response, _new_token(), request)
    return {"ok": True}


# ── Verificación en dos pasos ─────────────────────────────────────────────────
# Ver totp.py. Activarla y quitarla piden la contraseña: con una sesión abierta y
# olvidada no basta para cambiar cómo se entra.
@app.exception_handler(totp.ErrorSegundoFactor)
def _errorSegundoFactor(request: Request, error: totp.ErrorSegundoFactor) -> JSONResponse:
    return JSONResponse({"detail": str(error)}, status_code=400)


def _exigirPassword(body: dict, request: Request) -> None:
    ip = _client_ip(request)
    if _is_locked(ip):
        raise HTTPException(429, f"Demasiados intentos fallidos. Espera {LOCKOUT_MIN} minutos.")
    if not verify_password(str(body.get("password") or ""), (load_config() or {}).get("password_hash", "")):
        _record_fail(ip)
        raise HTTPException(403, "Contraseña incorrecta")


@app.post("/api/auth/2fa/iniciar")
def two_factor_begin(body: dict, request: Request, response: Response) -> dict:
    """Devuelve el QR y la clave para la aplicación de verificación. No activa nada todavía."""
    _exigirPassword(body, request)
    secreto = _segundoFactor.iniciarAlta()
    uri = totp.uriAlta(secreto, (load_config() or {}).get("username", ""))
    response.headers["Cache-Control"] = "no-store"
    return {"secreto": secreto, "qr": segno.make(uri, error="m").svg_data_uri(scale=5, border=3, light="#fff")}


@app.post("/api/auth/2fa/confirmar")
def two_factor_confirm(body: dict, request: Request, response: Response) -> dict:
    """Activa la verificación con el primer código. Los de recuperación solo se dan aquí."""
    codigos = _segundoFactor.confirmarAlta(body.get("codigo"))
    _avisar("seguridad", avisos.textoSegundoFactor(_client_ip(request), True), "2fa-activada")
    # Sesión nueva: las que estuvieran abiertas sin segundo factor dejan de valer.
    _set_session_cookie(response, _new_token(), request)
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True, "codigosRecuperacion": codigos}


@app.post("/api/auth/2fa/desactivar")
def two_factor_disable(body: dict, request: Request) -> dict:
    _exigirPassword(body, request)
    if not _segundoFactor.activo():
        raise HTTPException(409, "La verificación en dos pasos no está activada")
    if not _segundoFactor.comprobar(body.get("codigo")):
        _record_fail(_client_ip(request))
        raise HTTPException(403, "Código incorrecto")
    _segundoFactor.desactivar()
    _avisar("seguridad", avisos.textoSegundoFactor(_client_ip(request), False), "2fa-desactivada")
    return {"ok": True}


# ── Helpers ───────────────────────────────────────────────────────────────────
def get_docker():
    try:
        return dockerProveedor.obtener()
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Docker no disponible: {e}")


def get_container(client, container_id: str):
    try:
        return client.containers.get(container_id)
    except docker.errors.NotFound:
        raise HTTPException(404, "Contenedor no encontrado")


def _ws_auth(websocket: WebSocket) -> bool:
    # Origin primero: el exec da una shell en los contenedores y no debe poder
    # abrirlo otra web aprovechando la cookie (Cross-Site WebSocket Hijacking).
    if not seguridad.origenPermitido(websocket.headers.get("origin"), websocket.headers.get("host")):
        return False
    cfg = load_config()
    if not cfg:
        return False
    return _sesion_valida(_cookie_sesion(websocket))


# ── Uso de recursos por contenedor ────────────────────────────────────────────
PROJECT_LABEL = "com.docker.compose.project"
SERVICE_LABEL = "com.docker.compose.service"
_HEALTH_MARKS = (("(healthy)", "healthy"), ("(unhealthy)", "unhealthy"), ("(health: starting)", "starting"))


def _container_image_name(raw: dict) -> str:
    """Nombre de imagen; si se borró la etiqueta, Docker da el sha256 y se acorta."""
    name = raw.get("Image") or ""
    if not name or name.startswith("sha256:"):
        name = (raw.get("ImageID") or "")[7:19]
    return name


def _container_health(status: str) -> str | None:
    # El listado no trae State.Health; Docker lo añade al texto de Status.
    for mark, health in _HEALTH_MARKS:
        if mark in status:
            return health
    return None


def _container_info(raw: dict) -> dict:
    """Resumen de un contenedor a partir de una entrada de ``GET /containers/json``.

    Se trabaja con el listado en bruto en vez de con ``containers.list()``,
    que hace un ``inspect`` por contenedor (N+1 llamadas al daemon en cada
    refresco de la interfaz).
    """
    labels = raw.get("Labels") or {}
    ports: dict[str, set] = defaultdict(set)
    for p in raw.get("Ports") or []:
        publicados = ports[f"{p['PrivatePort']}/{p.get('Type', 'tcp')}"]  # vacío: solo interno
        if p.get("PublicPort"):
            publicados.add(str(p["PublicPort"]))
    names = raw.get("Names") or []
    created = raw.get("Created")
    return {
        "id": raw["Id"][:12],
        "name": names[0].lstrip("/") if names else raw["Id"][:12],
        "image": _container_image_name(raw),
        "image_id": (raw.get("ImageID") or "").replace("sha256:", "")[:12],
        "status": raw.get("State") or "unknown",
        "health": _container_health(raw.get("Status") or ""),
        "project": labels.get(PROJECT_LABEL),
        "service": labels.get(SERVICE_LABEL),
        "created": datetime.fromtimestamp(created, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                   if isinstance(created, (int, float)) else "",
        "ports": {k: sorted(v) for k, v in ports.items()},
        "volumes": [m["Name"] for m in raw.get("Mounts") or [] if m.get("Type") == "volume" and m.get("Name")],
    }


# Puertos configurados por id. No cambian mientras exista el contenedor, así que
# basta un inspect por contenedor y no uno en cada refresco.
_puertosConfigurados: dict[str, dict[str, list[str]]] = {}


def _puertos_configurados(client, containerId: str) -> dict[str, list[str]]:
    """Puertos de un contenedor para el que el listado no trae ninguno (p. ej. parado)."""
    if containerId not in _puertosConfigurados:
        try:
            attrs = client.api.inspect_container(containerId)
        except docker.errors.APIError as error:
            logger.debug("No se pudo inspeccionar %s: %s", containerId[:12], error)
            return {}
        _puertosConfigurados[containerId] = estadoContenedor.puertosConfigurados(attrs)
    return _puertosConfigurados[containerId]


def _all_container_infos(client, marcarFinalizados: bool = False) -> list[dict]:
    """Resumen de todos los contenedores.

    Args:
        client: Cliente de Docker.
        marcarFinalizados: Añade ``finalizado: True`` a los de un solo uso ya
            terminados. La política de reinicio no viene en el listado, así que
            cuesta un ``inspect`` por cada contenedor que salió con código 0.
            Añade también ``error_salida`` con el código a los que terminaron
            con error; uno detenido a propósito no lo lleva. Y completa
            ``ports`` con los configurados si el listado no trae ninguno.
    """
    infos = []
    listado = client.api.containers(all=True)
    for borrado in set(_puertosConfigurados) - {raw.get("Id") for raw in listado}:
        _puertosConfigurados.pop(borrado, None)
    for raw in listado:
        try:
            info = _container_info(raw)
        except (KeyError, TypeError, ValueError):
            continue  # un contenedor corrupto no debe tumbar todo el listado
        if marcarFinalizados:
            info["ports"] = info["ports"] or _puertos_configurados(client, raw["Id"])
            texto = raw.get("Status") or ""
            codigo = estadoContenedor.codigoSalida(texto)
            if estadoContenedor.salioBien(texto):
                if _cumple(client, raw["Id"], estadoContenedor.noSeRelanza):
                    info["finalizado"] = True
            elif codigo is not None and (
                    codigo not in estadoContenedor.codigosDeParada
                    or codigo == estadoContenedor.codigoMatado
                    and _cumple(client, raw["Id"], estadoContenedor.sinMemoria)):
                info["error_salida"] = codigo
        infos.append(info)
    return infos


def _cumple(client, containerId: str, condicion: Callable[[dict], bool]) -> bool:
    try:
        return condicion(client.api.inspect_container(containerId))
    except docker.errors.APIError as error:
        # Lo normal es que lo hayan borrado entre el listado y el inspect.
        logger.debug("No se pudo inspeccionar %s: %s", containerId[:12], error)
        return False


def _user_ref(ci: dict) -> dict:
    return {"name": ci["name"], "project": ci["project"], "status": ci["status"]}


# ── Containers ────────────────────────────────────────────────────────────────
@app.get("/api/containers")
def list_containers():
    infos = _all_container_infos(get_docker(), marcarFinalizados=True)
    # Marca solo los protegidos: la interfaz les quita detener, pausar y
    # eliminar. El resto de entradas no cambia.
    conNueva = {ident[:12] for ident in _comprobadorImagenes.contenedoresConNueva()}
    for ci in infos:
        if _es_protegido(ci["name"]):
            ci["protegido"] = True
        if ci["id"] in conNueva:
            ci["imagen_nueva"] = True
    return infos


# ── Contenedores protegidos ───────────────────────────────────────────────────
# [docker] contenedores_protegidos: por defecto el Caddy propio, que es la
# puerta de entrada de esta web también por HTTP. Detenerlo, pausarlo,
# eliminarlo o sacarlo de su red deja la web sin acceso, y desde aquí ya no se
# podría deshacer. Reiniciarlo sí se permite: vuelve solo, con --resume.
def _es_protegido(nombre: str) -> bool:
    return nombre in cfg_ini.contenedoresProtegidos


def _exigir_no_protegido(contenedor, accion: str) -> None:
    """Rechaza con 409 una acción que dejaría la web sin acceso.

    Raises:
        HTTPException: 409 si el contenedor está en la lista de protegidos.
    """
    if _es_protegido(contenedor.name):
        raise HTTPException(
            409,
            f"{contenedor.name} está protegido: es la puerta de entrada de esta web (también por HTTP) "
            f"y {accion} te dejaría sin acceso. Si de verdad hace falta, hazlo en el servidor con "
            "docker compose. Reiniciarlo sí se puede desde aquí.",
        )


@app.post("/api/projects/{project}/{op}")
def project_action(project: str, op: str):
    """Acción masiva sobre todos los contenedores de un stack de compose.

    Al detener se saltan los contenedores protegidos: el stack de
    DockerManager se detiene entero salvo su proxy.
    """
    if op not in ("start", "stop", "restart"):
        raise HTTPException(400, "Operación inválida")
    client = get_docker()
    members = client.containers.list(all=True, filters={"label": f"{PROJECT_LABEL}={project}"})
    if not members:
        raise HTTPException(404, "Stack no encontrado")
    skipped = [c.name for c in members if op == "stop" and _es_protegido(c.name)]
    members = [c for c in members if c.name not in skipped]
    errors = []
    for c in members:
        try:
            getattr(c, op)()
        except Exception as e:
            errors.append(f"{c.name}: {e}")
    if errors:
        raise HTTPException(500, "; ".join(errors))
    return {"status": op, "containers": len(members), "skipped": skipped}


_PORT_PROTOCOLS = {"tcp", "udp", "sctp"}
_RESTART_POLICIES = {"no", "always", "unless-stopped", "on-failure"}


def _parse_port(value: str) -> int:
    if not value.isdigit() or not 1 <= int(value) <= 65535:
        raise HTTPException(400, f"Puerto inválido: '{value}' (debe ser un número entre 1 y 65535)")
    return int(value)


def _parse_port_binding(spec: str) -> tuple[str, int] | None:
    """Convierte ``"8080:80/tcp"`` en ``("80/tcp", 8080)``.

    Raises:
        HTTPException: 400 si el puerto o el protocolo no son válidos (antes un
            puerto no numérico acababa en un 500 genérico).
    """
    parts = spec.split(":")
    if len(parts) != 2:
        return None
    host_port, container_port = parts
    proto = "tcp"
    if "/" in container_port:
        container_port, proto = container_port.split("/", 1)
    if proto not in _PORT_PROTOCOLS:
        raise HTTPException(400, f"Protocolo inválido: '{proto}' (tcp, udp o sctp)")
    return f"{_parse_port(container_port)}/{proto}", _parse_port(host_port)


@app.post("/api/containers/create")
def create_container(body: dict):
    client = get_docker()
    image = (body.get("image") or "").strip()
    if not image or len(image) > 256:
        raise HTTPException(400, "Imagen inválida")
    restart_policy = body.get("restart_policy", "no")
    if restart_policy not in _RESTART_POLICIES:
        raise HTTPException(400, "Política de reinicio inválida")
    try:
        port_bindings = {}
        for p in body.get("ports", [])[:20]:
            p = str(p).strip()
            if not p or len(p) > 30:
                continue
            binding = _parse_port_binding(p)
            if binding:
                port_bindings[binding[0]] = binding[1]

        volumes = {}
        for v in body.get("volumes", [])[:20]:
            v = str(v).strip()
            if not v or len(v) > 512:
                continue
            parts = v.split(":")
            if len(parts) >= 2:
                mode = parts[2] if len(parts) > 2 else "rw"
                volumes[parts[0]] = {"bind": parts[1], "mode": mode}

        env = [str(e).strip() for e in body.get("env", [])[:50] if str(e).strip() and len(str(e)) < 512]
        network = (body.get("network") or "").strip() or None
        command = (body.get("command") or "").strip() or None
        name    = (body.get("name") or "").strip() or None

        c = client.containers.run(
            image=image,
            name=name,
            ports=port_bindings if port_bindings else None,
            environment=env if env else None,
            volumes=volumes if volumes else None,
            restart_policy={"Name": restart_policy},
            network=network,
            command=command,
            detach=True,
        )
        return {"status": "created", "id": c.short_id, "name": c.name}
    except HTTPException:
        raise
    except docker.errors.ImageNotFound:
        raise HTTPException(404, f"Imagen '{image}' no encontrada. Haz pull primero.")
    except Exception as e:
        raise HTTPException(500, str(e))


@app.post("/api/containers/{container_id}/start")
def start_container(container_id: str):
    client = get_docker()
    try:
        get_container(client, container_id).start()
        return {"status": "started"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))


@app.post("/api/containers/{container_id}/stop")
def stop_container(container_id: str):
    client = get_docker()
    try:
        contenedor = get_container(client, container_id)
        _exigir_no_protegido(contenedor, "detenerlo")
        contenedor.stop()
        return {"status": "stopped"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))


@app.post("/api/containers/{container_id}/restart")
def restart_container(container_id: str):
    client = get_docker()
    try:
        get_container(client, container_id).restart()
        return {"status": "restarted"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))


@app.post("/api/containers/{container_id}/pause")
def pause_container(container_id: str):
    client = get_docker()
    try:
        contenedor = get_container(client, container_id)
        _exigir_no_protegido(contenedor, "pausarlo")
        contenedor.pause()
        return {"status": "paused"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))


@app.post("/api/containers/{container_id}/unpause")
def unpause_container(container_id: str):
    client = get_docker()
    try:
        get_container(client, container_id).unpause()
        return {"status": "unpaused"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))


@app.delete("/api/containers/{container_id}")
def remove_container(container_id: str):
    client = get_docker()
    try:
        contenedor = get_container(client, container_id)
        _exigir_no_protegido(contenedor, "eliminarlo")
        contenedor.remove(force=True)
        return {"status": "removed"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))


@app.get("/api/containers/{container_id}/inspect")
def inspect_container(container_id: str):
    client = get_docker()
    c = get_container(client, container_id)
    a = c.attrs
    net = a.get("NetworkSettings", {})
    networks = {}
    for name, cfg in (net.get("Networks") or {}).items():
        networks[name] = {
            "ip": cfg.get("IPAddress", ""),
            "gateway": cfg.get("Gateway", ""),
            "mac": cfg.get("MacAddress", ""),
        }
    mounts = [
        {"type": m.get("Type"), "source": m.get("Source", ""),
         "destination": m.get("Destination", ""), "mode": m.get("Mode", ""), "rw": m.get("RW", True)}
        for m in (a.get("Mounts") or [])
    ]
    cfg = a.get("Config", {})
    host_cfg = a.get("HostConfig", {})
    return {
        "id": a["Id"][:12], "name": a["Name"].lstrip("/"),
        "image": cfg.get("Image", ""),
        "created": a.get("Created", "")[:19].replace("T", " "),
        "status": a["State"]["Status"],
        "started_at": a["State"].get("StartedAt", "")[:19].replace("T", " "),
        "restart_policy": host_cfg.get("RestartPolicy", {}).get("Name", "no"),
        "hostname": cfg.get("Hostname", ""),
        "env": cfg.get("Env") or [], "cmd": cfg.get("Cmd") or [],
        "networks": networks, "mounts": mounts,
        "cpu_shares": host_cfg.get("CpuShares", 0),
        "memory_limit": host_cfg.get("Memory", 0),
    }


# ── Límites ───────────────────────────────────────────────────────────────────
def _servidorDocker(client) -> limites.Servidor:
    info = client.info()
    return limites.Servidor(memoria=info.get("MemTotal") or 0, cpus=info.get("NCPU") or 1)


@app.get("/api/containers/{container_id}/limites")
def container_limits(container_id: str) -> dict:
    """Memoria, CPU y política de reinicio en vigor (ver limites.py)."""
    client = get_docker()
    contenedor = get_container(client, container_id)
    return {**limites.leer(contenedor.attrs, _servidorDocker(client)), "protegido": _es_protegido(contenedor.name),
            "compose": PROJECT_LABEL in (contenedor.labels or {})}


@app.put("/api/containers/{container_id}/limites")
def container_limits_update(container_id: str, body: dict) -> dict:
    """Cambia los límites en caliente, sin recrear ni reiniciar el contenedor."""
    client = get_docker()
    contenedor = get_container(client, container_id)
    _exigir_no_protegido(contenedor, "limitarlo o quitarle el reinicio automático")
    try:
        enUso = None
        if contenedor.status == "running" and "memoriaMb" in body:
            enUso = consumo.memoriaUsada(contenedor.stats(stream=False).get("memory_stats") or {})
        cuerpo = limites.cuerpoActualizacion(contenedor.attrs, body, _servidorDocker(client), enUso)
        # Sin docker-py: su update_container no admite NanoCpus (ver limites.py).
        respuesta = client.api._post_json(client.api._url("/containers/{0}/update", contenedor.id), data=cuerpo)
        resultado = client.api._result(respuesta, json=True)
    except limites.LimiteInvalido as e:
        raise HTTPException(400, str(e))
    except docker.errors.APIError as e:
        raise HTTPException(409 if e.status_code == 409 else 500, e.explanation or str(e))
    return {"ok": True, "avisos": resultado.get("Warnings") or []}


@app.get("/api/containers/{container_id}/processes")
def container_processes(container_id: str):
    client = get_docker()
    c = get_container(client, container_id)
    if c.status != "running":
        raise HTTPException(400, "El contenedor no está corriendo")
    try:
        top = c.top()
        return {"titles": top.get("Titles", []), "processes": top.get("Processes", [])}
    except Exception as e:
        raise HTTPException(500, str(e))


@app.get("/api/containers/{container_id}/stats_once")
def container_stats_once(container_id: str):
    client = get_docker()
    c = get_container(client, container_id)
    if c.status != "running":
        return _parse_stats({})
    try:
        return {**_parse_stats(c.stats(stream=False)), **estadoContenedor.actividad(c.attrs)}
    except Exception as e:
        raise HTTPException(500, str(e))


@app.get("/api/containers/{container_id}/logs/download")
def download_logs(container_id: str):
    client = get_docker()
    c = get_container(client, container_id)
    try:
        logs = c.logs(stream=False, timestamps=True).decode("utf-8", errors="replace")
        from fastapi.responses import Response as FResponse
        return FResponse(
            content=logs, media_type="text/plain",
            headers={"Content-Disposition": f'attachment; filename="{c.name}.log"'},
        )
    except Exception as e:
        raise HTTPException(500, str(e))


@app.get("/api/containers/{container_id}/fallos")
def container_fallos(container_id: str, horas: int | None = Query(None, ge=1, le=8760)) -> dict:
    """Comprobaciones de salud fallidas y errores de los logs de un contenedor.

    Args:
        container_id: Id o nombre del contenedor.
        horas: Solo los errores de los logs de las últimas ``horas``; sin él, sin límite de tiempo.

    Returns:
        ``salud`` (ver ``fallos.leerSalud``) y ``logs`` (ver ``fallos.leerLogs``).

    Raises:
        HTTPException: 404 si el contenedor no existe; 500 si Docker no puede leer los logs.
    """
    client = get_docker()
    contenedor = get_container(client, container_id)
    try:
        return {"salud": fallos.leerSalud(contenedor.attrs), "logs": fallos.leerLogs(contenedor, horas)}
    except Exception as error:
        raise HTTPException(500, str(error))


@app.post("/api/containers/{container_id}/networks/connect")
def network_connect(container_id: str, body: dict):
    client = get_docker()
    network_name = (body.get("network") or "").strip()
    if not network_name:
        raise HTTPException(400, "Se requiere 'network'")
    try:
        client.networks.get(network_name).connect(container_id)
        return {"status": "connected"}
    except docker.errors.NotFound:
        raise HTTPException(404, "Red no encontrada")
    except Exception as e:
        raise HTTPException(500, str(e))


@app.post("/api/containers/{container_id}/networks/disconnect")
def network_disconnect(container_id: str, body: dict):
    client = get_docker()
    network_name = (body.get("network") or "").strip()
    if not network_name:
        raise HTTPException(400, "Se requiere 'network'")
    try:
        # Sin su red de Compose, Caddy ya no llega a la app.
        _exigir_no_protegido(get_container(client, container_id), "desconectarlo de una red")
        client.networks.get(network_name).disconnect(container_id)
        return {"status": "disconnected"}
    except HTTPException:
        raise
    except docker.errors.NotFound:
        raise HTTPException(404, "Red no encontrada")
    except Exception as e:
        raise HTTPException(500, str(e))


def _cpu_pct(s: dict) -> float | None:
    """Porcentaje de CPU de una muestra de `docker stats`.

    Args:
        s: Muestra tal y como la devuelve la API de Docker.

    Returns:
        El porcentaje, o None si la muestra no permite calcularlo. Un 0.0 es
        siempre una medición real: el contenedor está en reposo.
    """
    cpu, precpu = s.get("cpu_stats") or {}, s.get("precpu_stats") or {}
    # Docker omite system_cpu_usage en la primera muestra de un stream y con el
    # contenedor parado: no hay lectura anterior con la que comparar.
    if not cpu.get("system_cpu_usage") or not precpu.get("system_cpu_usage"):
        return None
    cpu_delta = cpu["cpu_usage"]["total_usage"] - precpu["cpu_usage"]["total_usage"]
    sys_delta = cpu["system_cpu_usage"] - precpu["system_cpu_usage"]
    # El contador del contenedor vuelve a cero al reiniciarlo.
    if sys_delta <= 0 or cpu_delta < 0:
        return None
    num_cpus = cpu.get("online_cpus") or len(cpu["cpu_usage"].get("percpu_usage") or [1])
    return round(cpu_delta / sys_delta * num_cpus * 100.0, 2)


def _parse_stats(s: dict) -> dict:
    """Resume una muestra de `docker stats` para la web.

    Args:
        s: Muestra de la API de Docker; vacía si el contenedor no está en marcha.

    Returns:
        CPU, memoria y red. Las métricas de CPU y memoria sin medición van a
        None, para que la web conserve el último valor en vez de mostrar un cero.
    """
    mem       = s.get("memory_stats") or {}
    mem_usage = mem_limit = mem_pct = None
    if "usage" in mem:
        mem_usage = consumo.memoriaUsada(mem)
        mem_limit = mem.get("limit", 1)
        mem_pct   = round((mem_usage / mem_limit * 100) if mem_limit else 0, 2)
    net_rx, net_tx = 0, 0
    for iface in (s.get("networks") or {}).values():
        net_rx += iface.get("rx_bytes", 0)
        net_tx += iface.get("tx_bytes", 0)
    return {
        "cpu_pct": _cpu_pct(s),
        "mem_usage": mem_usage, "mem_limit": mem_limit, "mem_pct": mem_pct,
        "net_rx": net_rx, "net_tx": net_tx,
    }


# ── Images ────────────────────────────────────────────────────────────────────
@app.get("/api/images")
def list_images():
    client = get_docker()
    users: dict[str, list] = defaultdict(list)
    for ci in _all_container_infos(client):
        users[ci["image_id"]].append(_user_ref(ci))
    result = []
    for img in client.images.list():
        sid = img.id.replace("sha256:", "")[:12]
        result.append({
            "id": sid, "tags": img.tags,
            "size_mb": round(img.attrs["Size"] / (1024**2), 1), "created": img.attrs["Created"][:10],
            "used_by": users.get(sid, []),
        })
    return result


@app.delete("/api/images/{image_id}")
def remove_image(image_id: str, force: bool = False):
    client = get_docker()
    try:
        client.images.remove(image_id, force=force)
        return {"status": "removed"}
    except docker.errors.ImageNotFound:
        raise HTTPException(404, "Imagen no encontrada")
    except docker.errors.APIError as e:
        raise HTTPException(409 if e.status_code == 409 else 500, e.explanation or str(e))
    except Exception as e:
        raise HTTPException(500, str(e))


@app.post("/api/images/pull")
def pull_image(body: dict):
    tag = (body.get("tag") or "").strip()
    if not tag or len(tag) > 256:
        raise HTTPException(400, "Tag inválido")
    try:
        get_docker().images.pull(tag)
        return {"status": "pulled", "tag": tag}
    except Exception as e:
        raise HTTPException(500, str(e))


@app.get("/api/images/{image_id}/history")
def image_history(image_id: str):
    client = get_docker()
    try:
        return [
            {"created_by": (h.get("CreatedBy") or "").replace("/bin/sh -c #(nop) ", "").strip()[:120],
             "size": h.get("Size", 0), "tags": h.get("Tags") or []}
            for h in client.api.history(image_id)
        ]
    except docker.errors.ImageNotFound:
        raise HTTPException(404, "Imagen no encontrada")
    except Exception as e:
        raise HTTPException(500, str(e))


# ── Volumes ───────────────────────────────────────────────────────────────────
@app.get("/api/volumes")
def list_volumes():
    client = get_docker()
    users: dict[str, list] = defaultdict(list)
    for ci in _all_container_infos(client):
        for vol in ci["volumes"]:
            users[vol].append(_user_ref(ci))
    return [
        {"name": v.name, "driver": v.attrs.get("Driver", ""),
         "mountpoint": v.attrs.get("Mountpoint", ""),
         "created": (v.attrs.get("CreatedAt") or "")[:10], "labels": v.attrs.get("Labels") or {},
         "used_by": users.get(v.name, [])}
        for v in client.volumes.list()
    ]


@app.delete("/api/volumes/{volume_name}")
def remove_volume(volume_name: str):
    client = get_docker()
    try:
        client.volumes.get(volume_name).remove()
        return {"status": "removed"}
    except docker.errors.NotFound:
        raise HTTPException(404, "Volumen no encontrado")
    except docker.errors.APIError as e:
        raise HTTPException(409 if e.status_code == 409 else 500, e.explanation or str(e))
    except Exception as e:
        raise HTTPException(500, str(e))


# ── Networks ──────────────────────────────────────────────────────────────────
@app.get("/api/networks")
def list_networks():
    client = get_docker()
    result = []
    for n in client.networks.list():
        a = n.attrs
        ipam = a.get("IPAM", {}).get("Config") or []
        result.append({
            "id": a["Id"][:12], "name": n.name, "driver": a.get("Driver", ""),
            "scope": a.get("Scope", ""), "subnet": ipam[0].get("Subnet", "") if ipam else "",
            "internal": a.get("Internal", False), "containers": len(a.get("Containers") or {}),
        })
    return result


@app.delete("/api/networks/{network_id}")
def remove_network(network_id: str):
    client = get_docker()
    try:
        client.networks.get(network_id).remove()
        return {"status": "removed"}
    except docker.errors.NotFound:
        raise HTTPException(404, "Red no encontrada")
    except Exception as e:
        raise HTTPException(500, str(e))


# ── System ────────────────────────────────────────────────────────────────────
@app.get("/api/system/info")
def system_info():
    client = get_docker()
    try:
        info = client.info()
        version = client.version()
        host_ip = ""
        try:
            host_ip = socket.gethostbyname(socket.gethostname())
        except Exception:
            pass
        return {
            "app_version": __version__,
            "docker_version": version.get("Version", ""), "api_version": version.get("ApiVersion", ""),
            "os": info.get("OperatingSystem", ""), "kernel": info.get("KernelVersion", ""),
            "arch": info.get("Architecture", ""), "hostname": info.get("Name", ""),
            "host_ip": host_ip, "cpus": info.get("NCPU", 0),
            "memory_gb": round(info.get("MemTotal", 0) / (1024**3), 2),
            "containers_running": info.get("ContainersRunning", 0),
            "containers_stopped": info.get("ContainersStopped", 0),
            "containers_paused": info.get("ContainersPaused", 0),
            "images": info.get("Images", 0),
            "storage_driver": info.get("Driver", ""), "logging_driver": info.get("LoggingDriver", ""),
        }
    except Exception as e:
        raise HTTPException(500, str(e))


@app.get("/api/system/host")
def host_stats():
    cpu  = servidor.lector.porcentaje_cpu_total()
    mem  = psutil.virtual_memory()
    disk = psutil.disk_usage("/")
    return {
        "cpu_pct": cpu, "mem_total": mem.total, "mem_used": mem.used, "mem_pct": mem.percent,
        "disk_total": disk.total, "disk_used": disk.used,
        "disk_pct": round(disk.used / disk.total * 100, 1),
        "cpu_temp": servidor.lector.temperatura_cpu(),
        "temp_warn": cfg_ini.servidorTempAviso, "temp_crit": cfg_ini.servidorTempCritica,
    }


@app.get("/api/system/metrics")
def host_metrics():
    """Métricas detalladas del host para el panel «Servidor» (ver servidor.py)."""
    try:
        return servidor.lector.leer()
    except OSError as e:
        raise HTTPException(500, f"No se pudieron leer las métricas del servidor: {e}")


@app.post("/api/system/prune")
def system_prune():
    client = get_docker()
    try:
        c_r = client.containers.prune()
        i_r = client.images.prune(filters={"dangling": True})
        v_r = client.volumes.prune()
        n_r = client.networks.prune()
        freed = (c_r.get("SpaceReclaimed") or 0) + (i_r.get("SpaceReclaimed") or 0) + (v_r.get("SpaceReclaimed") or 0)
        return {
            "status": "ok", "freed_mb": round(freed / (1024**2), 1),
            "containers_deleted": len(c_r.get("ContainersDeleted") or []),
            "images_deleted": len(i_r.get("ImagesDeleted") or []),
            "volumes_deleted": len(v_r.get("VolumesDeleted") or []),
            "networks_deleted": len(n_r.get("NetworksDeleted") or []),
        }
    except Exception as e:
        raise HTTPException(500, str(e))


# ── Limpieza selectiva ────────────────────────────────────────────────────────
# Ver limpieza.py: imágenes y volúmenes que no usa ningún contenedor y tienen
# cierta antigüedad. GET devuelve la vista previa; POST borra.
def _cleanup_days(dias: int | None) -> int:
    try:
        return limpieza.validarDias(cfg_ini.CLEANUP_DEFAULT_DAYS if dias is None else dias,
                                    cfg_ini.CLEANUP_MAX_DAYS)
    except limpieza.LimpiezaInvalida as e:
        raise HTTPException(400, str(e))


@app.get("/api/limpieza")
def cleanup_preview(dias: int | None = None):
    try:
        return limpieza.candidatos(get_docker(), _cleanup_days(dias))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))


@app.post("/api/limpieza")
def cleanup_run(body: dict):
    dias = body.get("dias")
    if dias is not None and not isinstance(dias, int):
        raise HTTPException(400, "'dias' debe ser un número entero")
    tipos = body.get("tipos")
    if not isinstance(tipos, list):
        raise HTTPException(400, "'tipos' debe ser una lista")
    try:
        return {"status": "ok", **limpieza.limpiar(get_docker(), _cleanup_days(dias), set(tipos))}
    except limpieza.LimpiezaInvalida as e:
        raise HTTPException(400, str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))


# ── Copias ────────────────────────────────────────────────────────────────────
# Ver copias.py: se prepara un .tar.gz temporal con las carpetas elegidas y se
# descarga en el equipo desde el que se usa el panel.
intervaloCaducidadCopiasSegundos = 60
intervaloProgramadasSegundos = 30
_carpetaProgramadas = os.path.abspath(cfg_ini.copiasCarpeta or os.path.join(DATA_DIR, "copias-programadas"))
_servicioCopias = copias.ServicioCopias(
    docker.from_env, os.path.join(DATA_DIR, copias.nombreCarpeta), cfg_ini.copiasCaducidadMinutos * 60,
    cfg_ini.copiasEspacioLibreMinimoMb * 1024**2, cfg_ini.contenedoresProtegidos,
    # Dentro de Docker, el hostname es el principio del id del contenedor.
    idPropio=socket.gethostname() if os.path.exists("/.dockerenv") else "",
    carpetasExcluidas=(_carpetaProgramadas,),
)
_almacenCarpeta = almacenCopias.AlmacenCarpeta(_carpetaProgramadas, cfg_ini.copiasEspacioLibreMinimoMb * 1024**2)
_carpetaProgramadasVisible = cfg_ini.copiasCarpetaServidor or _carpetaProgramadas
_servicioProgramadas = copiasProgramadas.ServicioProgramadas(
    _servicioCopias,
    restauracion.Restaurador(_servicioCopias, docker.from_env,
                             copiasProgramadas.guardarPrevia(_almacenCarpeta, _carpetaProgramadasVisible),
                             cfg_ini.contenedoresProtegidos),
    os.path.join(DATA_DIR, copiasProgramadas.nombreFichero), _almacenCarpeta,
    lambda texto, clave: _avisar("copias", texto, clave),
)
_tareasCopias: list[tareas.TareaPeriodica] = []
_codigosErrorCopias: dict[type[copias.ErrorCopia], int] = {
    copias.SeleccionInvalida: 400,
    copias.CopiaNoDisponible: 404,
    copias.CopiaEnCurso: 409,
}


def _iniciarCopias() -> None:
    _servicioCopias.recuperar()
    _tareasCopias.append(tareas.TareaPeriodica("copias-caducidad", _servicioCopias.borrarCaducada,
                                               intervaloCaducidadCopiasSegundos))
    _tareasCopias.append(tareas.TareaPeriodica("copias-programadas", _servicioProgramadas.revisar,
                                               intervaloProgramadasSegundos))
    for tarea in _tareasCopias:
        tarea.iniciar()


def _detenerCopias() -> None:
    for tarea in _tareasCopias:
        tarea.detener()
    _tareasCopias.clear()
    _servicioCopias.detener()


@app.exception_handler(copias.ErrorCopia)
def _errorCopia(request: Request, error: copias.ErrorCopia) -> JSONResponse:
    return JSONResponse({"detail": str(error)}, status_code=_codigosErrorCopias.get(type(error), 500))


@app.exception_handler(almacenCopias.ErrorAlmacen)
def _errorAlmacen(request: Request, error: almacenCopias.ErrorAlmacen) -> JSONResponse:
    return JSONResponse({"detail": str(error)}, status_code=502)


@app.get("/api/copias")
def backup_status() -> dict:
    """Copia en preparación o lista para descargar; ``copia`` es null si no hay ninguna."""
    return {"copia": _servicioCopias.estado(), "caducidadMinutos": cfg_ini.copiasCaducidadMinutos}


@app.get("/api/copias/carpetas")
def backup_folders() -> list[dict]:
    """Contenedores con las carpetas montadas que se pueden copiar."""
    return copias.carpetasDisponibles(get_docker().api.containers(all=True))


@app.post("/api/copias", status_code=202)
def backup_start(body: dict) -> dict:
    """Empieza a preparar una copia (ver ``copias.ServicioCopias.iniciar``)."""
    pausar, configuracion = body.get("pausar", True), body.get("configuracion", False)
    if not isinstance(pausar, bool) or not isinstance(configuracion, bool):
        raise HTTPException(400, "'pausar' y 'configuracion' deben ser true o false")
    return {"copia": _servicioCopias.iniciar(body.get("seleccion"), pausar, configuracion)}


@app.get("/api/copias/{ident}/descarga", response_class=FileResponse)
def backup_download(ident: str) -> FileResponse:
    """Descarga una copia lista. Se puede repetir hasta que caduque."""
    ruta, nombre = _servicioCopias.descarga(ident)
    # Content-Encoding explícito: si no, GZipMiddleware volvería a comprimir un
    # .tar.gz y quitaría el tamaño, y el navegador no podría enseñar el avance.
    return FileResponse(ruta, filename=nombre, media_type="application/gzip",
                        headers={"Content-Encoding": "identity", "Cache-Control": "no-store"})


@app.delete("/api/copias/{ident}")
def backup_discard(ident: str) -> dict:
    """Cancela la copia en preparación o borra la que está lista."""
    _servicioCopias.descartar(ident)
    return {"ok": True}


# ── Copias programadas ────────────────────────────────────────────────────────
# Ver copiasProgramadas.py (cuándo y qué), almacenCopias.py (dónde) y
# restauracion.py. Comparten con las manuales el servicio y su único trabajo.
@app.get("/api/copias/programadas")
def scheduled_backups() -> dict:
    return {**_servicioProgramadas.estado(), "carpeta": _carpetaProgramadasVisible,
            "carpetaPropia": bool(cfg_ini.copiasCarpeta)}


@app.post("/api/copias/programadas", status_code=201)
def scheduled_backup_create(body: dict) -> dict:
    return _servicioProgramadas.guardar(body)


@app.put("/api/copias/programadas/{ident}")
def scheduled_backup_update(ident: str, body: dict) -> dict:
    return _servicioProgramadas.guardar(body, ident)


@app.delete("/api/copias/programadas/{ident}")
def scheduled_backup_delete(ident: str) -> dict:
    """Borra la programación; las copias que ya hizo se conservan."""
    _servicioProgramadas.borrar(ident)
    return {"ok": True}


@app.post("/api/copias/programadas/{ident}/ejecutar", status_code=202)
def scheduled_backup_run(ident: str) -> dict:
    _servicioProgramadas.ejecutar(ident)
    return {"ok": True}


@app.get("/api/copias/programadas/{ident}/ficheros")
def scheduled_backup_files(ident: str) -> list[dict]:
    return _servicioProgramadas.ficheros(ident)


@app.get("/api/copias/programadas/{ident}/ficheros/{nombre}", response_class=FileResponse)
def scheduled_backup_download(ident: str, nombre: str) -> FileResponse:
    return FileResponse(_servicioProgramadas.rutaDescarga(ident, nombre), filename=nombre,
                        media_type="application/gzip",
                        headers={"Content-Encoding": "identity", "Cache-Control": "no-store"})


@app.post("/api/copias/programadas/{ident}/restaurar", status_code=202)
def scheduled_backup_restore(ident: str, body: dict) -> dict:
    """Sustituye los datos de los contenedores por los de una copia (ver restauracion.py)."""
    return {"copia": _servicioProgramadas.restaurar(ident, body.get("fichero"), body.get("contenedores"))}


@app.put("/api/ajustes/copias-s3")
def backup_s3_update(body: dict) -> dict:
    """Prueba la conexión con S3 y, si funciona, la guarda."""
    _servicioProgramadas.guardarS3(body)
    return {"ok": True}


@app.delete("/api/ajustes/copias-s3")
def backup_s3_delete() -> dict:
    _servicioProgramadas.borrarS3()
    return {"ok": True}


# ── Consumo e imágenes nuevas ─────────────────────────────────────────────────
# Hilos que miran los contenedores cada cierto tiempo (consumo.py, imagenesNuevas.py).
_repositorioConsumo = consumo.RepositorioConsumo(os.path.join(DATA_DIR, consumo.nombreFichero))
_muestreadorConsumo = consumo.MuestreadorConsumo(lambda: dockerProveedor.obtener(), _repositorioConsumo,
                                                 cfg_ini.consumoRetencionDias)
_comprobadorImagenes = imagenesNuevas.ComprobadorImagenes(
    lambda: dockerProveedor.obtener(), os.path.join(DATA_DIR, imagenesNuevas.nombreFichero), cfg_ini.imagenesHoras)
_tareasContenedores: list[tareas.TareaPeriodica] = []
intervaloImagenesSegundos = 300
maxHorasConsumo = 24 * 366


def _iniciarVigilanciaContenedores() -> None:
    if cfg_ini.consumoActivo:
        _tareasContenedores.append(tareas.TareaPeriodica("consumo", _muestreadorConsumo.muestrear,
                                                         cfg_ini.consumoIntervalo))
    if cfg_ini.imagenesComprobar:
        _tareasContenedores.append(tareas.TareaPeriodica("imagenes-nuevas", _comprobadorImagenes.comprobarSiToca,
                                                         intervaloImagenesSegundos))
    for tarea in _tareasContenedores:
        tarea.iniciar()


def _detenerVigilanciaContenedores() -> None:
    for tarea in _tareasContenedores:
        tarea.detener()
    _tareasContenedores.clear()
    _repositorioConsumo.cerrar()


@app.get("/api/containers/{container_id}/consumo")
def container_usage_history(container_id: str, horas: int = Query(24, ge=1, le=maxHorasConsumo)) -> dict:
    """Histórico de CPU y memoria de un contenedor (ver ``RepositorioConsumo.consultar``)."""
    nombre = get_container(get_docker(), container_id).name
    ahora = time.time()
    try:
        serie = _repositorioConsumo.consultar(nombre, ahora - horas * 3600, ahora)
    except sqlite3.Error as e:
        raise HTTPException(500, f"No se pudo leer el histórico de consumo: {e}")
    return {"activo": cfg_ini.consumoActivo, "retencionDias": cfg_ini.consumoRetencionDias, **serie}


@app.get("/api/imagenes-nuevas")
def image_updates() -> dict:
    """Último resultado de comparar las imágenes en uso con las publicadas."""
    return {"automatica": cfg_ini.imagenesComprobar, "horas": cfg_ini.imagenesHoras, **_comprobadorImagenes.estado()}


@app.post("/api/imagenes-nuevas", status_code=202)
def image_updates_check() -> dict:
    """Comprueba ahora, en segundo plano."""
    _comprobadorImagenes.solicitar()
    return {"ok": True}


# ── Proyectos de Compose ──────────────────────────────────────────────────────
_servicioProyectos = proyectosCompose.ServicioProyectos(
    cfg_ini.proyectosDir, lambda: get_docker().api.containers(all=True),
    lambda c: _noDetenibleDesdeTelegram(c["Id"], (c.get("Names") or [""])[0].lstrip("/")),
    os.path.join(DATA_DIR, "proyectos-anteriores"), proyectosCompose.buscarCompose())
_codigosErrorProyecto: dict[type[proyectosCompose.ErrorProyecto], int] = {
    proyectosCompose.ProyectoInexistente: 404,
    proyectosCompose.ConflictoProyecto: 409,
}


@app.exception_handler(proyectosCompose.ErrorProyecto)
def _errorProyecto(request: Request, error: proyectosCompose.ErrorProyecto) -> JSONResponse:
    return JSONResponse({"detail": str(error)}, status_code=_codigosErrorProyecto.get(type(error), 400))


# La ruta del proyecto puede llevar barras: va en la consulta o en el cuerpo.
@app.get("/api/proyectos")
def compose_projects() -> dict:
    return _servicioProyectos.listar()


@app.post("/api/proyectos", status_code=201)
def compose_project_create(body: dict) -> dict:
    return {"id": _servicioProyectos.crear(body.get("nombre"), body.get("contenido"))}


@app.get("/api/proyectos/ficheros")
def compose_project_files(proyecto: str) -> dict:
    return _servicioProyectos.leer(proyecto)


@app.put("/api/proyectos/ficheros")
def compose_project_save(body: dict) -> dict:
    """Valida y guarda el fichero de Compose o el .env. No despliega nada."""
    return _servicioProyectos.guardar(body.get("proyecto"), body.get("nombre"), body.get("contenido"),
                                      body.get("huella"))


@app.post("/api/proyectos/operacion", status_code=202)
def compose_project_run(body: dict) -> dict:
    """Despliega, actualiza, detiene o retira un proyecto en segundo plano."""
    return _servicioProyectos.operar(body.get("proyecto"), body.get("accion"))


# ── Actualización ─────────────────────────────────────────────────────────────
# El desplegable de la versión de la cabecera. Ver actualizacion.py: la app solo
# comprueba y deja la petición; actualiza el vigilante del host.
@app.get("/api/actualizacion")
def update_status(refrescar: bool = False):
    return {"ok": True, **actualizacion.estado(), "remota": actualizacion.version_remota(forzar=refrescar)}


@app.post("/api/actualizacion")
def update_request():
    try:
        return {"ok": True, **actualizacion.solicitar()}
    except actualizacion.VigilanteAusente as e:
        raise HTTPException(409, str(e))
    except OSError as e:
        raise HTTPException(500, f"No se pudo dejar la petición para el vigilante: {e}")


# ── Telegram ──────────────────────────────────────────────────────────────────
# Ver telegrama.py (conexión, lista blanca), avisos.py (qué se avisa) y
# configTelegram.py (de dónde sale la configuración: .env > web > config.ini).
# menuTelegram.py es el menú de botones que gestiona los contenedores.
# Sin token e IDs no arranca nada.
_telegram: telegrama.ServicioTelegram | None = None
_vigilancia: avisos.Vigilancia | None = None
_almacenTelegram = configTelegram.AlmacenTelegram(os.path.join(DATA_DIR, configTelegram.nombreFichero))
# Serializa guardar + reconfigurar: dos «Guardar» a la vez dejarían hilos huérfanos.
_cerrojoTelegram = threading.Lock()


def _avisar(categoria: str, texto: str, clave: str | None = None,
            teclado: telegrama.Teclado | None = None, criticidad: str = "") -> None:
    """Encola un aviso por Telegram si está activado. Nunca bloquea ni lanza.

    Sin ``criticidad`` se deduce del texto.
    """
    if _telegram is not None:
        criticidad = criticidad or avisos.criticidad(telegrama.textoPlano(texto))
        _telegram.avisar(categoria, texto, clave, teclado, criticidad)


def _noDetenibleDesdeTelegram(idContenedor: str, nombre: str) -> bool:
    """Si apagar el contenedor dejaría sin acceso: los protegidos y el propio DockerManager, que ejecuta el bot.

    Docker pone el ID corto del contenedor como hostname, y docker-compose.yml no lo cambia.
    """
    equipo = socket.gethostname()
    return _es_protegido(nombre) or (len(equipo) >= 12 and idContenedor.startswith(equipo))


def _listarContenedoresTelegram() -> list[dict]:
    return _all_container_infos(dockerProveedor.obtener(), marcarFinalizados=True)


def _disco_pct() -> float:
    return psutil.disk_usage(cfg_ini.servidorRutaDisco).percent


def _configTelegram() -> configTelegram.ConfigTelegram:
    return configTelegram.efectiva(cfg_ini, _almacenTelegram.leer())


def _construirTelegram(anterior: telegrama.ServicioTelegram | None = None) -> None:
    """Construye el servicio de Telegram y los hilos de vigilancia de lo que esté activado.

    Args:
        anterior: Servicio recién detenido al reconfigurar (ver ``ServicioTelegram.iniciar``).
    """
    global _telegram, _vigilancia
    config = _configTelegram()
    menu = menuTelegram.MenuContenedores(_listarContenedoresTelegram, dockerProveedor.obtener,
                                         _noDetenibleDesdeTelegram)
    comandos = avisos.crearComandos(__version__, _listarContenedoresTelegram, host_stats, menu.lista)
    _telegram = telegrama.construir(config.token, config.idsTexto, config.categoriasTexto, comandos,
                                    config.timeoutSegundos, menu, avisos.comandosVisibles,
                                    lambda aviso: _registro.registrarAviso(aviso))
    if _telegram is None:
        return
    _telegram.iniciar(anterior)

    _vigilancia = avisos.Vigilancia(_avisar, config.intervaloSegundos)
    # Solo se registra lo activado: VigilanteActualizaciones marca como avisado
    # lo que ve, y con la categoría apagada se perdería el aviso al encenderla.
    if _telegram.acepta("contenedores"):
        _vigilancia.vigilarEventos(
            lambda: docker.from_env().events(decode=True, filters={"type": "container"}),
            avisos.ProcesadorEventosDocker(config.reiniciosBucle, config.ventanaBucleMinutos * 60),
            menuTelegram.tecladoAviso,
        )
    if _telegram.acepta("logs"):
        _vigilancia.comprobarPeriodicamente(
            "logs", avisos.VigilanteLogs(dockerProveedor.obtener, menuTelegram.tecladoAviso).comprobar)
    if _telegram.acepta("recursos"):
        _vigilancia.comprobarPeriodicamente("recursos", avisos.VigilanteRecursos(
            servidor.lector.temperatura_cpu, _disco_pct, cfg_ini.servidorTempCritica, config.discoAvisoPct,
        ).comprobar)
        _vigilancia.comprobarPeriodicamente("recursos", consumo.VigilanteConsumo(
            _muestreadorConsumo.recientes, config.consumoMemoriaPct, config.consumoCpuPct, config.consumoMinutos,
        ).comprobar)
    if _telegram.acepta("actualizaciones"):
        _vigilancia.comprobarPeriodicamente("actualizaciones", avisos.VigilanteActualizaciones(
            actualizacion.version_remota, actualizacion.estado,
            avisos.EstadoPersistente(os.path.join(DATA_DIR, "telegram.json")), __version__,
        ).comprobar)
        _vigilancia.comprobarPeriodicamente("actualizaciones", _comprobadorImagenes.avisosPendientes)
    _vigilancia.iniciar()


def _iniciarTelegram() -> None:
    """Arranque de la app: servicio de Telegram y aviso de arranque."""
    with _cerrojoTelegram:
        _construirTelegram()
    _avisar("sistema", avisos.textoArranque(__version__, socket.gethostname()), "arranque")


def _detenerTelegram() -> None:
    if _vigilancia is not None:
        _vigilancia.detener()
    if _telegram is not None:
        _telegram.detener()


def _reconfigurarTelegram(antes: configTelegram.ConfigTelegram, ip: str) -> None:
    """Sustituye el servicio en marcha por uno con la configuración guardada ahora.

    Si cambian el token o los IDs, se avisa por el servicio *anterior*: así
    quien deja de recibir avisos se entera de que alguien lo ha cambiado.
    Llamar con ``_cerrojoTelegram`` adquirido.
    """
    global _telegram, _vigilancia
    anterior = _telegram
    if anterior is not None and antes.credenciales() != _configTelegram().credenciales():
        texto = avisos.textoCambioTelegram(ip)
        anterior.notificarSiempre(texto, "cambio-telegram", avisos.criticidad(telegrama.textoPlano(texto)))
    _detenerTelegram()
    _telegram, _vigilancia = None, None
    _construirTelegram(anterior)


def _comprobarTokenTelegram(token: str, timeout: int) -> str:
    return telegrama.ClienteTelegram(token, timeout).obtenerBot()


# ── Ajustes ───────────────────────────────────────────────────────────────────
# Pantalla «Ajustes»: solo lectura de lo que hay en config.ini/.env (ver
# ajustes.py) y la prueba de Telegram. Cambiar valores sigue siendo editar
# esos archivos y reiniciar.
@app.get("/api/ajustes")
def settings_summary():
    usuario = (load_config() or {}).get("username")
    config = _configTelegram()
    datos = ajustes.resumen(configTelegram.vistaConfig(cfg_ini, config), usuario, _telegram is not None)
    datos["cuenta"].update(segundoFactor=_segundoFactor.activo(),
                           codigosRecuperacion=_segundoFactor.recuperacionRestantes())
    datos["telegram"].update(configTelegram.detalles(config, bool(_almacenTelegram.leer())))
    return {"ok": True, "version": __version__, **datos}


@app.put("/api/ajustes/telegram")
def settings_telegram_update(body: dict, request: Request):
    """Guarda la configuración de Telegram desde la web y la aplica sin reiniciar.

    Solo se cambian los campos enviados. El token se valida contra Telegram
    (``getMe``) antes de guardarlo y nunca se devuelve.
    """
    with _cerrojoTelegram:
        antes = _configTelegram()
        try:
            nuevo = configTelegram.aplicarCambios(
                body, _almacenTelegram.leer(), cfg_ini,
                lambda token: _comprobarTokenTelegram(token, antes.timeoutSegundos))
        except telegrama.ConfiguracionInvalida as e:
            raise HTTPException(400, str(e))
        try:
            _almacenTelegram.guardar(nuevo)
        except OSError as e:
            raise HTTPException(500, f"No se pudo guardar la configuración de Telegram: {e}")
        _reconfigurarTelegram(antes, _client_ip(request))
        return {"ok": True, "activo": _telegram is not None}


@app.delete("/api/ajustes/telegram")
def settings_telegram_reset(request: Request):
    """Borra lo guardado desde la web: vuelven a mandar el .env y config.ini."""
    with _cerrojoTelegram:
        antes = _configTelegram()
        try:
            _almacenTelegram.borrar()
        except OSError as e:
            raise HTTPException(500, f"No se pudo borrar la configuración de Telegram: {e}")
        _reconfigurarTelegram(antes, _client_ip(request))
        return {"ok": True, "activo": _telegram is not None}


@app.post("/api/ajustes/telegram/prueba")
def settings_telegram_test():
    if _telegram is None:
        raise HTTPException(409, "Telegram no está activo: revisa TELEGRAM_BOT_TOKEN y TELEGRAM_IDS_PERMITIDOS en el .env")
    if not _telegram.enviarPrueba(ajustes.textoPrueba(__version__, socket.gethostname())):
        raise HTTPException(429, "No se pudo encolar la prueba: hay demasiados avisos pendientes")
    return {"ok": True}


# ── HTTPS (Caddy propio) ──────────────────────────────────────────────────────
# Toda la lógica vive en tls.ServicioTls; aquí solo se traduce HTTP <-> servicio.
# Los errores del dominio ya traen el mensaje escrito para el administrador.
NOMBRE_DESCARGA_CA = "dockermanager-ca.crt"
_servicioTls = tls.ServicioTls(tls.ConfigTls.desdeConfig(cfg_ini))
_codigosErrorTls: dict[type[tls.ErrorTls], int] = {
    tls.ErrorValidacion: 400,
    tls.ErrorConflicto: 409,
    tls.ErrorCaddy: 502,
}


def _host_actual(request: Request) -> str:
    """Dirección por la que ha llegado la petición, sin puerto.

    Caddy reenvía el Host original, que es lo que el administrador tiene en
    la barra del navegador.
    """
    return tls.hostSinPuerto(request.headers.get("host"))


def _origen_prueba_https(request: Request) -> str:
    """Origen del puerto HTTPS por la misma dirección que la petición.

    Acaba en la cabecera CSP y el Host lo escribe el cliente: un «;» colaría
    directivas. Solo se usa si es un nombre o una IP válidos.
    """
    nombre = tls.normalizarNombres([_host_actual(request)])
    return tls.origenHttps(nombre[0] if nombre else "localhost", _servicioTls.config.puertoHttps)


def _ejecutar_tls(operacion, accion: str):
    """Ejecuta una operación del servicio y traduce sus errores a HTTP."""
    try:
        return operacion()
    except tls.ErrorTls as error:
        logger.warning("[tls] %s rechazado: %s", accion, error.mensaje)
        raise HTTPException(_codigosErrorTls.get(type(error), 400), error.mensaje)
    except OSError as error:
        logger.error("[tls] %s: no se pudo guardar el estado: %s", accion, error)
        raise HTTPException(500, f"No se pudo guardar el estado del HTTPS: {error}")


@app.get("/ca.crt")
def download_ca():
    """Certificado raíz de la CA interna de Caddy, para instalarlo en cada aparato.

    Público a propósito, sin sesión: es la única forma de que un aparato nuevo
    pueda confiar en el servidor. Es la parte pública de la CA (viaja en cada
    handshake TLS); la clave privada se queda en el volumen de Caddy, que esta
    aplicación ni siquiera monta.
    """
    try:
        raiz = _servicioTls.raizCa()
    except tls.ErrorTls:
        raise HTTPException(404, "Todavía no hay CA: emite el certificado desde Ajustes > HTTPS")
    # Este tipo MIME es lo que hace que Android ofrezca instalarlo como
    # certificado y que Safari lo trate como perfil. inline y no attachment:
    # con attachment Safari lo guarda en Archivos en vez de ofrecer instalarlo.
    return Response(raiz, media_type="application/x-x509-ca-cert", headers={
        "Content-Disposition": f'inline; filename="{NOMBRE_DESCARGA_CA}"',
        "Cache-Control": "no-store",
    })


@app.get("/api/ajustes/https")
def https_status(request: Request):
    """Estado del HTTPS para la sección Ajustes > HTTPS."""
    host = _host_actual(request)
    return {
        **_servicioTls.estadoPublico(host),
        "httpsEnUso": _es_https(request),
        "origenPrueba": _origen_prueba_https(request),
        "nombreCa": NOMBRE_DESCARGA_CA,
    }


@app.post("/api/ajustes/https/emitir")
def https_issue(request: Request):
    """Emite (o reemite) el certificado para las direcciones de este servidor."""
    host = _host_actual(request)
    nombres = _ejecutar_tls(
        lambda: _servicioTls.emitirCertificado(_servicioTls.nombresSugeridos(host), host), "emitir")
    return {"ok": True, "nombres": nombres, "activo": _servicioTls.httpsActivo()}


@app.post("/api/ajustes/https/activar")
def https_enable(request: Request):
    host = _host_actual(request)
    _ejecutar_tls(lambda: _servicioTls.activar(host), "activar")
    return {"ok": True, "origen": _origen_prueba_https(request)}


@app.post("/api/ajustes/https/desactivar")
def https_disable():
    _ejecutar_tls(_servicioTls.desactivar, "desactivar")
    return {"ok": True}


@app.post("/api/ajustes/https/comprobar")
def https_check(request: Request):
    """Deja el puerto HTTPS contestando para que el navegador lo pruebe."""
    _ejecutar_tls(_servicioTls.levantarComprobacion, "comprobar")
    return {"ok": True, "url": f"{_origen_prueba_https(request)}/api/health"}


@app.put("/api/ajustes/https/puertos")
def https_ports(body: dict):
    estado = _ejecutar_tls(
        lambda: _servicioTls.elegirPuertos(body.get("puertoHttp"), body.get("puertoHttps")), "puertos")
    return {"ok": True, "puertoHttp": estado["puertoHttp"], "puertoHttps": estado["puertoHttps"],
            "pendientes": _servicioTls.puertosPendientes()}


@app.get("/api/ajustes/https/diagnostico")
def https_diagnostics(request: Request):
    return _servicioTls.diagnosticar(_host_actual(request))


# ── Conexiones y auditoría ────────────────────────────────────────────────────
# Ventana «Conexiones». Solo lectura; lo escriben el muestreo y el middleware
# de auditoría (ver «Registro de actividad» más arriba).
_DIRECCIONES = {conexiones.entrante, conexiones.saliente}
_LIMITE_POR_DEFECTO = 1000


@app.get("/api/conexiones")
def connections_list(contenedor: str | None = None, ip: str | None = None,
                     direccion: str | None = None, limite: int = _LIMITE_POR_DEFECTO):
    """Conexiones TCP vistas en cada contenedor y en el servidor."""
    if direccion and direccion not in _DIRECCIONES:
        raise HTTPException(400, "'direccion' debe ser 'entrante' o 'saliente'")
    try:
        filas = _registro.consultarConexiones(contenedor, ip, direccion, limite)
    except sqlite3.Error as e:
        raise HTTPException(500, f"No se pudo leer el registro de conexiones: {e}")
    for fila in filas:
        # La etiqueta es la de cuando se vio: esa IP puede ser hoy de otro contenedor.
        etiquetas = {fila["ip"]: fila["origen"]} if fila["origen"] else {}
        fila["ambito"] = trafico.clasificarAmbito(fila["ip"], etiquetas)
    motivo = _motivoSinConexiones()
    return {"ok": True, "activo": motivo is None, "motivo": motivo,
            "intervalo_segundos": cfg_ini.registroIntervaloConexiones,
            "retencion_dias": cfg_ini.registroRetencionDias, "conexiones": filas}


@app.get("/api/auditoria")
def audit_list(ip: str | None = None, contenedor: str | None = None, limite: int = _LIMITE_POR_DEFECTO):
    """Peticiones al panel (agregadas) y acciones individuales, con su IP."""
    try:
        peticiones = _registro.consultarPeticiones(ip, contenedor, limite)
        acciones = _registro.consultarAcciones(ip, contenedor, limite)
    except sqlite3.Error as e:
        raise HTTPException(500, f"No se pudo leer el registro de actividad: {e}")
    return {"ok": True, "activo": cfg_ini.registroAuditoria,
            "retencion_dias": cfg_ini.registroRetencionDias, "peticiones": peticiones, "acciones": acciones}


@app.get("/api/eventos")
def events_list(contenedor: str | None = None, limite: int = _LIMITE_POR_DEFECTO) -> dict:
    """Historial de eventos de los contenedores, los más recientes primero (ver eventos.py)."""
    try:
        filas = _registro.consultarEventos(contenedor, limite)
    except sqlite3.Error as e:
        raise HTTPException(500, f"No se pudo leer el historial de eventos: {e}")
    return {"ok": True, "activo": cfg_ini.registroEventos,
            "retencion_dias": cfg_ini.registroRetencionDias, "eventos": filas}


@app.get("/api/avisos")
def alerts_list(limite: int = _LIMITE_POR_DEFECTO) -> dict:
    """Avisos enviados por Telegram, los más recientes primero, con su criticidad y cuántos destinatarios los recibieron."""
    try:
        filas = _registro.consultarAvisos(limite)
    except sqlite3.Error as e:
        raise HTTPException(500, f"No se pudo leer el historial de avisos: {e}")
    for fila in filas:
        fila["criticidad"] = fila["criticidad"] or avisos.criticidad(fila["texto"])
    return {"ok": True, "activo": _telegram is not None,
            "retencion_dias": cfg_ini.registroRetencionDias, "avisos": filas}


# ── Actividad ─────────────────────────────────────────────────────────────────
# Instancias compartidas: guardan la lectura anterior, de la que salen el uso de
# CPU y la velocidad de red.
_lectorProcesos = procesos.LectorProcesos(_lectorProc, _nombresContenedores.resolver,
                                          cfg_ini.actividadMostrarArgumentos)
_lectorTrafico = trafico.LectorTrafico(_lectorProc, lambda: dockerProveedor.obtener(),
                                       cfg_ini.actividadMaxConexiones)


def _leerActividad(leer: Callable[[], dict]) -> dict:
    """Respuesta de una lectura de ``/proc``, o el motivo por el que no se puede hacer."""
    try:
        return {"ok": True, "activo": True, "motivo": None, **leer()}
    except conexiones.ProcNoDisponible as e:
        return {"ok": True, "activo": False, "motivo": str(e)}
    except OSError as e:
        raise HTTPException(500, f"No se pudo leer la actividad del servidor: {e}")


@app.get("/api/actividad/procesos")
def activity_processes():
    """Procesos del host con su CPU, memoria y contenedor (ver procesos.py)."""
    return _leerActividad(_lectorProcesos.leer)


@app.get("/api/actividad/red")
def activity_network():
    """Conexiones abiertas, IPs más activas y velocidad de red (ver trafico.py)."""
    return _leerActividad(_lectorTrafico.leer)


@app.get("/api/containers/{container_id}/actividad")
def container_activity(container_id: str) -> dict:
    """Procesos, conexiones abiertas y velocidad de red de un solo contenedor."""
    c = get_container(get_docker(), container_id)

    def leer() -> dict:
        propios = _lectorProcesos.leerContenedor(c.name, c.id)
        return {**propios, "estado": c.status,
                "red": _lectorTrafico.leerContenedor(c.name, enMarcha=bool(propios["procesos"]))}

    return _leerActividad(leer)


# ── WebSockets ────────────────────────────────────────────────────────────────
@app.websocket("/ws/containers/{container_id}/logs")
async def container_logs_ws(websocket: WebSocket, container_id: str):
    await websocket.accept()
    if not _ws_auth(websocket):
        await websocket.close(code=4001)
        return
    loop = asyncio.get_event_loop()
    queue: asyncio.Queue = asyncio.Queue()
    stop_event = threading.Event()

    def produce():
        client = None
        try:
            # Cliente propio: el seguimiento retiene la conexión mientras dure.
            client = docker.from_env()
            container = client.containers.get(container_id)
            # Logs históricos primero (timestamps, sin follow)
            hist = container.logs(stream=False, timestamps=True, tail=500)
            if hist:
                asyncio.run_coroutine_threadsafe(
                    queue.put(hist.decode("utf-8", errors="replace")), loop
                )
            # Luego seguimiento en vivo si el contenedor corre
            container.reload()
            if container.status == "running":
                for chunk in container.logs(stream=True, follow=True, tail=0, timestamps=True):
                    if stop_event.is_set():
                        break
                    asyncio.run_coroutine_threadsafe(
                        queue.put(chunk.decode("utf-8", errors="replace")), loop
                    )
        except Exception as e:
            asyncio.run_coroutine_threadsafe(queue.put(f"\n[Error: {e}]\n"), loop)
        finally:
            if client is not None:
                client.close()
            asyncio.run_coroutine_threadsafe(queue.put(None), loop)

    threading.Thread(target=produce, daemon=True).start()
    try:
        while True:
            try:
                msg = await asyncio.wait_for(queue.get(), timeout=30.0)
            except asyncio.TimeoutError:
                # Contenedor en silencio: mantener la conexión viva
                try:
                    await websocket.send_text("")
                except Exception:
                    break
                continue
            if msg is None:
                break
            await websocket.send_text(msg)
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        stop_event.set()


intervaloEnvioLogsSegundos = 0.25


@app.websocket("/ws/registros")
async def logs_feed_ws(websocket: WebSocket, contenedores: str = "") -> None:
    """Logs en vivo de varios contenedores, en lotes JSON (ver seguidorLogs.py)."""
    await websocket.accept()
    if not _ws_auth(websocket):
        await websocket.close(code=4001)
        return
    try:
        seguidor = seguidorLogs.SeguidorLogs(docker.from_env, seguidorLogs.parsearContenedores(contenedores))
    except seguidorLogs.SeleccionInvalida as e:
        await websocket.close(code=4400, reason=str(e))
        return
    seguidor.iniciar()
    # El navegador no envía nada: esta lectura solo termina cuando se va. Sin
    # ella, con los contenedores en silencio, no se sabría y quedarían los hilos.
    desconexion = asyncio.create_task(websocket.receive())
    try:
        while not desconexion.done():
            lote = seguidor.tomar()
            if lote:
                await websocket.send_json(lote)
            await asyncio.wait({desconexion}, timeout=intervaloEnvioLogsSegundos)
    except (WebSocketDisconnect, RuntimeError):
        pass  # se fue a mitad de un envío
    finally:
        desconexion.cancel()
        seguidor.detener()


@app.websocket("/ws/containers/{container_id}/stats")
async def container_stats_ws(websocket: WebSocket, container_id: str):
    await websocket.accept()
    if not _ws_auth(websocket):
        await websocket.close(code=4001)
        return
    loop = asyncio.get_event_loop()
    queue: asyncio.Queue = asyncio.Queue()
    stop_event = threading.Event()

    def produce():
        client = None
        try:
            client = docker.from_env()
            for s in client.containers.get(container_id).stats(stream=True, decode=True):
                if stop_event.is_set():
                    break
                try:
                    asyncio.run_coroutine_threadsafe(queue.put(json.dumps(_parse_stats(s))), loop)
                except Exception:
                    pass
        except Exception as e:
            asyncio.run_coroutine_threadsafe(queue.put(json.dumps({"error": str(e)})), loop)
        finally:
            if client is not None:
                client.close()
            asyncio.run_coroutine_threadsafe(queue.put(None), loop)

    threading.Thread(target=produce, daemon=True).start()
    try:
        while True:
            msg = await asyncio.wait_for(queue.get(), timeout=10.0)
            if msg is None:
                break
            await websocket.send_text(msg)
    except (WebSocketDisconnect, asyncio.TimeoutError, Exception):
        pass
    finally:
        stop_event.set()


@app.websocket("/ws/containers/{container_id}/exec")
async def container_exec_ws(websocket: WebSocket, container_id: str):
    await websocket.accept()
    if not _ws_auth(websocket):
        await websocket.close(code=4001)
        return

    loop = asyncio.get_event_loop()
    out_queue: asyncio.Queue = asyncio.Queue()
    in_queue: thread_queue.Queue = thread_queue.Queue()
    stop_event = threading.Event()
    exec_info: dict = {}

    def exec_thread():
        client = None
        try:
            client = docker.from_env()
            container = client.containers.get(container_id)
            eid = client.api.exec_create(
                container.id,
                cmd=["/bin/sh", "-c", "command -v bash > /dev/null 2>&1 && exec bash || exec sh"],
                stdin=True, stdout=True, stderr=True, tty=True,
                environment={"TERM": "xterm-256color"},
            )
            exec_info["id"] = eid["Id"]
            exec_info["client"] = client
            sock = client.api.exec_start(eid["Id"], socket=True, tty=True)
            raw = getattr(sock, "_sock", None)
            if raw is None and hasattr(sock, "raw"):
                raw = getattr(sock.raw, "_sock", None)
            if raw is None:
                raise Exception("No se pudo obtener el socket del exec")
            raw.setblocking(False)
            while not stop_event.is_set():
                r, _, _ = sel.select([raw], [], [], 0.05)
                if r:
                    try:
                        data = raw.recv(4096)
                        if not data:
                            break
                        asyncio.run_coroutine_threadsafe(out_queue.put(data), loop)
                    except Exception:
                        break
                try:
                    inp = in_queue.get_nowait()
                    raw.sendall(inp)
                except thread_queue.Empty:
                    pass
        except Exception as e:
            asyncio.run_coroutine_threadsafe(
                out_queue.put(f"\r\n\x1b[31m[Error: {e}]\x1b[0m\r\n".encode()), loop
            )
        finally:
            if client is not None:
                client.close()
            asyncio.run_coroutine_threadsafe(out_queue.put(None), loop)

    threading.Thread(target=exec_thread, daemon=True).start()

    async def send_loop():
        while True:
            data = await out_queue.get()
            if data is None:
                break
            if isinstance(data, bytes):
                await websocket.send_bytes(data)
            else:
                await websocket.send_text(data)

    async def recv_loop():
        while True:
            try:
                msg = await asyncio.wait_for(websocket.receive(), timeout=60.0)
                if msg.get("type") == "websocket.disconnect":
                    break
                if msg.get("bytes"):
                    in_queue.put(msg["bytes"])
                elif msg.get("text"):
                    try:
                        data = json.loads(msg["text"])
                        if data.get("type") == "resize" and "id" in exec_info:
                            exec_info["client"].api.exec_resize(
                                exec_info["id"], height=data.get("rows", 24), width=data.get("cols", 80),
                            )
                        elif data.get("type") == "input":
                            in_queue.put(data["data"].encode())
                    except (json.JSONDecodeError, Exception):
                        in_queue.put(msg["text"].encode())
            except asyncio.TimeoutError:
                pass
            except Exception:
                break
        stop_event.set()

    try:
        await asyncio.gather(send_loop(), recv_loop())
    except Exception:
        pass
    finally:
        stop_event.set()


app.mount("/", StaticFiles(directory="static", html=True), name="static")


if __name__ == "__main__":
    import uvicorn
    # proxy_headers=False: uvicorn reescribiría la IP del cliente con
    # X-Forwarded-For en conexiones desde 127.0.0.1; de eso se encarga
    # [security] trusted_proxies (ver seguridad.ipCliente) y solo ahí.
    uvicorn.run(app, host=cfg_ini.BIND_HOST, port=cfg_ini.PORT, proxy_headers=False)
