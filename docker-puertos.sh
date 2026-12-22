# shellcheck shell=sh
# Puertos con los que levantar el stack. Se carga con "." desde docker-up.sh y
# docker-update.sh (no se ejecuta suelto), para que la regla viva en un solo
# sitio: si cada script la repitiese, bastaría con que uno cambiara para que el
# puerto que publica Docker y el que usa la app se separasen.
#
# Orden de prioridad, para cada uno de los dos puertos:
#
#   1. Lo elegido en Ajustes > HTTPS, en /data/tls/estado.json, dentro del
#      volumen de datos.
#   2. config.ini ([server] port y https_port).
#   3. 3080 y 3443.
#
# A diferencia de httpWebServer, PORT en .env NO manda: el .env.example de las
# versiones anteriores traía PORT=3000 con la nota de que docker-up.sh lo
# sobrescribía siempre, así que casi todos los .env lo tienen y nadie lo eligió.
#
# Shell puro, sin python en el host, como el resto de los scripts.

PUERTO_HTTP_FABRICA=3080
PUERTO_HTTPS_FABRICA=3443

# Valor de una clave de una sección de config.ini. Ignora comentarios (; o #).
valor_ini() {
    awk -F= -v seccion="$1" -v clave="$2" '
        /^[[:space:]]*[;#]/ { next }
        /^[[:space:]]*\[/   { s=$0; gsub(/[][ \t\r]/, "", s); next }
        s == seccion {
            k=$1; gsub(/[ \t\r]/, "", k)
            if (k == clave) { v=$2; gsub(/[ \t\r]/, "", v); print v; exit }
        }
    ' config.ini 2>/dev/null
}

# Un puerto que el contenedor puede abrir sin privilegios.
puerto_valido() {
    case "$1" in
        ''|*[!0-9]*) return 1 ;;
    esac
    [ "$1" -ge 1024 ] && [ "$1" -le 65535 ]
}

# Número de una clave de estado.json leído por la entrada estándar. tls.py lo
# escribe con una clave por línea (json.dump con indent), que es lo que permite
# leerlo con sed; un null o una clave ausente dan vacío.
json_numero() {
    sed -n "s/.*\"$1\"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p" | head -n 1
}

# Si estado.json dice que el HTTPS está activo.
json_https_activo() {
    printf '%s' "$1" | grep -q '"activado"[[:space:]]*:[[:space:]]*true'
}

# Lee estado.json del volumen con la imagen de la app, ya construida, y el
# mismo usuario que la app (dueño de /data/tls, 700). Por "compose run" y no
# "docker run" porque el nombre real del volumen lleva delante el del proyecto
# de Compose. Sin dependencias ni red: solo lee un fichero.
leer_estado_tls() {
    docker compose run --rm --no-deps -T --network none --entrypoint cat \
        dockermanager /data/tls/estado.json 2>/dev/null || true
}

# Resuelve y exporta PORT y HTTPS_PORT. Deja también ESTADO_TLS con el
# contenido de estado.json, por si quien llama quiere saber si el HTTPS está
# activo. Necesita la imagen ya construida.
resolver_puertos() {
    ESTADO_TLS=$(leer_estado_tls)

    PORT=$(printf '%s' "$ESTADO_TLS" | json_numero puertoHttp)
    puerto_valido "$PORT" || PORT=$(valor_ini server port)
    puerto_valido "$PORT" || PORT=$PUERTO_HTTP_FABRICA

    HTTPS_PORT=$(printf '%s' "$ESTADO_TLS" | json_numero puertoHttps)
    puerto_valido "$HTTPS_PORT" || HTTPS_PORT=$(valor_ini server https_port)
    puerto_valido "$HTTPS_PORT" || HTTPS_PORT=$PUERTO_HTTPS_FABRICA

    # Dos puertos publicados iguales: Docker se negaría a levantar y el
    # servidor se quedaría parado. Antes que eso, se mueve el HTTPS.
    if [ "$PORT" = "$HTTPS_PORT" ]; then
        if [ "$PORT" = "$PUERTO_HTTPS_FABRICA" ]; then
            HTTPS_PORT=$((PORT + 1))
        else
            HTTPS_PORT=$PUERTO_HTTPS_FABRICA
        fi
        echo "Aviso: el puerto HTTP y el HTTPS coincidían ($PORT); el HTTPS pasa al $HTTPS_PORT." >&2
    fi

    export PORT HTTPS_PORT
}

# IPs de este servidor en la LAN. Se pasan al contenedor porque desde dentro
# no se pueden averiguar (allí solo se ve la IP del puente de Docker) y son
# justo las que tiene que cubrir el certificado si se activa el HTTPS.
ips_de_la_lan() {
    if command -v hostname >/dev/null 2>&1 && hostname -I >/dev/null 2>&1; then
        hostname -I
    elif command -v ip >/dev/null 2>&1; then
        ip -4 -o addr show scope global | awk '{split($4,a,"/"); printf "%s ", a[1]}'
    fi
}

# Crea las carpetas elegidas en el .env (copias programadas y proyectos de
# Compose) si no existen. Si las creara Docker al montarlas serían de root y la
# app, que corre con tu usuario, no podría escribir en ellas.
preparar_carpetas() {
    for variable in COPIAS_DIR PROYECTOS_DIR; do
        carpeta=$(sed -n "s/^$variable=//p" .env | tail -n 1 | tr -d "\"'\r")
        case "$carpeta" in
            "") ;;
            /*) mkdir -p "$carpeta" || { echo "ERROR: no se pudo crear $carpeta ($variable en el .env)" >&2; exit 1; } ;;
            *) echo "ERROR: $variable tiene que ser una ruta absoluta en el .env: $carpeta" >&2; exit 1 ;;
        esac
    done
}
