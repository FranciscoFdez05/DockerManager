# shellcheck shell=sh
# De dónde sale la imagen de DockerManager. Se carga con "." desde docker-up.sh
# y docker-update.sh, después de docker-puertos.sh (usa valor_ini).
#
# Cada release publica su imagen ya construida en ghcr.io
# (.github/workflows/release.yml). Si el código de este clon es exactamente el
# de esa release, se descarga; si no lo es (cambios propios, una rama por
# delante, sin release) o no se puede descargar, se construye aquí.
#
# La instalación desde el .tar.gz de la release no trae el código: su compose
# apunta a ghcr.io y solo se descarga.
#
# Con un clon, en los dos casos la imagen acaba llamándose dockermanager:X.Y.Z, que es el
# nombre que usan docker-compose.yml y la vuelta atrás.

# Nombre de la imagen en docker-compose.yml, sin la versión.
imagen_del_compose() {
    nombre=$(sed -n 's/^ *image: *\(.*\):\${DOCKERMANAGER_VERSION.*/\1/p' docker-compose.yml 2>/dev/null | head -n 1)
    printf '%s' "${nombre:-dockermanager}"
}

# Repositorio de config.ini ([actualizacion] repositorio), en minúsculas: los
# nombres de imagen no admiten mayúsculas.
repositorio_imagen() {
    repo=$(valor_ini actualizacion repositorio | tr '[:upper:]' '[:lower:]')
    printf 'ghcr.io/%s' "${repo:-franciscofdez05/dockermanager}"
}

# Si lo que entra en la imagen es idéntico al de la release $1. config.ini no
# cuenta: se monta desde el host. Un fichero sin versionar en static/ sí.
codigo_de_la_release() {
    git rev-parse -q --verify "refs/tags/v$1^{commit}" >/dev/null 2>&1 || return 1
    git -c core.fileMode=false diff --quiet "refs/tags/v$1" -- \
        Dockerfile .dockerignore requirements.txt static ':(glob)*.py' 2>/dev/null || return 1
    [ -z "$(git ls-files --others --exclude-standard -- static 2>/dev/null)" ]
}

descargar_imagen() {
    # DM_CONSTRUIR=1 obliga a construir (lo usa la CI).
    [ -z "$DM_CONSTRUIR" ] || return 1
    codigo_de_la_release "$1" || return 1
    remota="$(repositorio_imagen):$1"
    echo "Descargando $remota"
    docker pull "$remota" || return 1
    docker tag "$remota" "dockermanager:$1" || return 1
    # Fuera el nombre de ghcr.io: solo quita la etiqueta, la imagen se queda.
    docker rmi "$remota" >/dev/null 2>&1 || true
}

# Deja lista la imagen de la versión $1, descargada o construida.
preparar_imagen() {
    imagen_compose=$(imagen_del_compose)
    if [ "$imagen_compose" != dockermanager ]; then
        docker pull "$imagen_compose:$1"
        return
    fi
    if descargar_imagen "$1"; then
        return 0
    fi
    echo "No se usa la imagen publicada de la $1: se construye aquí."
    docker compose build
}
