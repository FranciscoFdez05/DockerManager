#!/usr/bin/env sh
# ============================================================================
# DockerManager - arranque en el servidor
#
#   ./docker-up.sh [args extra para docker compose up]
#
# Hace tres cosas:
#   1. Crea el .env si no existe y genera una SECRET_KEY aleatoria.
#   2. Resuelve los puertos HTTP y HTTPS (docker-puertos.sh): lo elegido en
#      Ajustes > HTTPS y, si no, config.ini. Tambien aplica un cambio de
#      puertos hecho desde la web.
#   3. Levanta el stack (la app y su Caddy) con docker compose. Caddy publica
#      los puertos en todas las interfaces para que cualquier equipo de la LAN
#      pueda entrar por http://IP_DEL_SERVIDOR:PUERTO
#
# No necesita python3 en el host: solo sh, awk y docker.
# ============================================================================
set -e
cd "$(dirname "$0")"

# ── 1. SECRET_KEY / .env ────────────────────────────────────────────────────
gen_secret() {
    if command -v openssl >/dev/null 2>&1; then
        openssl rand -hex 32
    elif [ -r /dev/urandom ]; then
        od -An -tx1 -N32 /dev/urandom | tr -d ' \n'
    else
        echo "ERROR: no encuentro openssl ni /dev/urandom para generar la SECRET_KEY." >&2
        exit 1
    fi
}

if [ ! -f .env ]; then
    [ -f .env.example ] || { echo "ERROR: falta .env.example" >&2; exit 1; }
    cp .env.example .env
    echo "Creado .env a partir de .env.example."
fi

# Rellena SECRET_KEY si esta vacia o ausente (cubre tambien un .env viejo
# creado a mano). Nunca sobreescribe una clave existente: cambiarla
# invalidaria las sesiones abiertas.
CURRENT_KEY=$(awk -F= '/^SECRET_KEY=/{print $2; exit}' .env)
if [ -z "$CURRENT_KEY" ]; then
    NEW_KEY=$(gen_secret)
    if grep -q '^SECRET_KEY=' .env; then
        # Delimitador | : la clave es hex, nunca lo contiene
        sed "s|^SECRET_KEY=.*|SECRET_KEY=$NEW_KEY|" .env > .env.tmp && mv .env.tmp .env
    else
        printf 'SECRET_KEY=%s\n' "$NEW_KEY" >> .env
    fi
    echo "SECRET_KEY generada automaticamente."
fi

# ── 1b. Usuario del contenedor ──────────────────────────────────────────────
# La app corre sin root (docker-compose.yml): con tu UID/GID, para escribir en
# data/actualizacion, y con el grupo dueño del socket, para hablar con Docker.
# Se guardan en el .env para que tambien funcione `docker compose ...` a mano.
DOCKER_SOCK=/var/run/docker.sock
fijar_env() {
    if grep -q "^$1=" .env; then
        sed "s|^$1=.*|$1=$2|" .env > .env.tmp && mv .env.tmp .env
    else
        printf '%s=%s\n' "$1" "$2" >> .env
    fi
}
[ -S "$DOCKER_SOCK" ] || { echo "ERROR: no encuentro el socket de Docker en $DOCKER_SOCK" >&2; exit 1; }
fijar_env DM_UID "$(id -u)"
fijar_env DM_GID "$(id -g)"
fijar_env DOCKER_GID "$(stat -c %g "$DOCKER_SOCK")"

# ── 2. Puertos ──────────────────────────────────────────────────────────────
# La regla de qué puerto manda (Ajustes > HTTPS, luego config.ini) vive en un
# solo sitio, compartido con docker-update.sh. Se resuelve más abajo, cuando
# la imagen ya existe: lo elegido en la web se lee del volumen de datos.
. ./docker-puertos.sh
. ./docker-imagen.sh

HOST_LAN_IPS=$(ips_de_la_lan)
export HOST_LAN_IPS

# Versión de la app (version.py): etiqueta de la imagen en docker-compose.yml.
DOCKERMANAGER_VERSION=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' version.py | head -n 1)
[ -n "$DOCKERMANAGER_VERSION" ] || DOCKERMANAGER_VERSION=latest
export DOCKERMANAGER_VERSION

# Buzón del vigilante de actualizaciones. Se crea aquí, como tu usuario: si no
# existe, Docker lo crea como root al montarlo y el vigilante no podría escribir.
mkdir -p data/actualizacion
preparar_carpetas

# ── 3. Arranque ─────────────────────────────────────────────────────────────
# Primero la imagen y después los puertos: lo elegido en Ajustes > HTTPS se lee
# del volumen con la propia imagen (docker-puertos.sh).
# La imagen es la publicada en la release o, si no se puede, una construida aqui.
preparar_imagen "$DOCKERMANAGER_VERSION"
resolver_puertos
docker compose up -d "$@"

# ── 4. Como entrar desde la LAN ─────────────────────────────────────────────
LAN_IP=$(hostname -I 2>/dev/null | awk '{print $1}')
[ -n "$LAN_IP" ] || LAN_IP=$(ip route get 1.1.1.1 2>/dev/null | awk '{print $7; exit}')
[ -n "$LAN_IP" ] || LAN_IP="IP_DEL_SERVIDOR"

echo
echo "DockerManager $DOCKERMANAGER_VERSION levantado (HTTP $PORT, HTTPS $HTTPS_PORT)."
echo "  Local:        http://localhost:$PORT"
echo "  Desde la LAN: http://$LAN_IP:$PORT"
if json_https_activo "$ESTADO_TLS"; then
    echo "  Con HTTPS:    https://$LAN_IP:$HTTPS_PORT"
else
    echo
    echo "Va por HTTP sin cifrar: la contraseña y la sesión viajan en claro."
    echo "Para cifrarlo en la LAN: Ajustes > HTTPS en la web."
fi
echo
echo "Si otro equipo de la red no conecta, abre los puertos en el firewall:"
echo "  sudo ufw allow $PORT/tcp && sudo ufw allow $HTTPS_PORT/tcp"
