#!/usr/bin/env sh
# Actualiza la instalación en marcha y la deja comprobada.
#
# La actualización a mano era `git pull && ./docker-up.sh`, con cosas que solo
# se descubrían tarde:
#
#   1. Si hay cambios locales en ficheros versionados (típicamente `config.ini`,
#      que se edita en el servidor para cambiar el puerto), el pull da un
#      conflicto en mitad de la actualización. Aquí se comprueba ANTES de tocar
#      nada y se explica cómo salir.
#   2. Nada verificaba que la versión nueva arrancase. El contenedor se quedaba
#      arriba con `restart: unless-stopped` reiniciándose en bucle, y te
#      enterabas al abrir la web. Aquí se espera a que `/api/health` responda,
#      que es una comprobación de verdad: consulta el daemon de Docker.
#   3. `docker compose build` sin etiqueta deja solo la imagen nueva, así que
#      volver atrás era reconstruir desde el código anterior. Ahora cada versión
#      queda etiquetada (dockermanager:X.Y.Z) y la vuelta atrás es inmediata.
#   4. Este script se actualiza a sí mismo. El `git pull` reemplaza el fichero
#      que el intérprete está leyendo, y `sh` guarda un desplazamiento dentro de
#      él: si el fichero nuevo tiene otro tamaño, las órdenes que quedan por leer
#      se descolocan y la actualización se queda a medias por un error de
#      sintaxis absurdo. Por eso lo primero que hace es ejecutarse desde una
#      copia (ver abajo).
#
# Si el arranque no responde, se vuelve solo a la imagen anterior. Los datos
# (usuario y contraseña) viven en el volumen dockermanager-data y esta
# actualización no los toca.
#
# Se pasa a la última release publicada (etiqueta vX.Y.Z) y se descarga su
# imagen ya construida; si no se puede, se construye aquí (docker-imagen.sh). Un
# repositorio sin releases sigue la rama con git pull. Sin clon (instalado desde
# el .tar.gz) se descarga el .tar.gz nuevo, conservando config.ini.
#
# No necesita python en el host: solo sh, sed, awk, git y docker.
#
# Uso: ./docker-update.sh [--sin-pull]
set -e

# El directorio del proyecto se fija antes que nada: la copia de la que se
# reejecuta vive en /tmp, así que allí `dirname "$0"` ya no sirve.
DM_PROYECTO="${DM_PROYECTO:-$(cd "$(dirname "$0")" && pwd)}"
export DM_PROYECTO
cd "$DM_PROYECTO"

# Reejecutarse desde una copia: lo que corre es una foto del script, y el pull
# de más abajo puede reemplazar el original sin descolocar esta ejecución. Si no
# se pudiera crear la copia se sigue igualmente: es una protección, no un
# requisito.
if [ -z "$DM_UPDATE_COPIA" ]; then
    copia=$(mktemp "${TMPDIR:-/tmp}/docker-update.XXXXXX" 2>/dev/null) || copia=""
    if [ -n "$copia" ] && cp "$0" "$copia" 2>/dev/null; then
        DM_UPDATE_COPIA="$copia"
        export DM_UPDATE_COPIA
        codigo=0
        sh "$copia" "$@" || codigo=$?
        rm -f "$copia"
        exit "$codigo"
    fi
fi

SIN_PULL=0
[ "$1" = "--sin-pull" ] && SIN_PULL=1

# Con sudo, el git pull deja los ficheros como root. Docker no necesita sudo
# cuando el usuario pertenece al grupo docker.
if [ "$(id -u)" -eq 0 ]; then
    echo "ERROR: no ejecutes docker-update.sh con sudo." >&2
    echo "       Ejecútalo como tu usuario normal: ./docker-update.sh" >&2
    exit 1
fi

SERVICIO="dockermanager"
. ./docker-puertos.sh
# Un clon anterior a la 1.9.0 no lo tiene hasta que se descarga.
IMAGEN="dockermanager"
if [ -f docker-imagen.sh ]; then
    . ./docker-imagen.sh
    IMAGEN=$(imagen_del_compose)
fi
ESPERA_SALUD=60   # segundos que se le dan a la versión nueva para responder
ESPERA_DESCARGA=180   # segundos que se le dan a la descarga de git lanzada desde la web

version_del_codigo() {
    sed -n 's/^__version__ = "\(.*\)"/\1/p' version.py 2>/dev/null | head -n 1
}

# Versión de la imagen del contenedor en marcha. Tras una actualización fallida
# con vuelta atrás, version.py ya es la nueva: fiarse de él al reintentar daría
# por «anterior» la que no arrancó y no habría a dónde volver.
version_en_marcha() {
    docker inspect -f '{{.Config.Image}}' "$SERVICIO" 2>/dev/null \
        | sed -n "s|^${IMAGEN}:\([0-9][0-9.]*\)\$|\1|p"
}

aviso()  { printf '\n\033[33m%s\033[0m\n' "$*"; }
error()  { printf '\n\033[31m%s\033[0m\n' "$*" >&2; }
paso()   { printf '\n\033[36m── %s\033[0m\n' "$*"; }

# Progreso para la ventana de actualización de la web. El vigilante pasa en
# DM_PROGRESO la ruta del JSON; ejecutado a mano no está definida y no se
# escribe nada. Temporal + rename para que la app no lea un JSON a medias, y
# nunca hace fallar la actualización: es informativo.
PASOS_TOTAL=5
# $1 paso, $2 título, $3 «true» si se está volviendo a la versión anterior.
progreso() {
    [ -n "$DM_PROGRESO" ] || return 0
    titulo=$(printf '%s' "$2" | tr -d '"\\\000-\037')
    # mktemp y no un nombre fijo: el contenedor también escribe en el buzón y
    # podría dejar ahí un enlace simbólico que este «>» seguiría en el host.
    temporal=$(mktemp "$DM_PROGRESO.tmp.XXXXXX" 2>/dev/null) || return 0
    # mktemp crea en 0600 y mv lo conserva: la app tiene que poder leerlo.
    { chmod 644 "$temporal" \
        && printf '{"paso":%s,"total":%s,"titulo":"%s","volviendo":%s,"actualizadoEn":"%s"}\n' \
            "$1" "$PASOS_TOTAL" "$titulo" "${3:-false}" "$(date +%Y-%m-%dT%H:%M:%S)" > "$temporal" \
        && mv -f "$temporal" "$DM_PROGRESO"; } 2>/dev/null || rm -f "$temporal" 2>/dev/null || true
}

# ── 1. Comprobaciones previas ─────────────────────────────────────────────────
paso "Comprobando el estado local"
progreso 1 "Comprobando el estado local"

if [ ! -f .env ]; then
    error "No hay .env. Esto es una instalación nueva: usa ./docker-up.sh."
    exit 1
fi

# El chmod +x que se hace en el servidor cambia el modo del fichero (100644 →
# 100755) y git lo cuenta como modificación: aparecía como «cambio local» y
# bloqueaba cada actualización. Se le dice a git que en este clon ignore los
# permisos; solo afecta a esta copia del repositorio.
git config core.fileMode false 2>/dev/null || true

# Solo importan los ficheros versionados modificados: son los que chocarían con
# el pull. Los no versionados (.env, __pycache__...) no molestan.
if [ "$SIN_PULL" -eq 0 ]; then
    cambios=$(git status --porcelain --untracked-files=no 2>/dev/null || true)
    if [ -n "$cambios" ]; then
        error "Hay cambios locales en ficheros versionados; el pull podría chocar con ellos:"
        printf '%s\n' "$cambios" >&2
        cat <<'FIN'

  Lo habitual es haber editado config.ini (por ejemplo, el puerto). Para
  conservar esos cambios durante la actualización:

      git stash && ./docker-update.sh && git stash pop

  Para descartarlos:  git checkout -- <fichero> && ./docker-update.sh
  Para ver qué cambió: git diff

FIN
        exit 1
    fi
fi

VERSION_ANTERIOR=$(version_en_marcha)
[ -n "$VERSION_ANTERIOR" ] || VERSION_ANTERIOR=$(version_del_codigo)
[ -n "$VERSION_ANTERIOR" ] || VERSION_ANTERIOR="desconocida"
echo "Versión instalada: $VERSION_ANTERIOR"

# ── 2. Traer los cambios ──────────────────────────────────────────────────────
# git no tiene tiempo límite: si la red se corta a mitad, espera sin fin y la web
# se queda en este paso. Solo se limita lo que lanza el vigilante; a mano se ve y
# se corta con Ctrl+C, que bajo timeout no llegaría a git.
con_limite() {
    if [ -n "$DM_PROGRESO" ] && command -v timeout >/dev/null 2>&1; then
        timeout -k 10 "$ESPERA_DESCARGA" "$@"
    else
        "$@"
    fi
}

# Deja en ETIQUETA la última release (vX.Y.Z), o vacía si no hay ninguna. La
# release y no la etiqueta más alta de git: la etiqueta existe desde antes de
# pasar los tests. releases/latest redirige a la página de la última estable. Sin
# curl en el host se pregunta con el python del contenedor en marcha.
buscar_release() {
    ETIQUETA=""
    final=$(bajar "$URL_REPO/releases/latest") || return $?
    case "$final" in
        */releases/tag/*)
            ETIQUETA=$(printf '%s\n' "$final" | sed -n 's#.*/releases/tag/\(v[0-9][0-9.]*\)$#\1#p')
            [ -n "$ETIQUETA" ] || { echo "La última release no tiene una etiqueta vX.Y.Z: $final" >&2; return 1; } ;;
    esac
}

# Descarga $1 en el fichero $2 (o en ninguno) y escribe la URL final.
bajar() {
    if command -v curl >/dev/null 2>&1; then
        con_limite curl -fsSL --connect-timeout 20 -o "${2:-/dev/null}" -w '%{url_effective}' "$1"
    else
        # La URL final sale por stderr: stdout es el contenido.
        url_final=$(mktemp "${TMPDIR:-/tmp}/dm-url.XXXXXX") || return 1
        codigo_bajar=0
        con_limite docker exec "$SERVICIO" python -c "import sys, urllib.request
r = urllib.request.urlopen(sys.argv[1], timeout=20)
sys.stdout.buffer.write(r.read())
sys.stderr.write(r.geturl())" "$1" >"${2:-/dev/null}" 2>"$url_final" || codigo_bajar=$?
        if [ "$codigo_bajar" -eq 0 ]; then cat "$url_final"; else tail -n 1 "$url_final" >&2; fi
        rm -f "$url_final"
        return "$codigo_bajar"
    fi
}

# Sin clon: el .tar.gz de la release. Se comprueba antes de copiar nada encima.
descargar_paquete() {
    [ -n "$ETIQUETA" ] || { echo "El repositorio no tiene ninguna release." >&2; return 1; }
    nuevo=$(mktemp -d "$DM_PROYECTO/.paquete.XXXXXX") || return 1
    codigo_paquete=0
    bajar "$URL_REPO/releases/download/$ETIQUETA/dockermanager-docker-${ETIQUETA#v}.tar.gz" "$nuevo/p.tar.gz" >/dev/null \
        || codigo_paquete=$?
    if [ "$codigo_paquete" -eq 0 ]; then
        { tar -xzf "$nuevo/p.tar.gz" -C "$nuevo" \
            && grep -qxF "__version__ = \"${ETIQUETA#v}\"" "$nuevo/dockermanager/version.py" \
            && [ -f "$nuevo/dockermanager/docker-compose.yml" ] \
            && { [ ! -f config.ini ] || rm -f "$nuevo/dockermanager/config.ini"; } \
            && cp docker-compose.yml docker-compose.yml.anterior \
            && cp -R "$nuevo/dockermanager/." .; } || codigo_paquete=1
    fi
    rm -rf "$nuevo"
    return "$codigo_paquete"
}

descargar() {
    repo=$(valor_ini actualizacion repositorio)
    URL_REPO="https://github.com/${repo:-FranciscoFdez05/DockerManager}"
    buscar_release || return $?
    if [ ! -e .git ]; then
        descargar_paquete
        return
    fi
    con_limite git fetch --tags origin || return $?
    if [ -n "$ETIQUETA" ]; then
        git merge --ff-only "refs/tags/$ETIQUETA"
    else
        con_limite git pull --ff-only
    fi
}

if [ "$SIN_PULL" -eq 0 ]; then
    paso "Descargando la versión nueva"
    progreso 2 "Descargando la versión nueva"
    codigo_descarga=0
    descargar || codigo_descarga=$?
    if [ "$codigo_descarga" -ne 0 ]; then
        # 124: timeout lo cortó; 137: además hubo que matarlo.
        case "$codigo_descarga" in
            124|137) error "La descarga no ha terminado en ${ESPERA_DESCARGA}s. Comprueba la conexión del servidor con GitHub." ;;
            *) error "No se pudo descargar la versión nueva (código $codigo_descarga)." ;;
        esac
        echo "No se ha tocado el contenedor: sigue en marcha la $VERSION_ANTERIOR." >&2
        exit "$codigo_descarga"
    fi
fi

VERSION_NUEVA=$(version_del_codigo)
[ -n "$VERSION_NUEVA" ] || VERSION_NUEVA="desconocida"

if [ "$VERSION_NUEVA" = "$VERSION_ANTERIOR" ]; then
    aviso "Ya estabas en la $VERSION_NUEVA. Se vuelve a instalar igualmente."
else
    echo "Actualizando: $VERSION_ANTERIOR → $VERSION_NUEVA"
    if [ -f CHANGELOG.md ]; then
        paso "Novedades de la $VERSION_NUEVA"
        awk '/^## \[/{n++} n==1{print} n==2{exit}' CHANGELOG.md
    fi
fi

# ── 3. Puertos ────────────────────────────────────────────────────────────────
# Misma regla que docker-up.sh (Ajustes > HTTPS, luego config.ini), cargada del
# fichero ya actualizado por el pull. Se resuelve con la imagen ya lista: lo
# elegido en la web se lee del volumen con ella.
. ./docker-puertos.sh
. ./docker-imagen.sh
HOST_LAN_IPS=$(ips_de_la_lan)
export HOST_LAN_IPS

# Si falta la SECRET_KEY (un .env antiguo), se avisa: sin ella, cada reinicio
# cierra las sesiones abiertas. docker-up.sh sabe generarla.
if [ -z "$(awk -F= '/^SECRET_KEY=/{print $2; exit}' .env)" ]; then
    aviso "El .env no tiene SECRET_KEY. Ejecuta ./docker-up.sh una vez para generarla."
fi

# Usuario del contenedor (sin root): mismo criterio que docker-up.sh. Se
# reescribe en cada actualización por si cambió el grupo del socket de Docker
# o el .env es de una versión anterior que no los tenía.
DOCKER_SOCK=/var/run/docker.sock
fijar_env() {
    if grep -q "^$1=" .env; then
        sed "s|^$1=.*|$1=$2|" .env > .env.tmp && mv .env.tmp .env
    else
        printf '%s=%s\n' "$1" "$2" >> .env
    fi
}
if [ ! -S "$DOCKER_SOCK" ]; then
    error "No encuentro el socket de Docker en $DOCKER_SOCK."
    exit 1
fi
fijar_env DM_UID "$(id -u)"
fijar_env DM_GID "$(id -g)"
fijar_env DOCKER_GID "$(stat -c %g "$DOCKER_SOCK")"

# La etiqueta de la imagen sale de la versión: dockermanager:1.0.0
if [ "$VERSION_NUEVA" != "desconocida" ]; then
    DOCKERMANAGER_VERSION="$VERSION_NUEVA"
else
    DOCKERMANAGER_VERSION="latest"
fi
export DOCKERMANAGER_VERSION

# Buzón del vigilante de actualizaciones. Se crea aquí, como tu usuario: si no
# existe, Docker lo crea como root al montarlo y el vigilante no podría escribir.
mkdir -p data/actualizacion
preparar_carpetas

# ── 4. Imagen y arranque ─────────────────────────────────────────────────────
paso "Preparando la imagen $DOCKERMANAGER_VERSION"
progreso 3 "Preparando la imagen $DOCKERMANAGER_VERSION"
preparar_imagen "$DOCKERMANAGER_VERSION"
resolver_puertos
echo "Puertos: HTTP ${PORT}, HTTPS ${HTTPS_PORT}."

# La CA de Caddy (raíz e intermedia, con sus claves). Perderla obliga a
# instalar una CA nueva en todos los aparatos: esta copia es la red de
# seguridad. Si el proxy aún no existe (actualización desde una versión sin
# él) no hay nada que copiar.
if docker compose exec -T caddy test -d /data/caddy/pki/authorities/local 2>/dev/null; then
    mkdir -p backups
    # A un temporal primero: si la copia falla, la anterior sigue intacta.
    rm -rf backups/caddy-pki.nueva
    if docker compose cp "caddy:/data/caddy/pki/authorities/local" backups/caddy-pki.nueva >/dev/null 2>&1; then
        rm -rf backups/caddy-pki
        mv backups/caddy-pki.nueva backups/caddy-pki
        chmod -R go-rwx backups/caddy-pki 2>/dev/null || true
        echo "CA de Caddy copiada a backups/caddy-pki (incluye su clave privada:"
        echo "  guárdala como guardarías una contraseña)."
    else
        aviso "No se pudo copiar la CA de Caddy a backups/caddy-pki; se sigue igualmente."
    fi
fi

paso "Levantando"
progreso 4 "Reiniciando con la versión nueva"
# Un fallo aquí no puede cortar el script (set -e): quien decide es la
# comprobación de abajo, y si la versión no responde hay que llegar a la vuelta
# atrás.
up_fallido=0
docker compose up -d || up_fallido=1

# ── 5. Comprobar que arranca de verdad ────────────────────────────────────────
# /api/health devuelve 503 si la app no consigue hablar con Docker, así que
# esperar aquí distingue «el contenedor está arriba» de «la aplicación funciona».
# Se consulta desde dentro del contenedor: no hace falta curl en el host ni
# depende del puerto publicado ni del firewall.
paso "Esperando a que responda (hasta ${ESPERA_SALUD}s)"
progreso 5 "Comprobando que la versión nueva responde"

salud() {
    docker compose exec -T "$SERVICIO" python -c \
"import os,sys,urllib.request
r = urllib.request.urlopen('http://localhost:%s/api/health' % os.environ.get('PORT', '3080'), timeout=3)
sys.stdout.write(r.read().decode())" 2>/dev/null
}

# Tiene que responder la versión nueva: si «up» falló antes de recrear el
# contenedor, quien contesta es la anterior y no hay nada actualizado.
salud_nueva() {
    respuesta=$(salud) || return 1
    [ "$VERSION_NUEVA" != "desconocida" ] || return 0
    case "$respuesta" in
        *"\"version\":\"$VERSION_NUEVA\""*) return 0 ;;
    esac
    return 1
}

sano=0
i=0
while [ "$i" -lt "$ESPERA_SALUD" ]; do
    if salud_nueva; then
        sano=1
        break
    fi
    i=$((i + 1))
    printf '.'
    sleep 1
done
printf '\n'

if [ "$sano" -eq 1 ]; then
    # La app responde, pero «up» falló en otro servicio (Caddy): otro intento.
    if [ "$up_fallido" -eq 1 ]; then
        docker compose up -d || aviso "La app responde, pero algún servicio no ha arrancado. Mira: docker compose ps"
    fi
    LAN_IP=$(hostname -I 2>/dev/null | awk '{print $1}')
    [ -n "$LAN_IP" ] || LAN_IP=$(ip route get 1.1.1.1 2>/dev/null | awk '{print $7; exit}')
    [ -n "$LAN_IP" ] || LAN_IP="IP_DEL_SERVIDOR"
    paso "Actualización correcta"
    salud || true
    # La app responde; ahora el camino completo, por el puerto HTTP de Caddy
    # (siempre en claro). Si falla es el proxy, no la versión nueva: se avisa
    # sin volver atrás. Desde dentro de Caddy, que trae wget, para no depender
    # de curl en el host ni del firewall.
    proxy_ok=0
    i=0
    while [ "$i" -lt 15 ]; do
        if docker compose exec -T caddy wget -q -O /dev/null -T 3 \
            "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
            proxy_ok=1
            break
        fi
        i=$((i + 1))
        sleep 1
    done
    if [ "$proxy_ok" -eq 0 ]; then
        aviso "La app responde, pero no a través de Caddy. Mira: docker compose logs caddy"
    fi
    printf '\n\nDockerManager %s en marcha (HTTP %s, HTTPS %s).\n' "$VERSION_NUEVA" "$PORT" "$HTTPS_PORT"
    printf '  Local:        http://localhost:%s\n  Desde la LAN: http://%s:%s\n' "$PORT" "$LAN_IP" "$PORT"
    if json_https_activo "$ESTADO_TLS"; then
        printf '  Con HTTPS:    https://%s:%s\n' "$LAN_IP" "$HTTPS_PORT"
    fi
    exit 0
fi

# ── 6. Vuelta atrás ───────────────────────────────────────────────────────────
error "La versión $VERSION_NUEVA no responde tras ${ESPERA_SALUD}s. Volviendo atrás."

echo
echo "Últimas líneas del log:"
# También el servicio de permisos: si falla él, la app ni arranca y no deja log.
docker compose logs --tail 40 "$SERVICIO" dockermanager-permisos 2>&1 || true

if [ "$VERSION_ANTERIOR" != "desconocida" ] \
   && [ "$VERSION_ANTERIOR" != "$VERSION_NUEVA" ] \
   && docker image inspect "${IMAGEN}:${VERSION_ANTERIOR}" >/dev/null 2>&1; then
    paso "Levantando de nuevo la $VERSION_ANTERIOR"
    progreso 5 "Volviendo a la $VERSION_ANTERIOR" true
    if DOCKERMANAGER_VERSION="$VERSION_ANTERIOR" docker compose up -d --no-build; then
        aviso "Se ha vuelto a la $VERSION_ANTERIOR. Los ficheros de esta carpeta SÍ están actualizados."
    else
        error "La $VERSION_ANTERIOR tampoco ha arrancado del todo. Mira: docker compose ps"
    fi
else
    error "No hay una imagen anterior etiquetada distinta de la nueva; no se puede volver sola."
fi

cat <<'FIN'

  Los datos (usuario y contraseña) están en el volumen dockermanager-data y esta
  actualización no los modifica, así que volver a una imagen anterior es seguro.

FIN
exit 1
