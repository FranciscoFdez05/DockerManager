# Documentación de DockerManager

[Leer en inglés](DOCUMENTATION.en.md) · [Volver al README](README.md)

Referencia completa de DockerManager: cómo está hecho, cómo se configura, su API y cómo se desarrolla y publica. Para instalarlo y empezar a usarlo basta el [README](README.md).

- [Arquitectura](#arquitectura)
- [Cómo funciona cada parte](#cómo-funciona-cada-parte)
- [Configuración](#configuración)
- [Datos guardados](#datos-guardados)
- [Copias](#copias)
- [Actualización](#actualización)
- [Referencia de la API](#referencia-de-la-api)
- [Compilación y desarrollo](#compilación-y-desarrollo)
- [Pruebas](#pruebas)
- [Publicar una versión](#publicar-una-versión)

## Arquitectura

La aplicación es un único proceso de Python que sirve la interfaz web, la API y los WebSockets, y habla con Docker por su socket. Las tareas periódicas (conexiones, eventos, consumo, imágenes nuevas, copias programadas y Telegram) van en hilos del mismo proceso.

Con Docker, `docker-compose.yml` levanta tres servicios:

| Contenedor | Función |
|---|---|
| `dockermanager-permisos` | De un solo uso: cede el volumen de datos a tu usuario y termina |
| `dockermanager` | La aplicación. Corre sin root y no publica ningún puerto |
| `dockermanager-caddy` | Proxy Caddy. Publica los puertos HTTP y HTTPS y gestiona los certificados |

`docker-up.sh` escribe en el `.env` tu usuario (`DM_UID`, `DM_GID`) y el grupo dueño del socket (`DOCKER_GID`), con los que corre la aplicación. El acceso al socket de Docker sigue equivaliendo a root en el servidor.

En la instalación nativa solo existe la aplicación, como servicio de systemd.

### Tecnologías

| Capa | Tecnología |
|---|---|
| Backend | Python 3.12, FastAPI, Uvicorn |
| Docker SDK | `docker` 7.1 |
| Estadísticas del host | `psutil` 6.1 |
| Autenticación | `bcrypt` (coste 12) |
| Tiempo real | WebSocket (logs, stats, terminal) |
| Terminal | xterm.js 5.3 + FitAddon |
| Gráficas | Chart.js 4.4 |
| Frontend | HTML + CSS + Vanilla JS |
| Despliegue | Docker Compose |

### Estructura de carpetas

```
DockerManager/
├── main.py              # App FastAPI: REST API, WebSockets, autenticación
├── config.py            # Carga de config.ini + variables de entorno
├── config.ini           # Configuración editable
├── .env.example         # Plantilla del .env
├── requirements.txt
├── requirements-dev.txt # Dependencias de las pruebas
├── version.py           # Número de versión
├── Dockerfile
├── docker-compose.yml
├── docker-up.sh         # Script de arranque (.env + puertos + compose up)
├── docker-puertos.sh    # Resolución de puertos compartida por docker-up.sh y docker-update.sh
├── docker-imagen.sh     # Descarga la imagen de la release o la construye
├── Caddyfile            # Configuración de arranque de Caddy (HTTP en claro); la real la carga la app
├── install.sh           # Instalador nativo (Ubuntu + systemd)
├── docker-update.sh     # Actualiza, comprueba y vuelve atrás si falla
├── actualizacion.py     # Comprobación de versión y petición al vigilante
├── eventos.py           # Historial de eventos de los contenedores (arranques, caídas, salud)
├── seguidorLogs.py      # Logs en vivo de varios contenedores a la vez
├── copias.py            # .tar.gz temporal con carpetas de los contenedores, para descargar
├── copiasProgramadas.py # Copias programadas: cuándo, dónde y cuántas se conservan
├── almacenCopias.py     # Dónde se guardan: carpeta o S3
├── restauracion.py      # Devuelve una copia a sus contenedores
├── consumo.py           # Histórico de CPU y RAM por contenedor y avisos de consumo
├── imagenesNuevas.py    # Pregunta al registro si hay imágenes más nuevas
├── limites.py           # Límites y política de reinicio de un contenedor
├── proyectosCompose.py  # Proyectos de Compose: leer, editar y desplegar
├── totp.py              # Verificación en dos pasos
├── limpieza.py          # Limpieza selectiva de imágenes y volúmenes viejos sin usar
├── telegrama.py         # Cliente de la Bot API, lista blanca y cola de avisos
├── avisos.py            # Qué se avisa y cuándo; comandos de texto del bot
├── menuTelegram.py      # Menú de botones del bot: estado, logs y acciones
├── configTelegram.py    # Configuración de Telegram editable desde la web (.env > web > config.ini)
├── servidor.py          # Métricas del host: CPU, memoria, disco, temperaturas
├── ajustes.py           # Resumen de solo lectura de la configuración para «Ajustes»
├── seguridad.py         # Sesión, límite de intentos, IP del cliente, Origin de los WebSocket
├── tls.py               # HTTPS: API de admin de Caddy, estado del certificado, diagnóstico
├── conexiones.py        # Lee los sockets TCP de cada contenedor en /proc
├── procesos.py          # Procesos del host: CPU, memoria y contenedor
├── trafico.py           # Conexiones abiertas, IPs más activas y velocidad de red
├── estadoContenedor.py  # Contenedores de un solo uso finalizados, tiempo encendido y reinicios
├── fallos.py            # Comprobaciones de salud fallidas y errores de los logs
├── ritmos.py            # Velocidades a partir de contadores del kernel
├── registro.py          # Registro de actividad en SQLite (conexiones, peticiones, acciones)
├── auditoria.py         # Middleware ASGI que registra cada petición y WebSocket
├── tareas.py            # Hilo periódico en segundo plano
├── clienteDocker.py     # Cliente de Docker compartido
├── tests/               # Tests con pytest
├── tools/actualizador/  # Vigilante del host (timer de systemd) que lanza docker-update.sh
├── tools/release/       # Crea el .tar.gz de cada release
├── dockerManager.py     # Menú de consola con órdenes de limpieza de Docker; no lo usa la web
├── metricas.py          # Histórico de rendimiento en memoria; la app no lo usa
├── .github/workflows/   # CI y publicación
├── README.en.md         # README en inglés
├── DOCUMENTACION.md     # Esta documentación, en español
├── DOCUMENTATION.en.md  # Esta documentación, en inglés
├── docs/README.es.md    # Enlace al README en español, por compatibilidad
├── img/logo.svg         # Logo del proyecto
├── assets/preview.png   # Captura del README
└── static/
    ├── index.html
    ├── style.css
    ├── app.js           # Interfaz principal
    ├── inicio.js        # Vista Inicio
    ├── mapa.js          # Mapa de conexiones (grafo SVG)
    ├── programadas.js   # Copias programadas y restauración
    ├── proyectos.js     # Proyectos de Compose
    ├── favicon.svg
    └── manifest.json
```

## Cómo funciona cada parte

### Interfaz

El menú lateral elige qué vista ocupa el contenido principal. Cada vista tiene su URL (`#/contenedores`, `#/servidor`, `#/actividad`...), así que funcionan recargar, atrás, los favoritos y abrir dos vistas en pestañas distintas. En pantallas estrechas el menú se pliega tras el botón de la cabecera.

- **Inicio** — la vista que se abre al entrar: estado general, lo que requiere atención, stacks, uso del servidor, contenedores que más gastan y últimos eventos.
- **Contenedores** — la tabla principal, con pestañas por estado, búsqueda y casillas para iniciar, reiniciar o detener varios a la vez. Botones por fila para iniciar/detener/reiniciar/pausar, logs, estadísticas, inspección, actividad en vivo y terminal.
- **Imágenes / Volúmenes / Redes** — una vista para cada uno, para listar y eliminar; las imágenes también se pueden descargar.
- **Proyectos** — edita y despliega tus proyectos de Compose.
- **Sistema** — información del host y del demonio Docker.
- **Servidor** — estado del host: CPU, memoria, disco, temperaturas y gráfica histórica. Dentro del contenedor, CPU, carga, memoria, E/S de disco y temperaturas son las del host (`/proc` y `/sys` no se aíslan por contenedor). No se muestran el tráfico de red ni los procesos del host: en modo bridge el contenedor solo ve los suyos. Las temperaturas necesitan un sensor expuesto en `/sys/class/hwmon`; las máquinas virtuales no suelen tenerlo.
- **Actividad / Conexiones** — lo que pasa en el servidor ahora mismo y el historial de quién se conecta a qué.
- **Eventos** — historial de arranques, paradas, caídas (con su código de salida), faltas de memoria y cambios de salud de los contenedores. Funciona sin Telegram y recupera lo ocurrido con la app parada, si Docker aún lo recuerda.
- **Registros** — logs en vivo de hasta 20 contenedores, o de un grupo entero, mezclados por hora, con búsqueda resaltada, solo errores, pausa y descarga. Sigue el final hasta que subes a leer y recuerda la selección en el navegador. Al abrirse trae también los errores de las últimas 24 horas de cada contenedor. Los errores se detectan con el mismo criterio que **Ver fallos**.
- **Avisos** — log de todo lo que se ha avisado por Telegram: hora, criticidad (crítico, error, advertencia o info), categoría, texto y si no se pudo entregar, con búsqueda y filtros por categoría y criticidad. La de los errores en los logs es una heurística según el nivel y el texto de cada línea. Se guarda en `registro.db` con la misma retención que el resto. No incluye las respuestas a los comandos ni a los botones del bot.
- **Copias** — elige las carpetas importantes de cada contenedor (volúmenes, carpetas del servidor montadas u otra ruta que escribas) y descárgalas en el equipo desde el que usas el panel, o prográmalas y restaura las ya hechas. Ver [Copias](#copias).
- **Limpieza** — muestra las imágenes y volúmenes viejos sin usar antes de borrarlos, e incluye el botón de prune. La antigüedad por defecto es `[limpieza] dias_por_defecto` en `config.ini`.
- **Ajustes** — al pie del menú lateral. Vista de solo lectura de la configuración en vigor (`config.ini` y `.env`), agrupada en *Cuenta y seguridad*, *HTTPS*, *Avisos*, *Actualizaciones* y *Servidor y limpieza*, con las acciones relacionadas: cambiar la contraseña, mensaje de prueba de Telegram, comprobar/lanzar la actualización y abrir la vista Limpieza. Los valores se siguen cambiando en `config.ini` / `.env` y se aplican al reiniciar. El token de Telegram nunca llega al navegador, ni enmascarado.

### Contenedores

- Lista todos los contenedores con nombre, imagen, estado, puertos y estadísticas en vivo de CPU/RAM
- Contenedores agrupados por stack de Docker Compose o, si no hay, por el prefijo del nombre (`App`, `App-db`, `App-caddy` comparten grupo), con grupos plegables e inicio/reinicio/parada de un grupo completo
- Iniciar, detener, reiniciar, pausar y reanudar contenedores
- Estado del healthcheck, tiempo encendido, reinicios automáticos y filtro por estado
- Los contenedores de un solo uso que terminaron bien (código 0 y política de reinicio `no` u `on-failure`) salen como **Finalizado** y no cuentan como caídos
- Detener o pausar un contenedor no es un error: solo avisan los que terminan con un código de error (salvo una parada pedida), se quedan sin memoria, se reinician sin parar o no superan su comprobación de salud
- Orden por nombre, CPU o RAM dentro de los grupos, con el total de CPU y RAM de cada grupo desplegado
- Crear contenedores desde la UI: imagen, nombre, comando, política de reinicio, puertos, variables de entorno, volúmenes y red
- Streaming de logs en tiempo real con desplazamiento automático, limpiar y descargar como `.log`
- Botón **Ver fallos** en los contenedores con fallos: comprobaciones de salud fallidas con su salida y solo las líneas de error (con sus trazas) de las últimas 5000 líneas de log, limitadas a las últimas 24 horas salvo que elijas **Todos**
- Terminal interactiva (xterm.js) con detección automática de `bash`/`sh` y redimensionado dinámico
- Modal de estadísticas en vivo: CPU%, RAM%, I/O de red y gráfico deslizante de 60 puntos (Chart.js)
- Histórico de CPU y RAM de cada contenedor en el mismo modal (últimas 24 horas, 7 o 30 días), guardado en SQLite como media y pico de cada 5 minutos
- Modal de inspección: interfaces de red, montajes, entorno, política de reinicio y límites de recursos
- Cambiar el límite de memoria, el de CPU y la política de reinicio desde el modal de inspección, al momento y sin recrear el contenedor. Al volver a desplegar con Compose mandan los valores de su fichero
- Ventana **En vivo** de cada contenedor, actualizada cada 1,5 segundos: CPU, RAM y velocidad de red, procesos, conexiones TCP abiertas y un historial de los procesos y conexiones que aparecen y terminan mientras está abierta. Las líneas de órdenes completas de `docker top` están en la pestaña **Comandos**. Es un muestreo: lo que empieza y acaba entre dos lecturas puede no salir, y los contenedores con `network_mode: host` no muestran sus propias conexiones. Necesita `pid: host`, salvo **Comandos**
- Notificaciones del navegador cuando un contenedor sale del estado `running`

### Imágenes

- Lista imágenes con etiqueta, ID, tamaño y fecha de creación
- Imágenes y volúmenes clasificados por propietario (stack o contenedor), con un grupo «Sin usar»
- Descargar imágenes por etiqueta
- Eliminar imágenes
- Ver historial de capas
- Comprueba cada 12 horas si el registro tiene una imagen más nueva con las etiquetas en uso. Marca los contenedores y avisa por Telegram, pero nunca descarga ni recrea nada por su cuenta. Las imágenes fijadas por digest, las construidas en local y las de registros que piden iniciar sesión salen como sin comprobar

### Proyectos de Compose

- Vista **Proyectos**: lista los proyectos de Compose de la carpeta que elijas, edita su fichero de Compose y su `.env`, crea otros nuevos, y los despliega, actualiza, detiene o retira enseñando la salida
- Cada cambio se valida con `docker compose config` antes de escribirlo, y la versión anterior se guarda en `proyectos-anteriores`, dentro del directorio de datos. Guardar no despliega
- Desactivada hasta que definas `PROYECTOS_DIR`. Ver [Carpetas del servidor](#carpetas-del-servidor)
- Se buscan carpetas con `compose.yaml`, `compose.yml`, `docker-compose.yaml` o `docker-compose.yml`, hasta tres niveles por debajo de la carpeta elegida
- **Retirar** ejecuta `docker compose down` sin `--volumes`: nunca borra los datos
- El propio DockerManager aparece en la lista, pero no se puede modificar desde ahí

### Volúmenes y redes

- Tarjetas de resumen en **Inicio**: contenedores en marcha, stacks, imágenes, volúmenes y redes
- Listar, inspeccionar y eliminar volúmenes y redes
- Conectar y desconectar contenedores de redes desde el modal de inspección

### Sistema y servidor

- Barra de estadísticas del host (CPU%, RAM, disco y temperatura de CPU si la hay) actualizada cada 4 segundos vía `psutil`
- Vista **Servidor**: estado del host en vivo, refrescado cada 3 segundos mientras está abierta: CPU (total, por núcleo, frecuencia, carga media), RAM y swap, uso de disco y velocidad de lectura/escritura, temperaturas y ventiladores, tiempo encendido y gráfica histórica de CPU / RAM / temperatura. Los valores se ponen en ámbar o rojo al pasar sus umbrales
- Información del demonio Docker: versión, SO, kernel, arquitectura y driver de almacenamiento
- Limpieza con un clic: contenedores detenidos, imágenes huérfanas, volúmenes anónimos sin uso y redes sin uso
- Vista **Limpieza**: lista las imágenes y volúmenes que no usa ningún contenedor (ni siquiera uno parado) y tienen más de N días (30 por defecto), permite elegir imágenes, volúmenes o ambos y borra solo esos

### Conexiones y registro de actividad

- Vista **Conexiones** con cuatro pestañas: **Mapa** (grafo interactivo, ver abajo), **Por contenedor** (qué IPs se conectan a cada contenedor), **Por IP** (a qué contenedores se conecta cada IP) y **Panel** (quién ha usado DockerManager y qué ha hecho)
- **Mapa**: el servidor en el centro, sus contenedores alrededor y líneas entre los que se hablan. Al pulsar un contenedor pasa al centro: a la izquierda, lo que recibe; a la derecha, lo que hace, agrupado en Internet, red local y contenedores. Los grupos se despliegan en IPs y, al pulsar una IP, pasa al centro con todos los contenedores con los que ha hablado. El panel lateral detalla puertos, fechas y muestras. El selector de **grupo** enseña un solo stack: el servidor en el centro, un nodo por cada contenedor del grupo y, colgando de cada uno, todas sus conexiones entrantes (verde) y salientes (azul). Zoom con la rueda, arrastrar para mover y manejo con teclado
- **Mapa en vivo**: el botón **En vivo** cambia el historial por las conexiones abiertas en ese momento, leídas cada 2 segundos, con Internet y la red local como nodos. Los puntos avanzan hacia quien recibe la conexión, el grosor indica cuántas hay, las nuevas destellan y las que se cierran se atenúan. El panel lateral lista las que se abren y se cierran. **Pantalla completa** lo activa solo; se sale con Escape
- Cada pocos segundos (15 por defecto) la app lee los sockets TCP de cada contenedor en marcha (`/proc/<pid>/net/tcp` y `tcp6`) y los del propio servidor (SSH y demás servicios fuera de contenedores). Cada conexión se clasifica como entrante (a un puerto en escucha) o saliente, y las IPs que son de otro contenedor aparecen con su nombre
- Cada petición al panel queda registrada con la IP de origen, la ruta, el contenedor afectado y el código HTTP, incluidos los logins fallidos y las peticiones rechazadas por falta de sesión. Los cambios (arrancar, parar, borrar...), las terminales y los logs en vivo se guardan además uno a uno con fecha y duración
- Se guarda en SQLite (`registro.db` en el volumen de datos), agregado para que el sondeo de la interfaz no acumule filas. Lo que lleva 30 días sin verse se borra (las IPs son datos personales) y cada tabla tiene un tope de 200.000 filas. Las peticiones que no llegan a una ruta conocida (sin sesión, 404) se agrupan como `/api/*`, así que inventar URLs no crea filas nuevas
- Limitaciones: es un muestreo, así que una conexión más corta que el intervalo puede no verse (se cuentan las que se están cerrando, en `TIME_WAIT`, lo que caza la mayoría de peticiones cortas). Detrás de un proxy inverso se ve la IP del proxy; el contenedor de Caddy incluido muestra las IPs reales de quien entra al panel. Los contenedores con `network_mode: host` aparecen dentro del servidor. Solo TCP

### Actividad en tiempo real

- Vista **Actividad** con cuatro pestañas, refrescada cada 3 segundos: **Resumen**, **Procesos**, **Conexiones** y **Tráfico**. Se puede pausar
- Procesos del host con PID, contenedor, UID, CPU (100 % = un núcleo), RAM, hilos, estado y antigüedad, con orden y filtro
- Conexiones TCP abiertas en ese momento, con su estado y clasificadas en red local, Internet o Docker. El histórico está en la vista Conexiones
- IPs con más conexiones hacia el servidor y desde él, y velocidad de red por contenedor y por interfaz
- Los argumentos de los procesos no salen del servidor salvo que actives `[actividad] mostrar_argumentos`: a menudo llevan contraseñas o tokens
- Limitaciones: usa `pid: host` y no pide más privilegios, así que los bytes se conocen por contenedor y por interfaz, no por IP, y cada conexión se asocia a un contenedor, no a un proceso. Una IPv6 pública de tu propia red local aparece como Internet. Solo TCP

### Avisos por Telegram

- Cada aviso empieza por su criticidad: crítico, error, advertencia o info
- Contenedores caídos (código de salida distinto de 0), muertes por falta de memoria (OOM), healthchecks `unhealthy` y bucles de reinicios
- Seguridad: login correcto (con IP), IP bloqueada, cambio de contraseña y configuración inicial
- Versión nueva publicada y resultado de la actualización (correcta o fallida, con la salida del script)
- Temperatura de CPU crítica y disco casi lleno, con aviso de recuperación
- Contenedores que pasan de un umbral de RAM o CPU varios minutos seguidos, con aviso de recuperación
- Versiones nuevas de las imágenes en uso y copias programadas que fallan
- Errores nuevos en los logs de los contenedores en marcha: como mucho un aviso por contenedor cada 30 minutos, con el resto acumulado en el siguiente. La detección es aproximada y puede dar algún falso positivo
- Menú de botones: escribe `Dockers` (o `/dockers`) para listar los contenedores, agrupados por proyecto de Compose como en la web, ver su estado, sus últimos logs y sus fallos (errores de los logs de las últimas 24 horas, o todos con **Ver todos**), y encenderlos, apagarlos o reiniciarlos. Apagar y reiniciar piden confirmación, y los avisos de contenedores llevan los mismos botones
- DockerManager y su Caddy no se pueden apagar desde el bot, solo reiniciar. Tampoco se pueden eliminar contenedores
- Comandos de texto: `/estado`, `/contenedores`, `/ayuda`. Al escribir `/` se sugieren todos, solo a los usuarios autorizados
- Solo los IDs de `TELEGRAM_IDS_PERMITIDOS` reciben avisos, obtienen respuesta y pueden pulsar botones, y solo por chat privado. Los mensajes de cualquier otro se descartan sin leer su texto ni contestar
- Long-polling, sin webhook: no se expone ningún puerto adicional

### Seguridad

- Cookie de sesión: `HttpOnly`, `SameSite=Strict`; la sesión caduca en el servidor y sobrevive a los reinicios del contenedor (en el volumen de datos solo se guarda su HMAC); el logout y el cambio de contraseña la invalidan
- Hash de contraseñas: bcrypt (coste 12)
- Verificación en dos pasos opcional (TOTP) con cualquier aplicación de códigos y 8 códigos de recuperación de un solo uso, en **Ajustes › Cuenta y seguridad**. Si pierdes ambos, ejecuta `docker exec dockermanager python totp.py desactivar` en el servidor
- Protección contra fuerza bruta: 5 intentos fallidos → bloqueo de IP por 15 minutos. `X-Forwarded-For` se ignora salvo que la conexión venga de un proxy de `trusted_proxies` (IPs, redes CIDR o nombres de host; en Docker, el Caddy propio)
- HTTPS opcional en la red local, gestionado desde **Ajustes › HTTPS** sin reiniciar nada: el Caddy propio emite y renueva el certificado con su CA interna. El puerto HTTP sigue siempre en claro como acceso de rescate; por HTTPS la cookie de sesión va con `Secure`
- El login ejecuta bcrypt aunque el usuario no exista: el tiempo de respuesta no revela usuarios válidos
- Los WebSockets (logs, stats, terminal) rechazan el handshake si `Origin` no coincide con el host
- Scripts y estilos del CDN fijados con Subresource Integrity (`integrity`)
- El contenedor corre sin root, con sistema de archivos de solo lectura, `cap_drop: ALL` y `no-new-privileges`
- `pid: host` (para las vistas Conexiones y Actividad) deja a la app ver todos los procesos del host y sus argumentos. Con el socket de Docker montado ya equivalía a root, así que el riesgo añadido es poco; quita esa línea y pon `[registro] conexiones = false` si no lo quieres. Si el daemon de Docker usa `userns-remap`, el contenedor no arranca con `pid: host`: quita la línea
- Mitigación de XSS: todo el contenido dinámico escapado; cabeceras CSP
- Anti-clickjacking: `X-Frame-Options: DENY`
- Prevención de sniffing MIME: `X-Content-Type-Options: nosniff`
- Comparación de credenciales en tiempo constante con `secrets.compare_digest()`

## Configuración

Casi todo se ajusta en `config.ini`. Las variables de entorno `DATA_DIR`, `PORT`, `HOST` y `DOCKER_HOST` tienen prioridad sobre el fichero. En Docker, los cambios se aplican con `docker compose restart dockermanager`, y los de puertos o del `.env`, con `./docker-up.sh`. En la instalación nativa, con `sudo systemctl restart dockergestor`.

### Opciones de config.ini

| Sección | Clave | Por defecto | Descripción |
|---|---|---|---|
| `server` | `port` | `3080` | Puerto de escucha. En Docker, el puerto HTTP en claro que publica Caddy |
| `server` | `https_port` | `3443` | Puerto HTTPS que publica Caddy (solo con Docker) |
| `server` | `bind_host` | `0.0.0.0` | Dirección de bind |
| `docker` | `data_dir` | `./data` | Dónde se guarda `config.json` (usuario + hash de contraseña) |
| `docker` | `docker_socket` | `/var/run/docker.sock` | Socket Unix de Docker |
| `docker` | `contenedores_protegidos` | `dockermanager-caddy` | Contenedores que la web no deja detener, pausar, eliminar ni desconectar (separados por comas) |
| `security` | `session_max_age_days` | `30` | Duración de la sesión |
| `security` | `bcrypt_cost` | `12` | Coste del hash bcrypt |
| `security` | `max_login_attempts` | `5` | Intentos fallidos antes del bloqueo |
| `security` | `lockout_minutes` | `15` | Duración del bloqueo |
| `security` | `trusted_proxies` | vacío | IPs, redes CIDR o nombres de host de proxies inversos, separados por comas, de los que se aceptan `X-Forwarded-For` y `X-Forwarded-Proto`. Los nombres se vuelven a resolver cada 30 s. Docker fija `TRUSTED_PROXIES=caddy` |
| `servidor` | `temperatura_aviso` | `70` | Temperatura de aviso (ºC) si el sensor no publica la suya |
| `servidor` | `temperatura_critica` | `85` | Temperatura crítica (ºC) si el sensor no publica la suya |
| `servidor` | `ruta_disco` | `/` | Ruta cuyo sistema de ficheros mide la vista Servidor |
| `copias` | `caducidad_minutos` | `60` | Minutos que una copia lista espera en el servidor a que la descargues |
| `copias` | `espacio_libre_minimo_mb` | `1024` | Espacio libre que una copia no puede gastar; si baja de ahí, se cancela |
| `copias` | `carpeta` | vacío | Carpeta de las copias programadas en la instalación nativa; vacío = dentro de `data_dir`. En Docker, `COPIAS_DIR` en el `.env` |
| `imagenes` | `comprobar` | `true` | Comprobar si las imágenes en uso tienen una versión nueva |
| `imagenes` | `horas` | `12` | Horas entre comprobaciones |
| `consumo` | `historico` | `true` | Guardar el histórico de CPU y RAM de cada contenedor. Los avisos de consumo lo necesitan |
| `consumo` | `intervalo_segundos` | `60` | Cada cuánto se mide |
| `consumo` | `retencion_dias` | `30` | Días que se guarda. `0` = no borrar nunca |
| `proyectos` | `directorio` | vacío | Carpeta de proyectos de Compose en la instalación nativa. En Docker, `PROYECTOS_DIR` en el `.env` |
| `registro` | `auditoria` | `true` | Registrar cada petición al panel (IP, ruta, contenedor, código) |
| `registro` | `conexiones` | `true` | Muestrear las conexiones TCP de cada contenedor y del servidor. Necesita `pid: host` en `docker-compose.yml` |
| `registro` | `eventos` | `true` | Guardar el historial de eventos de los contenedores |
| `registro` | `intervalo_conexiones_segundos` | `15` | Cada cuánto se muestrea |
| `registro` | `retencion_dias` | `30` | Días que se guarda lo que no se vuelve a ver. `0` = no borrar nunca |
| `registro` | `volcado_segundos` | `10` | Cada cuánto se escriben en disco las peticiones acumuladas |
| `registro` | `max_filas` | `200000` | Tope de filas por tabla; se borran primero las más antiguas para que una inundación de peticiones no llene el disco. `0` = sin tope |
| `actividad` | `mostrar_argumentos` | `false` | Mostrar la línea de órdenes completa de cada proceso. Puede contener contraseñas o tokens |
| `actividad` | `max_conexiones` | `1000` | Tope de conexiones abiertas que se envían al navegador. Los totales y rankings las cuentan todas |
| `telegram` | `notificar` | todas | Categorías de aviso: `sistema`, `contenedores`, `seguridad`, `actualizaciones`, `recursos`, `logs`, `copias` |
| `telegram` | `timeout_segundos` | `10` | Timeout de cada petición a la API de Telegram |
| `telegram` | `intervalo_segundos` | `60` | Cada cuánto se comprueban recursos, actualizaciones y logs de los contenedores |
| `telegram` | `disco_aviso_pct` | `90` | Uso de disco (%) a partir del que se avisa |
| `telegram` | `reinicios_bucle` | `3` | Caídas de un contenedor que cuentan como bucle de reinicios... |
| `telegram` | `ventana_bucle_minutos` | `10` | ...dentro de estos minutos |
| `telegram` | `consumo_memoria_pct` | `90` | RAM de un contenedor (% de su límite, o de la del servidor si no tiene) a partir de la que se avisa. `0` = no avisar |
| `telegram` | `consumo_cpu_pct` | `0` | CPU de un contenedor a partir de la que se avisa; 100 es un núcleo entero. `0` = no avisar |
| `telegram` | `consumo_minutos` | `5` | Minutos seguidos por encima del umbral antes de avisar |
| `security` | `session_cookie_name` | `dm_session` | Nombre de la cookie de sesión. Por HTTPS se le añade `_https` |
| `actualizacion` | `comprobar` | `true` | Comprobar si hay una versión nueva de DockerManager |
| `actualizacion` | `repositorio` | `FranciscoFdez05/DockerManager` | Repositorio de GitHub del que se actualiza |
| `actualizacion` | `rama` | `main` | Rama que se sigue si el repositorio no tiene releases |
| `actualizacion` | `timeout_segundos` | `5` | Tiempo máximo de cada petición a GitHub |
| `actualizacion` | `cache_horas` | `6` | Horas que se recuerda la respuesta. **Comprobar versiones** se la salta |
| `actualizacion` | `directorio` | `./data/actualizacion` | Carpeta compartida con el vigilante. En Docker la fija `ACTUALIZACION_DIR` |
| `limpieza` | `dias_por_defecto` | `30` | Antigüedad mínima que propone la vista **Limpieza**. `0` = cualquiera |
| `limpieza` | `dias_maximos` | `3650` | Valor máximo que acepta la API |
| `cdn` | `jsdelivr` | `https://cdn.jsdelivr.net` | Origen externo permitido en la Content-Security-Policy |

### Variables del .env

`docker-up.sh` crea el `.env` a partir de `.env.example`.

| Variable | Por defecto | Descripción |
|---|---|---|
| `SECRET_KEY` | generada | Protege las sesiones. Sin ella, cada reinicio las cierra; si la cambias, también |
| `HTTPS_ENABLED` | vacío | `false` fuerza el proxy a HTTP |
| `DM_UID`, `DM_GID`, `DOCKER_GID` | automáticas | Usuario y grupos del contenedor. Las rellenan los scripts |
| `PROYECTOS_DIR` | vacío | Carpeta de proyectos de Compose |
| `COPIAS_DIR` | vacío | Carpeta de las copias programadas |
| `TELEGRAM_BOT_TOKEN` | vacío | Token del bot |
| `TELEGRAM_IDS_PERMITIDOS` | vacío | IDs de usuario autorizados |

Los puertos no se fijan aquí: `docker-up.sh` usa los elegidos en **Ajustes › HTTPS** y, si no, los de `config.ini`. Deben estar entre 1024 y 65535.

La instalación nativa no crea ninguna `SECRET_KEY`. Para conservar las sesiones entre reinicios, defínela con `sudo systemctl edit dockergestor`.

### Carpetas del servidor

Dos carpetas del servidor se eligen en el `.env` y se aplican con `./docker-up.sh`. Las dos tienen que ser rutas absolutas en las que tu usuario pueda escribir:

| Variable | Descripción |
|---|---|
| `PROYECTOS_DIR` | Carpeta con tus proyectos de Compose, cada uno en una subcarpeta. Vacía = la vista **Proyectos** queda desactivada |
| `COPIAS_DIR` | Dónde se guardan las copias programadas, mejor en otro disco o en un NAS montado. Vacía = en el volumen de datos |

Quien entre en el panel puede leer y cambiar esos ficheros de Compose y sus `.env`, contraseñas incluidas: activa la verificación en dos pasos.

### Telegram

Telegram se configura desde **Ajustes › Avisos** en la web y se aplica sin reiniciar:

1. Crea el bot con [@BotFather](https://t.me/BotFather) (`/newbot`) y pega el token. Se comprueba con Telegram (`getMe`) antes de guardarlo y nunca se devuelve al navegador.
2. Añade los IDs de usuario que reciben avisos y pueden usar comandos, separados por comas. El tuyo te lo da [@userinfobot](https://t.me/userinfobot). Los IDs de grupo (negativos) se rechazan.
3. Abre un chat privado con tu bot y pulsa **Iniciar**. Telegram no deja que un bot te escriba primero.
4. Usa **Enviar prueba** para comprobar que los mensajes llegan.

Las categorías y los umbrales se cambian en la misma pantalla. Si ya habías guardado tus categorías desde la web, marca ahí `copias` para enterarte de las copias programadas que fallen. Lo guardado desde la web va a `telegram-config.json`, dentro del directorio de datos y con permisos `0600`, y tiene prioridad sobre `[telegram]` de `config.ini`. **Borrar configuración guardada** elimina ese fichero.

Quien entre en una cuenta de Telegram autorizada podrá apagar tus contenedores: activa en ella la verificación en dos pasos. Los logs que envía el bot pasan por los servidores de Telegram sin cifrado de extremo a extremo y pueden contener secretos. Cada acción queda en el log de DockerManager con el ID del usuario.

Si cambian el token o los IDs, los IDs que estaban autorizados reciben un aviso con la IP desde la que se hizo el cambio.

Prioridad: variables de entorno > web > `config.ini`. El token y los IDs también se pueden definir en el `.env`. En ese caso **mandan sobre la web**, y la interfaz los muestra bloqueados:

| Variable | Descripción |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Token del bot |
| `TELEGRAM_IDS_PERMITIDOS` | IDs de usuario autorizados, separados por comas |

En la instalación nativa, defínelas con `sudo systemctl edit dockergestor` (`[Service]` → `Environment=TELEGRAM_BOT_TOKEN=...`).

Lo ya avisado (versión publicada, último resultado de actualización) se guarda en `telegram.json` dentro del directorio de datos, para no repetirlo tras un reinicio.

### HTTPS

El stack tiene su propio Caddy delante y la app lo reconfigura en caliente por su API de admin (`caddy:2019`, accesible solo dentro de la red de Compose). Caddy emite el certificado con su CA interna (`tls internal`) y lo renueva solo. El puerto HTTP (`3080`) sigue siempre en claro, también con el HTTPS activo, para que un problema con el certificado no deje a nadie fuera. El HTTPS va en su propio puerto (`3443`).

Desde **Ajustes › HTTPS**:

1. **Emitir.** Cubre la dirección por la que estás entrando y las IPs del servidor en la LAN. Todavía no se enciende nada: el puerto HTTPS solo sirve una página de prueba.
2. **Instalar la CA en cada aparato.** Se descarga en `/ca.crt` (pública, sin iniciar sesión: es la parte pública de la CA; la clave privada se queda en el volumen de Caddy). Comprueba que la huella SHA-256 que enseña el aparato coincide con la de Ajustes. En iPhone, actívala además en *Ajustes › General › Información › Ajustes de confianza de certificados*.
3. **Comprobar.** El navegador abre una conexión cifrada al puerto HTTPS y dice si se fía del certificado.
4. **Activar.** Se aplica al momento, sin reiniciar nada.

El **diagnóstico** comprueba cada paso desde el servidor, con handshakes TLS reales nombre a nombre. Los puertos se cambian en la misma pantalla y se aplican al ejecutar `./docker-up.sh` (Docker solo abre puertos al crear los contenedores). El estado se guarda en `tls/estado.json`, dentro del volumen de datos.

| Variable | Descripción |
|---|---|
| `HTTPS_ENABLED` | `false` fuerza el proxy a HTTP en claro (salida de emergencia). Se aplica con `./docker-up.sh` |

Sin Docker (instalación nativa) no hay Caddy y la pantalla de HTTPS es solo informativa: pon delante tu propio proxy con TLS y añádelo a `trusted_proxies`.

Caddy corre como root dentro de su contenedor. La imagen oficial guarda la CA y la configuración en `/data` y `/config`, que son de root, y su binario lleva la capability para abrir puertos, que falla con `cap_drop: ALL`. Sí lleva `no-new-privileges`.

> **Atención:** también el puerto HTTP pasa por Caddy. Parar o borrar `dockermanager-caddy` deja la web sin acceso hasta volver a ejecutar `./docker-up.sh` en el servidor, así que la web no deja detenerlo, pausarlo, eliminarlo ni desconectarlo de su red (reiniciarlo sí). La lista de contenedores protegidos es `[docker] contenedores_protegidos` en `config.ini`. No uses `docker compose down -v`: borra el volumen de Caddy y su CA, y habría que instalar una nueva en todos los aparatos. `docker-update.sh` copia la CA a `backups/caddy-pki` (incluida su clave privada) antes de cada actualización.

## Datos guardados

En Docker están en el volumen `dockermanager-data`; en la instalación nativa, en `/opt/dockergestor/data`.

| Fichero o carpeta | Contenido |
|---|---|
| `config.json` | Usuario, hash de la contraseña y verificación en dos pasos |
| `session.json` | HMAC de la sesión y su caducidad |
| `registro.db` | SQLite con las tablas `conexiones`, `peticiones`, `acciones`, `eventos` y `avisos` |
| `consumo.db` | SQLite con la media y el máximo de CPU y RAM de cada contenedor, en tramos de 5 minutos |
| `imagenes.json` | Resultado de la última comprobación de imágenes |
| `telegram-config.json` | Configuración de Telegram guardada desde la web |
| `telegram.json` | Lo que ya se ha avisado |
| `copias-programadas.json` | Programaciones y conexión con S3, con su clave |
| `copias-programadas/` | Copias programadas, si no se ha elegido otra carpeta |
| `copias-temporales/` | Copia en preparación o lista para descargar |
| `proyectos-anteriores/` | Las 10 últimas versiones de cada fichero de Compose y `.env` editado |
| `tls/estado.json` | Estado del HTTPS y puertos elegidos |

Los certificados de Caddy van aparte, en el volumen `dockermanager-caddy-data`. La carpeta `data/actualizacion` del proyecto es el buzón que comparten la aplicación y el vigilante:

| Fichero | Quién lo escribe | Contenido |
|---|---|---|
| `solicitada.json` | La aplicación | Petición de actualizar |
| `progreso.json` | `docker-update.sh` | Paso actual, total y título |
| `estado.json` | El vigilante | `en_marcha`, `ok` o `fallo`, con el final de la salida |
| `latido` | El vigilante | Se toca en cada pasada: indica que está instalado |

## Copias

La sección **Copias** prepara un `.tar.gz` temporal en el servidor y el navegador lo descarga. Cada carpeta queda en `<contenedor>/<ruta dentro del contenedor>`, con sus dueños y permisos.

- Cada contenedor se pausa mientras se lee, para no copiar a medias una base de datos en uso. El propio panel y los contenedores protegidos se copian en marcha.
- El fichero va sin cifrar y puede llevar contraseñas. Descárgalo por el puerto HTTPS y guárdalo en un sitio seguro.
- La copia del servidor se borra a la hora. Preparar una nueva sustituye a la anterior.
- Lo descargado así se restaura a mano, con los pasos de [Restaurar una copia a mano](README.md#restaurar-una-copia-a-mano).

### Copias programadas

Marca las carpetas y pulsa **Programar** para repetir una copia los días y a la hora que elijas. Se guarda en `COPIAS_DIR` o en un bucket compatible con S3 (AWS, Backblaze B2, Cloudflare R2, MinIO...) y se conservan las últimas N. Si el servidor estaba apagado a esa hora, se hace al arrancar. Los fallos se avisan por Telegram (categoría `copias`).

**Restaurar** comprueba el fichero, para los contenedores, guarda cómo están ahora en `antes-de-restaurar` (se conservan las 3 últimas), sustituye el contenido de las carpetas por el de la copia y vuelve a arrancarlos. Si la escritura falla a medias, se quedan parados para que no trabajen con datos a medio restaurar.

Las copias van sin cifrar, tanto en la carpeta como en S3. Prueba una restauración antes de necesitarla.

- Admite hasta 50 programaciones, que conservan entre 1 y 365 copias cada una.
- La hora usa la zona horaria del navegador con el que se programó.
- Para S3, pulsa **Configurar S3**. La conexión se prueba antes de guardarla.

## Actualización

```bash
./docker-update.sh
```

El script pasa a la última [release](https://github.com/FranciscoFdez05/DockerManager/releases)
(etiqueta `vX.Y.Z`) y descarga de `ghcr.io` su imagen ya construida. Si has cambiado el código o no se
puede descargar, la construye en el servidor. Un repositorio sin releases (un fork, por ejemplo) sigue
su rama.

**Desde la web** — pulsa la versión de la cabecera (`2.0.0`) y se abre el desplegable de
actualización: versión instalada y última publicada (la última release de GitHub), **Comprobar
versiones** y **Actualizar ahora**. Si hay versión nueva, la versión lleva un punto ámbar. Los dos
botones abren la ventana de actualización, con las dos versiones y las novedades de cada versión
intermedia, leídas del `CHANGELOG.md` de esa release. La app no puede sustituir su propio contenedor sin matarse a mitad, así que el
botón solo deja una petición; la recoge un **vigilante** en el host (un temporizador de systemd
que mira cada 30 s) y ejecuta `docker-update.sh`. Se instala una vez:

```bash
sudo ./tools/actualizador/instalar-vigilante.sh
```

Al confirmar, la misma ventana enseña cada paso según lo informa el servidor: petición recogida,
comprobación local, descarga, imagen, reinicio y comprobación de que responde,
con lo que tardó cada uno. Se puede cerrar (la actualización sigue en el servidor) y volver a abrir
con **Ver cómo va** en la versión. Al terminar ofrece **Recargar**. Si la versión nueva no arranca,
el script vuelve a la que estaba en marcha, y la ventana muestra el paso que falló, la salida del
script y **Reintentar**.

> Si la descarga no termina en 3 minutos (por ejemplo, servidor sin red), la actualización se corta
> con un error, el contenedor en marcha no se toca y la ventana ofrece **Reintentar**.

> Si instalaste el vigilante con la 1.2.0 o una anterior, vuelve a ejecutar el instalador una vez
> después de actualizar: la unidad de systemd lanza ahora el script con `sh` y ya no depende de su
> permiso de ejecución.

Para recrear los contenedores sin cambiar de versión:

```bash
docker compose down
./docker-up.sh
```

En la instalación nativa no se usa `docker-update.sh`. Actualiza el clon y repite el instalador, que conserva `config.ini`:

```bash
git pull
bash install.sh
sudo systemctl restart dockergestor
```

## Referencia de la API

Todas las rutas de `/api` piden sesión, salvo `/api/health`, `/api/auth/status`, `/api/auth/setup` y `/api/auth/login`. Sin sesión responden 401, y 403 si aún no se ha creado la cuenta. Los errores llevan el motivo en `detail`.

### API: Autenticación

| Método | Ruta | Descripción |
|---|---|---|
| `GET` | `/api/auth/status` | Estado de auth (`setup_needed`, `authenticated`) |
| `POST` | `/api/auth/setup` | Creación de cuenta inicial |
| `POST` | `/api/auth/login` | Login (limitado: 5 intentos / 15 min). Con la verificación en dos pasos activa, añade `codigo`; sin él responde 401 con `requiereCodigo: true` |
| `POST` | `/api/auth/2fa/iniciar` | Empieza a activarla: `{"password"}` → clave y QR |
| `POST` | `/api/auth/2fa/confirmar` | La activa: `{"codigo"}` → códigos de recuperación |
| `POST` | `/api/auth/2fa/desactivar` | La desactiva: `{"password", "codigo"}` |
| `POST` | `/api/auth/logout` | Logout |
| `POST` | `/api/auth/change-password` | Cambiar contraseña |

### API: Contenedores

| Método | Ruta | Descripción |
|---|---|---|
| `GET` | `/api/containers` | Listar todos (`finalizado: true` en los de un solo uso ya terminados, `error_salida` con el código en los que fallaron) |
| `POST` | `/api/containers/create` | Crear |
| `POST` | `/api/containers/{id}/start` | Iniciar |
| `POST` | `/api/containers/{id}/stop` | Detener |
| `POST` | `/api/containers/{id}/restart` | Reiniciar |
| `POST` | `/api/containers/{id}/pause` | Pausar |
| `POST` | `/api/containers/{id}/unpause` | Reanudar |
| `DELETE` | `/api/containers/{id}` | Eliminar |
| `GET` | `/api/containers/{id}/inspect` | Inspección completa |
| `GET` | `/api/containers/{id}/processes` | Lista de procesos (top) |
| `GET` | `/api/containers/{id}/actividad` | Procesos, conexiones abiertas y velocidad de red de un contenedor. `activo: false` y `motivo` si la app no ve los procesos del host |
| `GET` | `/api/containers/{id}/stats_once` | Estadísticas puntuales, tiempo encendido y reinicios (CPU y memoria a `null` si no hay medición) |
| `GET` | `/api/containers/{id}/logs/download` | Descargar logs |
| `GET` | `/api/containers/{id}/consumo` | Histórico de CPU y RAM (`?horas=N`) |
| `GET` | `/api/containers/{id}/limites` | Límites y política de reinicio en vigor |
| `PUT` | `/api/containers/{id}/limites` | Los cambia: cualquiera de `memoriaMb`, `cpus`, `politica`, `reintentos`; `null` quita un límite |
| `GET` | `/api/containers/{id}/fallos` | Solo comprobaciones de salud fallidas y errores de los logs; `?horas=24` limita los errores a las últimas 24 horas |
| `POST` | `/api/containers/{id}/networks/connect` | Conectar a red |
| `POST` | `/api/containers/{id}/networks/disconnect` | Desconectar de red |
| `POST` | `/api/projects/{project}/{op}` | Acción sobre todos los contenedores de un stack: `start`, `stop` o `restart`. Al detener se saltan los protegidos |

### API: Imágenes

| Método | Ruta | Descripción |
|---|---|---|
| `GET` | `/api/images` | Listar |
| `DELETE` | `/api/images/{id}` | Eliminar |
| `POST` | `/api/images/pull` | Descargar por etiqueta |
| `GET` | `/api/images/{id}/history` | Historial de capas |
| `GET` | `/api/imagenes-nuevas` | Imágenes en uso con versión nueva |
| `POST` | `/api/imagenes-nuevas` | Comprobar ahora |

### API: Proyectos de Compose

| Método | Ruta | Descripción |
|---|---|---|
| `GET` | `/api/proyectos` | Proyectos y última operación, con su salida |
| `POST` | `/api/proyectos` | Crear: `{"nombre", "contenido"}` |
| `GET` | `/api/proyectos/ficheros` | Fichero de Compose y `.env` de un proyecto (`?proyecto=`) |
| `PUT` | `/api/proyectos/ficheros` | Guarda uno: `{"proyecto", "nombre", "contenido", "huella"}`. 409 si cambió entretanto |
| `POST` | `/api/proyectos/operacion` | `{"proyecto", "accion": "desplegar"}`, o `actualizar`, `detener`, `retirar` |

### API: Volúmenes, Redes y Sistema

| Método | Ruta | Descripción |
|---|---|---|
| `GET` | `/api/volumes` | Listar volúmenes |
| `DELETE` | `/api/volumes/{name}` | Eliminar volumen |
| `GET` | `/api/networks` | Listar redes |
| `DELETE` | `/api/networks/{id}` | Eliminar red |
| `GET` | `/api/system/info` | Info Docker + host |
| `GET` | `/api/system/host` | CPU / RAM / disco / temperatura de CPU |
| `GET` | `/api/system/metrics` | Métricas detalladas del host: CPU por núcleo, carga, memoria, swap, E/S de disco, temperaturas, ventiladores, tiempo encendido |
| `POST` | `/api/system/prune` | Limpieza del sistema |
| `GET` | `/api/copias` | Copia en preparación o lista (`copia`, `null` si no hay) |
| `GET` | `/api/copias/carpetas` | Contenedores y carpetas que se pueden copiar |
| `POST` | `/api/copias` | Prepara una: `{"seleccion": [{"contenedor": "web", "rutas": ["/data"]}], "pausar": true, "configuracion": false}` |
| `GET` | `/api/copias/{id}/descarga` | Descarga el `.tar.gz` |
| `DELETE` | `/api/copias/{id}` | La cancela o la borra del servidor |
| `GET`, `POST` | `/api/copias/programadas` | Lista o crea copias programadas |
| `PUT`, `DELETE` | `/api/copias/programadas/{id}` | Cambia o borra una (los ficheros guardados se conservan) |
| `POST` | `/api/copias/programadas/{id}/ejecutar` | La hace ahora |
| `GET` | `/api/copias/programadas/{id}/ficheros` | Ficheros guardados; con `/{nombre}` se descarga uno de la carpeta |
| `POST` | `/api/copias/programadas/{id}/restaurar` | Restaura: `{"fichero", "contenedores": ["web"]}` |
| `PUT`, `DELETE` | `/api/ajustes/copias-s3` | Guarda (tras probarla) u olvida la conexión con S3 |
| `GET` | `/api/limpieza` | Vista previa de imágenes/volúmenes viejos sin usar (`?dias=N`, por defecto el de `config.ini`) |
| `POST` | `/api/limpieza` | Los borra: `{"dias": 30, "tipos": ["imagenes", "volumenes"]}` |
| `GET` | `/api/actualizacion` | Versión instalada y publicada, y estado de la actualización (`?refrescar=1` salta la caché) |
| `POST` | `/api/actualizacion` | Pide la actualización al vigilante del host |
| `GET` | `/api/health` | Público. 200 si la app habla con Docker y 503 si no. Incluye la versión |
| `GET` | `/api/ajustes` | Configuración en vigor. Nunca incluye el token de Telegram |
| `PUT`, `DELETE` | `/api/ajustes/telegram` | Guarda o borra la configuración de Telegram. Campos: `token`, `ids`, `categorias` y los umbrales |
| `POST` | `/api/ajustes/telegram/prueba` | Envía un mensaje de prueba. 409 si Telegram no está activo |

### API: Conexiones y registro de actividad

| Método | Ruta | Descripción |
|---|---|---|
| `GET` | `/api/conexiones` | Conexiones vistas en cada contenedor (`?contenedor=`, `?ip=`, `?direccion=entrante\|saliente`, `?limite=`). `activo`/`motivo` indican si el muestreo está en marcha. Cada fila incluye `ambito` (`lan`, `internet` o `docker`). |
| `GET` | `/api/eventos` | Eventos de los contenedores, los más recientes primero (`?contenedor=`, `?limite=`) |
| `GET` | `/api/avisos` | Avisos enviados por Telegram, los más recientes primero (`?limite=`) |
| `GET` | `/api/auditoria` | Peticiones al panel agregadas (`peticiones`) y acciones individuales (`acciones`). Filtros: `?ip=`, `?contenedor=`, `?limite=` |

### API: Actividad

| Método | Ruta | Descripción |
|---|---|---|
| `GET` | `/api/actividad/procesos` | Procesos del host (`procesos`) y consumo sumado por contenedor (`grupos`). `cpu` es `null` en la primera lectura |
| `GET` | `/api/actividad/red` | Conexiones abiertas, IPs con más conexiones (`entrantes`, `salientes`) y velocidad de red por contenedor e interfaz |

Ambos devuelven `activo: false` y `motivo` si la app no ve los procesos del host.

### API: HTTPS

| Método | Ruta | Descripción |
|---|---|---|
| `GET` | `/ca.crt` | Certificado raíz de la CA de Caddy (público, sin sesión) |
| `GET` | `/api/ajustes/https` | Estado del HTTPS, puertos y huella de la CA |
| `POST` | `/api/ajustes/https/emitir` | Emite (o reemite) el certificado |
| `POST` | `/api/ajustes/https/comprobar` | Levanta la página de prueba para comprobar el aparato desde el navegador |
| `POST` | `/api/ajustes/https/activar` | Activa el HTTPS |
| `POST` | `/api/ajustes/https/desactivar` | Desactiva el HTTPS (la CA se conserva) |
| `PUT` | `/api/ajustes/https/puertos` | Elige los puertos: `{"puertoHttp": 3080, "puertoHttps": 3443}` |
| `GET` | `/api/ajustes/https/diagnostico` | Comprobación paso a paso con handshakes TLS reales |

### API: WebSockets

| Ruta | Descripción |
|---|---|
| `WS /ws/containers/{id}/logs` | Stream de logs en tiempo real |
| `WS /ws/registros?contenedores=a,b` | Logs en vivo de varios contenedores, en lotes JSON |
| `WS /ws/containers/{id}/stats` | Estadísticas CPU / RAM / red (~1 s de intervalo) |
| `WS /ws/containers/{id}/exec` | Shell interactiva |

Los WebSockets sin sesión válida, o abiertos desde otro origen, se cierran con el código 4001.

## Compilación y desarrollo

La interfaz es HTML, CSS y JavaScript sin paso de compilación. La imagen de Docker parte de `python:3.12-slim` e incluye Docker Compose y Buildx para la vista **Proyectos**.

Para construir la imagen con tu código y levantarla:

```bash
DM_CONSTRUIR=1 ./docker-up.sh
```

Para ejecutar la aplicación sin contenedor, en Linux:

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt
python main.py
```

Escucha en el puerto `3080` y guarda los datos en `./data`. En este modo la pantalla de HTTPS es solo informativa.

Un módulo de Python nuevo hay que añadirlo a las listas de `Dockerfile` e `install.sh`; una prueba lo comprueba.

`dockerManager.py` es una utilidad aparte: un menú de consola para ver, parar y borrar contenedores, imágenes, volúmenes y redes. Sus opciones de limpieza afectan a todo Docker.

```bash
python3 dockerManager.py
```

## Pruebas

```bash
python -m pytest -q
```

No necesitan Docker. Las de los scripts de actualización ejecutan `docker-update.sh` y el vigilante con `docker`, `git` y `curl` falsos en una carpeta temporal; sin un shell `sh` se omiten.

En cada push a `main` y en cada Pull Request, `.github/workflows/ci.yml` hace dos trabajos:

- **tests:** pasa las pruebas con Python 3.12.
- **imagen:** construye la imagen, la arranca con `docker-up.sh` y comprueba que responde a través de Caddy con la versión del código, que no lleva secretos ni datos, y que el paquete de instalación es válido.

## Publicar una versión

1. Pon el número nuevo en `version.py` y en la insignia de `README.md`, `README.en.md` y `docs/README.es.md`, y añade su sección `## [X.Y.Z] - fecha` a `CHANGELOG.md`.
2. Sube los cambios a `main` y espera a que **CI** salga en verde en **Actions**.
3. Sube la etiqueta, con la `v` delante:

```bash
git tag v2.0.1
git push origin v2.0.1
```

`.github/workflows/release.yml` pasa los tests, arranca la imagen, la sube a `ghcr.io` para amd64 y arm64 y, al final, crea la release **en borrador** con las notas del changelog, el `.tar.gz` y su `SHA256SUMS`. Los servidores no ven los borradores.

4. Revisa el borrador y publícalo desde la web o con:

```bash
gh release edit v2.0.1 --draft=false --latest
```

También puedes empezar desde la web creando una **pre-release** con esa etiqueta nueva: el workflow la completa y la deja en borrador. Nunca toca una release ya publicada.

Si falla, no hay release y los servidores no se actualizan. Si fue un fallo puntual, usa **Re-run failed jobs**. Si has tenido que cambiar código, hay que mover la etiqueta al commit nuevo; hazlo solo si esa versión nunca se llegó a publicar.

Solo la primera vez, comprueba que el paquete es público (tu perfil de GitHub → **Packages** → `dockermanager` → **Package settings** → **Change visibility**). Mientras sea privado, los servidores no pueden descargar la imagen y la construyen ellos.
