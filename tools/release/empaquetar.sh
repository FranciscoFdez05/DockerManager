#!/usr/bin/env sh
# Crea el .tar.gz para instalar DockerManager sin clonar el repositorio: solo el
# compose, la configuración de ejemplo y los scripts. La aplicación va en la imagen.
#
# Uso: sh tools/release/empaquetar.sh VERSION IMAGEN DESTINO
#      sh tools/release/empaquetar.sh 1.10.0 ghcr.io/franciscofdez05/dockermanager dist
set -e
[ $# -eq 3 ] || { echo "Uso: $0 VERSION IMAGEN DESTINO" >&2; exit 1; }
version=$1
imagen=$2
mkdir -p "$3"
destino=$(cd "$3" && pwd)
cd "$(dirname "$0")/../.."

temporal=$(mktemp -d)
trap 'rm -rf "$temporal"' EXIT
raiz="$temporal/dockermanager"
mkdir -p "$raiz/tools/actualizador"

cp .env.example config.ini Caddyfile CHANGELOG.md LICENSE version.py docker-puertos.sh docker-imagen.sh "$raiz/"
cp tools/release/LEEME.md "$raiz/LEEME.md"
cp docker-up.sh docker-update.sh "$raiz/"
cp tools/actualizador/*.sh "$raiz/tools/actualizador/"
chmod 755 "$raiz"/docker-up.sh "$raiz"/docker-update.sh "$raiz"/tools/actualizador/*.sh

# La imagen publicada en vez de construirla.
sed -e '/^    build: \.[[:space:]]*$/d' \
    -e "s|image: dockermanager:\${DOCKERMANAGER_VERSION:-latest}|image: $imagen:\${DOCKERMANAGER_VERSION:-$version}|" \
    docker-compose.yml > "$raiz/docker-compose.yml"
if grep -Eq '^ *build:|image: dockermanager:' "$raiz/docker-compose.yml"; then
    echo "ERROR: docker-compose.yml ha cambiado y este script no sabe adaptarlo." >&2
    exit 1
fi

tar -czf "$temporal/paquete.tar.gz" -C "$temporal" dockermanager
mv "$temporal/paquete.tar.gz" "$destino/dockermanager-docker-$version.tar.gz"
echo "$destino/dockermanager-docker-$version.tar.gz"
