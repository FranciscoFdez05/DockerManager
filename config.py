import configparser
import logging
import os

_INI_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.ini")

_parser = configparser.ConfigParser()
_parser.read(_INI_PATH)


def _get(section: str, key: str, default: str, env: str | None = None) -> str:
    if env and os.getenv(env) is not None:
        return os.getenv(env)
    return _parser.get(section, key, fallback=default)


def _get_int(section: str, key: str, default: int, env: str | None = None) -> int:
    return int(_get(section, key, str(default), env))


_VERDADEROS = ("1", "true", "yes", "si", "on")
_FALSOS = ("0", "false", "no", "off")


def _getBool(section: str, key: str, default: bool) -> bool:
    # Una errata no debe apagar en silencio algo como la auditoría: se avisa
    # y se usa el valor por defecto.
    valor = _get(section, key, str(default)).strip().lower()
    if valor in _VERDADEROS:
        return True
    if valor in _FALSOS:
        return False
    logging.getLogger(__name__).warning("[%s] %s = %r no es un booleano válido; se usa %s",
                                        section, key, valor, default)
    return default


def _getIntMinimo(section: str, key: str, default: int, minimo: int) -> int:
    # Un intervalo de 0 haría girar el hilo sin pausa contra Docker.
    valor = _get_int(section, key, default)
    if valor < minimo:
        logging.getLogger(__name__).warning("[%s] %s = %d es menor que %d; se usa %d",
                                            section, key, valor, minimo, minimo)
        return minimo
    return valor


PORT = _get_int("server", "port", 3080, env="PORT")
BIND_HOST = _get("server", "bind_host", "0.0.0.0", env="HOST")
# Puerto HTTPS del Caddy propio (tls.py). En Docker lo resuelve
# docker-puertos.sh (Ajustes > HTTPS, si no config.ini) y llega por el entorno.
httpsPort = _get_int("server", "https_port", 3443, env="HTTPS_PORT")

DATA_DIR = _get("docker", "data_dir", "./data", env="DATA_DIR")
DOCKER_SOCKET = _get("docker", "docker_socket", "/var/run/docker.sock")
# Contenedores que la web no deja detener, pausar, eliminar ni desconectar
# (main.py, _exigir_no_protegido): el Caddy propio es la entrada a la web.
contenedoresProtegidos = frozenset(
    nombre.strip() for nombre in _get("docker", "contenedores_protegidos", "dockermanager-caddy").split(",")
    if nombre.strip()
)

SESSION_COOKIE_NAME = _get("security", "session_cookie_name", "dm_session")
SESSION_MAX_AGE_DAYS = _get_int("security", "session_max_age_days", 30)
SESSION_MAX_AGE_SECONDS = SESSION_MAX_AGE_DAYS * 86400
BCRYPT_COST = _get_int("security", "bcrypt_cost", 12)
MAX_LOGIN_ATTEMPTS = _get_int("security", "max_login_attempts", 5)
LOCKOUT_MINUTES = _get_int("security", "lockout_minutes", 15)
# IPs o redes CIDR de proxies inversos de confianza. Solo de ellas se acepta
# X-Forwarded-For; vacío = se usa siempre la IP de la conexión.
# En Docker, TRUSTED_PROXIES=caddy (docker-compose.yml): el nombre del proxy,
# que seguridad.ProxiesConfiables resuelve porque su IP cambia.
proxiesConfiables = _get("security", "trusted_proxies", "", env="TRUSTED_PROXIES")

# HTTPS con el Caddy propio (tls.py). Todo lo fija docker-compose.yml; sin
# CADDY_ADMIN_URL (ejecución sin Docker) Ajustes > HTTPS queda informativo.
caddyAdminUrl = os.getenv("CADDY_ADMIN_URL", "").strip().rstrip("/")
caddyUpstreamHost = os.getenv("CADDY_UPSTREAM_HOST", "").strip() or "dockermanager"
# IPs del servidor en la LAN, calculadas en el host por docker-up.sh: desde
# dentro del contenedor solo se ve la del puente de Docker.
hostLanIps = tuple(os.getenv("HOST_LAN_IPS", "").replace(",", " ").split())
# HTTPS_ENABLED=false en .env: salida de emergencia, fuerza el proxy a HTTP.
httpsBloqueado = os.getenv("HTTPS_ENABLED", "").strip().lower() == "false"

CDN_JSDELIVR = _get("cdn", "jsdelivr", "https://cdn.jsdelivr.net")

UPDATE_CHECK = _get("actualizacion", "comprobar", "true").strip().lower() in ("1", "true", "yes", "si", "on")
UPDATE_REPO = _get("actualizacion", "repositorio", "FranciscoFdez05/DockerManager")
UPDATE_BRANCH = _get("actualizacion", "rama", "main")
UPDATE_TIMEOUT_SECONDS = _get_int("actualizacion", "timeout_segundos", 5)
UPDATE_CACHE_HOURS = _get_int("actualizacion", "cache_horas", 6)
UPDATE_DIR = _get("actualizacion", "directorio", "./data/actualizacion", env="ACTUALIZACION_DIR")

# Panel «Servidor» (servidor.py). Umbrales de color de la temperatura cuando el
# sensor no publica los suyos, y ruta cuyo sistema de ficheros se mide como disco.
servidorTempAviso = _get_int("servidor", "temperatura_aviso", 70)
servidorTempCritica = _get_int("servidor", "temperatura_critica", 85)
servidorRutaDisco = _get("servidor", "ruta_disco", "/")

# Registro de actividad (registro.py, conexiones.py, auditoria.py): quién se
# conecta a cada contenedor y quién usa el panel, en DATA_DIR/registro.db.
registroAuditoria = _getBool("registro", "auditoria", True)
registroConexiones = _getBool("registro", "conexiones", True)
registroEventos = _getBool("registro", "eventos", True)
registroIntervaloConexiones = _getIntMinimo("registro", "intervalo_conexiones_segundos", 15, 1)
registroRetencionDias = _get_int("registro", "retencion_dias", 30)
registroVolcadoSegundos = _getIntMinimo("registro", "volcado_segundos", 10, 1)
registroMaxFilas = _get_int("registro", "max_filas", 200_000)

# Ventana «Actividad» (procesos.py, trafico.py). Los argumentos de los procesos
# suelen llevar contraseñas o tokens: solo se envían al navegador si se pide.
actividadMostrarArgumentos = _getBool("actividad", "mostrar_argumentos", False)
actividadMaxConexiones = _getIntMinimo("actividad", "max_conexiones", 1000, 1)

CLEANUP_DEFAULT_DAYS = _get_int("limpieza", "dias_por_defecto", 30)
CLEANUP_MAX_DAYS = _get_int("limpieza", "dias_maximos", 3650)

# Vista «Copias» (copias.py): lo que se conserva una copia lista para descargar
# y el espacio que nunca se toca, para que una copia no llene el disco.
copiasCaducidadMinutos = _getIntMinimo("copias", "caducidad_minutos", 60, 1)
copiasEspacioLibreMinimoMb = _getIntMinimo("copias", "espacio_libre_minimo_mb", 1024, 0)

# Copias programadas (copiasProgramadas.py). En Docker, COPIAS_DIR del .env se
# monta en /copias; sin ella se guardan en el volumen de datos de la app.
copiasCarpeta = _get("copias", "carpeta", "", env="COPIAS_MONTADAS").strip()
# Cómo se llama esa carpeta en el servidor, para enseñarla en la web.
copiasCarpetaServidor = os.getenv("COPIAS_DIR", "").strip() or copiasCarpeta

# Versiones nuevas de las imágenes en uso (imagenesNuevas.py).
imagenesComprobar = _getBool("imagenes", "comprobar", True)
imagenesHoras = _getIntMinimo("imagenes", "horas", 12, 1)

# Histórico de CPU y memoria por contenedor (consumo.py), en DATA_DIR/consumo.db.
consumoActivo = _getBool("consumo", "historico", True)
consumoIntervalo = _getIntMinimo("consumo", "intervalo_segundos", 60, 10)
consumoRetencionDias = _get_int("consumo", "retencion_dias", 30)

# Vista «Proyectos» (proyectosCompose.py). La ruta tiene que ser la misma dentro
# y fuera del contenedor.
proyectosDir = _get("proyectos", "directorio", "", env="PROYECTOS_DIR").strip()

# Telegram (telegrama.py / avisos.py). El token y los IDs autorizados se leen
# solo del entorno (.env), nunca de config.ini: ese archivo se publica en el repo.
telegramToken = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
telegramIdsPermitidos = os.getenv("TELEGRAM_IDS_PERMITIDOS", "").strip()
telegramCategorias = _get("telegram", "notificar", "sistema, contenedores, seguridad, actualizaciones, recursos, logs, copias")
telegramTimeout = _get_int("telegram", "timeout_segundos", 10)
telegramIntervalo = _get_int("telegram", "intervalo_segundos", 60)
telegramDiscoAviso = _get_int("telegram", "disco_aviso_pct", 90)
telegramReiniciosBucle = _get_int("telegram", "reinicios_bucle", 3)
telegramConsumoMemoria = _get_int("telegram", "consumo_memoria_pct", 90)
telegramConsumoCpu = _get_int("telegram", "consumo_cpu_pct", 0)
telegramConsumoMinutos = _get_int("telegram", "consumo_minutos", 5)
telegramVentanaBucleMinutos = _get_int("telegram", "ventana_bucle_minutos", 10)

# Si DOCKER_HOST no esta ya definido, usar el socket configurado en el .ini
if "DOCKER_HOST" not in os.environ and DOCKER_SOCKET:
    os.environ["DOCKER_HOST"] = f"unix://{DOCKER_SOCKET}"
