# Changelog

El formato sigue [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/).
`docker-update.sh` imprime la primera sección al actualizar.

## [2.0.0] - 2026-12-26

Mismos cambios que la 1.10.0, publicada unas horas antes: solo cambia el número de versión.

### Cambiado
- En **Copias**, los contenedores del mismo proyecto salen juntos en un bloque, con un botón **Todo el proyecto** que marca todas sus carpetas.
- El aviso de errores en los logs incluye siempre una línea crítica si la hay, aunque no esté entre las cinco últimas.
- **Registros** se ha rediseñado: los contenedores se eligen en una lista agrupada por stack, con su estado y sus líneas de error, y la consola ocupa el resto de la ventana. Resalta lo buscado, separa los días y marca las líneas de error. Al subir a leer deja de seguir el final y un botón dice cuántas líneas nuevas hay, así que desaparece la casilla **Auto-scroll**. La selección se recuerda en el navegador y muchas líneas seguidas ya no bloquean la página.
- En **Inicio**, **Mayor uso de CPU** y **Mayor uso de RAM** son ahora gráficas con la evolución de los cinco contenedores que más usan, en la última hora, 24 horas o 7 días. Sin histórico de consumo se siguen viendo las barras.
- Un contenedor **detenido o pausado ya no se trata como un error**: el detenido sale en gris, el pausado conserva su etiqueta ámbar y ninguno aparece en **Requiere atención**, ni pone en rojo o ámbar su stack, ni lanza la notificación del navegador. Solo avisan los que terminaron con error (con su código de salida), se quedaron sin memoria, se reinician sin parar o no superan su comprobación de salud. La pestaña **Con fallos** los incluye a todos.
- La columna **Puertos** dice algo en todas las filas: si un contenedor no publica ninguno, salen en gris sus puertos internos, y si no declara ninguno, «Sin puertos». Los detenidos enseñan los que publicarán al iniciarse.
- `GET /api/containers` añade `error_salida` con el código de los que terminaron con error, e incluye en `ports` los puertos internos, con la lista vacía.
- En **Proyectos**, un proyecto con solo parte de sus contenedores en marcha sale en verde y uno detenido, en gris. Antes salían en ámbar y en rojo.
- La versión de la cabecera se muestra sin la «v»: `2.0.0`.
- Las releases de GitHub incluyen `SHA256SUMS`, para comprobar la descarga, y el comando `docker pull` de su imagen. El CI las deja en borrador y se publican tras revisarlas.

### Añadido
- **Mapa de conexiones en vivo y a pantalla completa**, en **Conexiones › Mapa**. **En vivo** dibuja las conexiones abiertas ahora, cada 2 segundos: puntos que avanzan hacia quien las recibe, líneas más gruesas cuantas más hay, un destello en las nuevas y atenuadas las que se cierran. La vista general enseña también Internet y la red local, y el panel lateral, los últimos cambios. **Pantalla completa** lo activa y, al salir, deja el mapa como estaba.
- **Criticidad** en la vista **Avisos**: cada aviso lleva su nivel (crítico, error, advertencia o info) y se puede filtrar por él. La de los errores en los logs se deduce del nivel que declaran y de lo que dicen: un corte de red que se reintenta es una advertencia; quedarse sin disco, crítico. Los avisos ya guardados también la llevan. Los mensajes de **Telegram** empiezan por ella, con un color: 🔴 crítico, 🟠 error, 🟡 advertencia y 🔵 info. `GET /api/avisos` añade `criticidad`.

### Corregido
- **Registros** ya no enseña los códigos de color de la terminal como texto suelto (`[32m`).

## [1.10.0] - 2026-12-26

### Cambiado
- Sus cambios son los de la 2.0.0, que la sustituye.

## [1.9.0] - 2026-12-23

### Añadido
- **Releases en GitHub con la imagen ya construida** (`ghcr.io/franciscofdez05/dockermanager`, para amd64 y ARM de 64 bits). Las publica `.github/workflows/release.yml` al subir la etiqueta `vX.Y.Z`, si pasan los tests y la imagen arranca.
- **Instalación sin clonar el repositorio**, con el `.tar.gz` de cada release. `docker-update.sh` también la actualiza y conserva `config.ini`.
- Vista **Inicio**, que es ahora la que se abre al entrar: estado general, lo que requiere atención con su acción al lado, stacks, uso del servidor, contenedores que más CPU y RAM gastan y últimos eventos.
- **Selección múltiple** en **Contenedores**: casillas por contenedor, por grupo o para todos, y una barra para iniciar, reiniciar o detener lo elegido.
- Vista **Avisos** con todo lo que se ha avisado por Telegram: hora, categoría, texto y si no se pudo entregar. Se actualiza sola y se puede buscar y filtrar por categoría. Se guarda en `registro.db` desde esta versión, con la misma retención que el resto del registro. No incluye las respuestas a los comandos ni a los botones del bot. Endpoint `GET /api/avisos`.

### Cambiado
- **Contenedores** filtra por estado con pestañas que llevan su recuento, incluida **Con fallos**, y cada stack lleva el color de su estado. Las tarjetas de resumen pasan a **Inicio**. Al filtrar se ven también las coincidencias de los grupos plegados.
- **Iniciar** un grupo reanuda sus contenedores pausados, que antes daban error.
- La versión publicada es la **última release** de GitHub y no lo que haya en `main`. `docker-update.sh` pasa a esa etiqueta. Un repositorio sin releases sigue la rama, como antes.
- `docker-up.sh` y `docker-update.sh` **descargan la imagen** de la release en vez de construirla en el servidor. Si has cambiado el código o no se puede descargar, la construyen como antes.

## [1.8.0] - 2026-12-22

### Añadido
- Ventana **En vivo** de cada contenedor, en el botón que antes abría **Procesos**. Se actualiza cada 1,5 segundos y se puede pausar. Enseña su CPU, RAM y tráfico, sus procesos, sus conexiones TCP abiertas y, en **Cambios**, qué procesos y conexiones aparecen y terminan mientras la miras. La lista de `docker top` sigue en la pestaña **Comandos**. Endpoint `GET /api/containers/{id}/actividad`.
- **Versiones nuevas de las imágenes**: cada 12 horas se pregunta al registro si hay una imagen más reciente con la misma etiqueta. Los contenedores afectados se marcan y se avisa por Telegram. No descarga ni recrea nada.
- **Copias programadas**: por días y hora, en una carpeta del servidor (`COPIAS_DIR` en el `.env`) o en S3, conservando las últimas N, con aviso si fallan (categoría `copias`; si ya habías guardado tus categorías desde la web, márcala en Ajustes › Avisos).
- **Restaurar** una copia programada desde la web. Antes se guarda el estado actual.
- **Verificación en dos pasos** al entrar, con códigos de recuperación, en Ajustes › Cuenta y seguridad. Rescate: `docker exec dockermanager python totp.py desactivar`.
- **Histórico de CPU y RAM** de cada contenedor (24 horas, 7 y 30 días) en la ventana **Recursos**.
- **Avisos de consumo**: contenedores que pasan de un umbral de RAM (90 % por defecto) o CPU durante varios minutos.
- **Límites** de memoria y CPU y política de reinicio, editables desde **Inspect** sin recrear el contenedor.
- Vista **Proyectos** para ver, editar y desplegar proyectos de Docker Compose. Se activa con `PROYECTOS_DIR` en el `.env`.

### Cambiado
- La RAM de cada contenedor descuenta la caché que el sistema puede liberar, igual que `docker stats`: verás cifras más bajas que antes.
- La imagen incluye Docker Compose y buildx para la vista **Proyectos**, así que ocupa más.
- **Ver fallos** muestra al abrirse solo los errores de los logs de las últimas 24 horas, para que los ya corregidos no estorben. Un selector permite ver **Todos**. `GET /api/containers/{id}/fallos` admite `?horas=N`.
- **Fallos** en el bot de Telegram también muestra solo los errores de los logs de las últimas 24 horas, con un botón **Ver todos**.
- **Registros** enseña al abrirse también los errores de las últimas 24 horas de cada contenedor (hasta 200), no solo sus últimas 200 líneas. Así se ven los errores de los que avisa Telegram, como los cortes de conexión del propio bot, aunque el contenedor haya escrito mucho después.

### Corregido
- Al cerrar la ventana **Recursos** saltaba un error interno y la conexión de estadísticas en vivo se quedaba abierta.

## [1.7.1] - 2026-12-16

### Cambiado
- El menú `Dockers` del bot de Telegram muestra los contenedores por grupos, los mismos que la web, con cuántos están en marcha y cuántos con fallos. Al pulsar un grupo salen sus contenedores. Los grupos de un solo contenedor abren directamente su ficha.

## [1.7.0] - 2026-12-16

### Añadido
- Menú de botones en el bot de Telegram. Al escribir `Dockers` salen los contenedores y, de cada uno, su estado, sus últimos logs, sus fallos y los botones para encenderlo, apagarlo o reiniciarlo. Apagar y reiniciar piden confirmación. Ni DockerManager ni su Caddy se pueden apagar desde ahí (`menuTelegram.py`).
- Aviso de Telegram cuando aparecen errores en los logs de un contenedor en marcha, como mucho uno cada 30 minutos por contenedor. Es la categoría `logs`. Si guardaste las categorías desde la web, actívala en **Ajustes › Avisos**.
- Al escribir `/` en el chat, Telegram sugiere los comandos del bot con su descripción. Solo los ven los IDs autorizados.
- Los avisos de contenedores llevan botones para ver sus logs, sus fallos y su estado, y para reiniciarlo.
- Sección **Eventos**: historial de arranques, paradas, caídas con su código de salida, faltas de memoria y cambios de salud de cada contenedor, por días y con filtro por contenedor y por problemas. No necesita Telegram y recupera lo ocurrido mientras la app estaba parada, si Docker aún lo recuerda. Se guarda lo mismo que el resto del registro (30 días) y se apaga con `[registro] eventos = false`. Endpoint `GET /api/eventos` (`eventos.py`).
- Sección **Registros**: logs en vivo de hasta 20 contenedores, o de un grupo entero, mezclados por hora y con un color para cada uno. Tiene búsqueda, **Solo errores**, pausa y descarga de lo que se ve. Si un contenedor se reinicia, se siguen sus logs. WebSocket `/ws/registros` (`seguidorLogs.py`).
- Sección **Copias**: eliges las carpetas importantes de uno o varios contenedores (volúmenes, carpetas del servidor montadas u otra ruta que escribas) y se descargan en el equipo desde el que usas el panel, en un `.tar.gz`. El fichero se prepara en una carpeta temporal del servidor y se borra solo a la hora (`[copias] caducidad_minutos`). Cada contenedor se pausa mientras se lee, para que una base de datos no quede a medias. La restauración es manual: ver el README (`copias.py`).

### Cambiado
- El bot ya no es de solo lectura: los IDs autorizados pueden controlar los contenedores. Revisa la lista en **Ajustes › Avisos**.

## [1.6.0] - 2026-12-15

### Añadido
- Selector de grupo en el **Mapa** de **Conexiones**: enseña un solo stack, con el servidor en el centro, sus contenedores alrededor y todas las conexiones entrantes y salientes de cada uno. Los grupos son los mismos que en la tabla de contenedores.
- Estado **Finalizado** para los contenedores de un solo uso que terminaron bien (código 0 y política de reinicio `no` u `on-failure`), como `dockermanager-permisos`. Salen en gris, tienen su filtro y no cuentan como caídos en los totales, en los avisos del navegador ni en `/estado` y `/contenedores` de Telegram. `GET /api/containers` los marca con `finalizado` (`estadoContenedor.py`).
- Tiempo encendido y reinicios automáticos bajo el estado de cada contenedor. `GET /api/containers/{id}/stats_once` devuelve `uptime_seconds` y `restart_count`.
- La tabla de contenedores se ordena por nombre, CPU o RAM al pulsar la cabecera, sin deshacer los grupos. El orden elegido se recuerda.
- Consumo total de CPU y RAM en la cabecera de cada grupo desplegado.

### Cambiado
- Todas las filas de la tabla de contenedores tienen el mismo alto. **Ver fallos** ocupa el lugar del texto «Con fallos» en vez de añadir una línea.
- El «sin usar» de las tarjetas Imágenes y Volúmenes sale en ámbar y lleva a **Limpieza**.

## [1.5.0] - 2026-12-15

### Añadido
- Pestaña **Mapa** en **Conexiones**: grafo interactivo con el servidor en el centro y sus contenedores alrededor. Al pulsar un contenedor o una IP pasa al centro y se ve qué recibe y qué hace, con grupos desplegables (Internet, red local y contenedores), zoom y un panel con puertos, fechas y muestras. Es la pestaña que se abre por defecto. `GET /api/conexiones` devuelve `ambito` en cada fila (`static/mapa.js`).
- Botón **Ver fallos** en los contenedores con estado «Con fallos». Abre una ventana solo con los fallos: las últimas comprobaciones de salud fallidas, con su salida, y los errores de las últimas 5000 líneas de log. Endpoint `GET /api/containers/{id}/fallos` (`fallos.py`).

### Corregido
- El consumo de un contenedor pasaba a 0 % cuando Docker no daba una medición válida (por ejemplo, durante un reinicio). Ahora se mantiene el último valor recibido; un 0 % es siempre una medición real. En la API, `cpu_pct` y los campos `mem_*` valen `null` si no hay medición.
- La tabla de contenedores muestra la CPU con dos decimales, como la ventana Stats: un consumo bajo ya no aparece como `0.0%`.

## [1.4.2] - 2026-12-15

### Corregido
- `dockermanager-permisos` fallaba en cuanto existía `/data/tls`, porque es una carpeta privada (`0700`) del usuario de la app y el servicio no tenía permiso para entrar. La app no arrancaba al actualizar y tampoco al volver a la versión anterior. Ahora tiene la capability `DAC_READ_SEARCH`, que deja leer pero no escribir.
- Si la versión nueva no arranca, `docker-update.sh` muestra también el log de `dockermanager-permisos`.

## [1.4.1] - 2026-12-15

### Corregido
- Si el servidor perdía la red durante la descarga, la actualización lanzada desde la web podía quedarse en ese paso sin fin, porque `git pull` no tiene tiempo límite. Ahora se corta a los 3 minutos, el contenedor en marcha no se toca, la ventana explica el motivo y se puede reintentar.
- La ventana de actualización seguía mostrando el último paso conocido, con el reloj en marcha, aunque hubiera perdido la conexión con DockerManager. Ahora lo avisa, y también si el reinicio se alarga más de 5 minutos.

## [1.4.0] - 2026-12-15

### Añadido
- Menú lateral con todas las secciones, agrupadas en Docker, Monitorización y Mantenimiento, y con el número de contenedores, imágenes, volúmenes y redes. En pantallas estrechas se pliega tras un botón de la cabecera.
- Cada sección tiene su URL (`#/contenedores`, `#/servidor`, `#/actividad`...): funcionan recargar, atrás, los favoritos y abrir dos secciones en pestañas distintas.
- Las tarjetas de Imágenes, Volúmenes y Redes del resumen llevan a su sección.

### Cambiado
- **Servidor**, **Actividad**, **Conexiones**, **Sistema** y **Limpieza** (antes **Limpiar**) pasan de ventanas a secciones a página completa. Imágenes, Volúmenes y Redes dejan de ir debajo de la tabla de contenedores y tienen la suya.
- **Prune** está ahora en **Limpieza**, y **Ajustes** y **Cerrar sesión**, al pie del menú lateral.
- **Actualizar**, en la cabecera, recarga los datos de la sección abierta. El consumo de cada contenedor solo se consulta con la tabla de contenedores a la vista, y al refrescarla se mantiene el último valor en lugar de un guion.
- Tabla de contenedores: iconos de línea en lugar de emojis, en color solo al pasar el ratón; la salud aparece con texto bajo el estado, las imágenes se muestran sin el digest y los puertos que no caben pasan a otra línea.

### Corregido
- La tecla Escape cerraba las pantallas de login y de configuración inicial y dejaba a la vista la interfaz vacía.
- La confirmación de **Prune** decía que borraba las imágenes sin usar; solo borra las que no tienen etiqueta.

## [1.3.0] - 2026-12-15

### Añadido
- Barra de progreso y lista de pasos al actualizar desde la web, en el desplegable de la versión y en la ventana **Actualizar DockerManager**: comprobar, descargar, construir la imagen, reiniciar y comprobar que responde. Si falla, marca en qué paso. `docker-update.sh` escribe el paso en curso en `data/actualizacion/progreso.json` solo cuando lo lanza el vigilante (`DM_PROGRESO`); a mano no cambia nada. `GET /api/actualizacion` lo devuelve en `progreso` mientras dura.
- HTTPS en la red local con un Caddy propio (`dockermanager-caddy`), con la misma arquitectura que httpWebServer y PorfolioManager. Se gestiona desde **Ajustes › HTTPS** sin reiniciar nada: emitir el certificado con la CA interna de Caddy (`tls internal`), descargar la CA en `/ca.crt` (pública, sin sesión), comprobar cada aparato con una página de prueba, activar y desactivar, diagnóstico paso a paso con handshakes reales y elegir los puertos. Caddy renueva el certificado solo. La app lo reconfigura por la API de admin (`caddy:2019`, solo en la red de Compose) y reaplica el estado guardado al arrancar (`tls.py`). Endpoints bajo `/api/ajustes/https`.
- `[security] trusted_proxies` admite nombres de host, que se resuelven cada 30 s (`seguridad.ProxiesConfiables`). En Docker, `TRUSTED_PROXIES=caddy`: la IP real del cliente sale del `X-Forwarded-For` de Caddy y de nadie más.
- `HTTPS_ENABLED=false` en `.env` como salida de emergencia: el proxy sirve solo en claro.
- Contenedores protegidos (`[docker] contenedores_protegidos`, por defecto `dockermanager-caddy`): la web no deja detenerlos, pausarlos, eliminarlos ni desconectarlos de sus redes, y no ofrece esos botones (`409` en la API). Reiniciarlos sí. Detener su stack entero los salta. Sin esto, parar el proxy desde la propia web dejaba la web sin acceso.
- `docker-update.sh` copia la CA de Caddy a `backups/caddy-pki` antes de cada actualización y comprueba que la app responde también a través de Caddy.
- Ventana **Conexiones**: qué IPs se conectan a cada contenedor y al propio servidor, a qué contenedores se conecta cada IP y quién ha usado el panel. Las conexiones TCP se muestrean cada 15 s desde `/proc/<pid>/net/tcp` (`conexiones.py`), separadas en entrantes y salientes y con el nombre del contenedor cuando la IP es de otro. Cada petición al panel y cada WebSocket se registra con su IP, ruta, contenedor y código, incluidos los logins fallidos (`auditoria.py`). Todo se guarda en `data/registro.db` (SQLite, `registro.py`) y se borra a los 30 días sin verse, con un tope de filas por tabla (`max_filas`) para que una inundación de peticiones no llene el disco. Nueva sección `[registro]` en `config.ini`. Endpoints `GET /api/conexiones` y `GET /api/auditoria`.
- La ventana **Actualizar DockerManager** muestra el tiempo de cada paso, el porcentaje y la espera al vigilante, se puede cerrar y reabrir a mitad (**Ver cómo va**) y al acabar ofrece **Recargar** o, si falló, **Reintentar** con la salida del script. Si la versión nueva no arranca, la vuelta a la anterior sale como un paso más. `GET /api/actualizacion` devuelve `progreso.volviendo` y, tras un fallo, `ultimo.progreso`.
- Ventana **Actividad**: lo que pasa en el servidor en tiempo real, con refresco cada 3 s y botón de pausa. **Resumen** (CPU, RAM, carga, red y mayores consumidores), **Procesos** (todos los del host, con su contenedor, CPU, RAM, hilos y antigüedad), **Conexiones** (cada conexión TCP abierta, con su estado y si el otro extremo está en la red local, en Internet o en Docker) y **Tráfico** (IPs con más conexiones hacia y desde el servidor, y velocidad de red por contenedor y por interfaz). Se lee de `/proc` sin privilegios nuevos (`procesos.py`, `trafico.py`, `ritmos.py`). Los argumentos de los procesos no se envían salvo con `[actividad] mostrar_argumentos = true`, porque pueden llevar contraseñas. Endpoints `GET /api/actividad/procesos` y `GET /api/actividad/red`.

### Cambiado
- **El puerto HTTP de fábrica pasa de 3000 a 3080**, y el HTTPS va en el **3443**. El HTTP sigue siempre en claro, también con el HTTPS activo, como acceso de rescate. Si habías cambiado `[server] port` en `config.ini`, se respeta. **Al actualizar desde la web**, la pestaña abierta en el puerto 3000 se queda en «Reiniciando»: espera un par de minutos y entra por `http://<ip>:3080`. Abre antes el 3080 y el 3443 en el firewall y comprueba que no los usa otro servicio.
- **Comprobar versiones** abre la ventana de actualización con el resultado y las novedades, en vez de un mensaje en el desplegable. Las versiones intermedias salen plegadas.
- Al terminar de actualizar la página ya no se recarga sola.
- El servicio `dockermanager` usa `pid: host` para poder leer las conexiones de los demás contenedores. La app ve los procesos del host; sin esa línea todo lo demás sigue funcionando y la ventana Conexiones explica por qué no hay muestreo.
- Los puertos los publica Caddy; la app ya no publica ninguno (`expose`). Se resuelven en `docker-puertos.sh`, compartido por `docker-up.sh` y `docker-update.sh`: lo elegido en **Ajustes › HTTPS** y, si no, `config.ini`. `PORT` en el `.env` ya no se usa.
- La cookie de sesión por HTTPS se llama `dm_session_https` y lleva `Secure`; por HTTP sigue siendo `dm_session`. Con un solo nombre, la cookie `Secure` impediría guardar la de HTTP (las cookies no distinguen puertos) y el login por el puerto de rescate entraría en bucle.

### Corregido
- El vigilante dejaba de funcionar cuando un `git pull` reemplazaba sus scripts, porque en git no tenían permiso de ejecución. Ahora lo tienen y además se lanzan con `sh`. Si ya tenías el vigilante, vuelve a ejecutar `sudo ./tools/actualizador/instalar-vigilante.sh` una vez.
- Un apagón a mitad de una actualización dejaba el cerrojo puesto y el botón sin efecto para siempre. El cerrojo guarda ahora su pid y se recupera si quedó huérfano.
- Si fallaba `docker compose up`, `docker-update.sh` terminaba sin volver a la versión anterior. Ahora vuelve, y solo da por buena la actualización si quien responde es la versión nueva.
- Reintentar tras una actualización fallida no podía volver atrás: tomaba como anterior la versión del código, ya actualizado, y no la del contenedor en marcha.
- Los temporales del buzón de actualizaciones tenían nombre fijo y el contenedor podía plantar ahí un enlace simbólico que el host seguiría al escribir. Ahora se crean con `mktemp`.

## [1.2.0] - 2026-11-17

### Añadido
- Telegram se configura desde **Ajustes › Avisos** sin reiniciar (`configTelegram.py`). El token se comprueba con Telegram (`getMe`) antes de guardarlo y nunca vuelve al navegador. También se editan los IDs autorizados, las categorías y los umbrales. Se guarda en `data/telegram-config.json` (`0600`). Prioridad: `.env` > web > `config.ini`; lo que venga del `.env` aparece bloqueado en la web. Cambiar el bot o los IDs avisa a los IDs anteriores con la IP que hizo el cambio. Endpoints `PUT` y `DELETE /api/ajustes/telegram`.
- Botón **Borrar sin usar** en cada grupo de imágenes: borra, una a una, las imágenes del grupo que no usa ningún contenedor (versiones antiguas de una app).

### Cambiado
- Scrollbars finas y oscuras en toda la app. Los modales hacen scroll en su cuerpo en lugar de desbordar la pantalla, y los títulos largos se recortan con puntos suspensivos.
- Hoja de estilos: colores derivados y fuentes en variables, media queries agrupadas al final de mayor a menor ancho, estilos en línea del HTML sustituidos por clases y logo SVG definido una sola vez.
- Anillo de foco visible al navegar con teclado en botones y campos, y sin animaciones si el sistema pide reducir el movimiento.
- Portada del README con logo, título centrado e insignias de versión, Python, FastAPI, Docker y licencia.

### Corregido
- **Comprobar versiones** seguía mostrando la versión anterior hasta 5 minutos después de publicar una nueva: GitHub cachea los ficheros de cada rama en su CDN. Ahora `version.py` y `CHANGELOG.md` se leen del último commit de la rama, que se consulta a la API de GitHub; si la API falla, se leen de la rama como antes.
- La clase `hidden` solo ocultaba en algunos contextos: el modal **Nuevo contenedor** mostraba siempre una barra roja vacía y los formularios de login, configuración inicial y cambio de contraseña dejaban un hueco de más.
- Sin `DM_UID` en el `.env` (modo root de compatibilidad), `dockermanager-permisos` pasaba el buzón de actualizaciones a root y el vigilante del host se quedaba sin permisos. Ahora no toca nada.

## [1.1.0] - 2026-11-17

### Añadido
- La versión de la cabecera abre un desplegable de actualización: versión instalada, última publicada (se lee `version.py` de la rama en GitHub, con caché de 6 h), **Comprobar versiones** y **Actualizar ahora**. Si hay versión nueva, la versión se pone ámbar con un punto.
- Vigilante de actualizaciones (`tools/actualizador/`): un temporizador de systemd en el host que recoge la petición del botón y ejecuta `docker-update.sh`. La app no puede hacerlo ella misma porque recrearía su propio contenedor a mitad de la operación. Se instala una vez con `sudo ./tools/actualizador/instalar-vigilante.sh`; sin él, el desplegable lo dice y no deja pulsar «Actualizar».
- El desplegable sigue la actualización, recarga la página al volver la versión nueva y, si falla, muestra la salida de `docker-update.sh`.
- Sección `[actualizacion]` en `config.ini` y buzón `data/actualizacion/` montado en el contenedor.
- Avisos por Telegram (opcional, `telegrama.py` y `avisos.py`): contenedores caídos, OOM, `unhealthy` y bucles de reinicios; login correcto, IP bloqueada, cambio de contraseña y configuración inicial; versión nueva y resultado de la actualización; temperatura crítica y disco casi lleno; arranque de la app. Comandos de solo lectura `/estado`, `/contenedores` y `/ayuda`. Se configura desde **Ajustes › Avisos** sin reiniciar: el token se comprueba con Telegram antes de guardarlo y nunca vuelve al navegador. También se pueden editar las categorías y los umbrales. Se guarda en `data/telegram-config.json` (`0600`). `TELEGRAM_BOT_TOKEN` y `TELEGRAM_IDS_PERMITIDOS` en el `.env`, si están, tienen prioridad y aparecen bloqueados en la web. Cambiar el bot o los IDs avisa a los IDs anteriores. Endpoints `PUT` y `DELETE /api/ajustes/telegram`. Solo responde y avisa a esos IDs por chat privado, y descarta sin procesar los mensajes de cualquier otro. Sección `[telegram]` en `config.ini`.
- Botón **Limpiar** en la cabecera: muestra las imágenes y volúmenes que no usa ningún contenedor (ni siquiera uno parado) y tienen más de N días, y borra solo los tipos elegidos. Los fallos individuales (imagen con hijas, volumen recién montado) se informan sin detener el resto.
- Endpoints `GET` y `POST /api/limpieza` y sección `[limpieza]` en `config.ini`.
- «Actualizar» del desplegable de versión abre una ventana de confirmación (instalada → publicada, estado y cuándo se comprobó) con las novedades de cada versión intermedia, leídas del `CHANGELOG.md` de la rama configurada. Sustituye al `confirm()` del navegador.
- `GET /api/actualizacion` devuelve también `remota.novedades` y `remota.errorNovedades`.
- Botón **Servidor** en la cabecera: estado del host en vivo (CPU total y por núcleo, frecuencia, carga media, RAM, swap, uso y velocidad del disco, temperaturas, ventiladores y tiempo encendido) con gráfica histórica de CPU, RAM y temperatura. Red y procesos del host no se muestran: en modo bridge el contenedor solo ve los suyos.
- La barra de la cabecera muestra la temperatura de la CPU cuando hay sensor.
- Endpoint `GET /api/system/metrics` (`servidor.py`) y sección `[servidor]` en `config.ini`.
- Opción `[security] trusted_proxies` en `config.ini` para usar la app detrás de un proxy inverso.

### Cambiado
- El contenedor corre sin root: con el UID/GID de quien ejecuta `docker-up.sh` y el grupo del socket de Docker (`DM_UID`, `DM_GID` y `DOCKER_GID`, que los scripts escriben en el `.env`). Además, sistema de archivos de solo lectura, `cap_drop: ALL` y `no-new-privileges`. El servicio de un solo uso `dockermanager-permisos` cede el volumen de datos al usuario nuevo. La primera actualización desde una versión anterior aún arranca como root, porque la hace el `docker-update.sh` viejo; la siguiente ejecución de `docker-up.sh` o `docker-update.sh` lo pasa a no-root.
- La sesión se guarda en `session.json` (solo su HMAC con `SECRET_KEY`) y caduca en el servidor: sobrevive a los reinicios, y el logout y el cambio de contraseña la invalidan aunque se reinicie el contenedor.

### Seguridad
- El bloqueo por intentos fallidos se podía saltar enviando un `X-Forwarded-For` distinto en cada intento. Ahora solo se acepta de los proxies de `trusted_proxies`, y uvicorn ya no reescribe la IP del cliente.
- El login tardaba menos con un usuario inexistente; ahora siempre ejecuta bcrypt.
- Los WebSocket (logs, stats y terminal) comprueban `Origin` (Cross-Site WebSocket Hijacking).
- `config.json` y `session.json` se escriben de forma atómica y con permisos `0600`.
- Subresource Integrity en xterm.js, xterm-addon-fit y Chart.js.
- `X-XSS-Protection: 0`, en lugar del modo `block`, que está obsoleto.
- `dockerManager.py` ya no usa `shell=True`.

### Rendimiento
- Un único cliente de Docker compartido en vez de crear uno por petición.
- El listado de contenedores hace una sola llamada al daemon en lugar de un `inspect` por contenedor. Afecta a contenedores, imágenes, volúmenes y `/contenedores` de Telegram.
- `/api/system/host` ya no bloquea un hilo 300 ms en cada refresco.
- `config.json` se cachea en memoria en lugar de leerse en cada petición.
- Compresión gzip de las respuestas (`app.js`, `style.css`, JSON grandes).

### Corregido
- `install.sh` no copiaba `version.py` y la instalación nativa no arrancaba.
- Crear un contenedor con un puerto no numérico o una política de reinicio desconocida devolvía un 500; ahora devuelve un 400 con el motivo.
- `install.sh` no copiaba `servidor.py`, `telegrama.py`, `avisos.py` ni `ajustes.py`, y la instalación nativa no arrancaba.

## [1.0.0] - 2026-10-06

### Añadido
- Versión de la aplicación (`version.py`), visible en la cabecera y en el modal «Sistema».
- Endpoint público `/api/health` y `HEALTHCHECK` en la imagen.
- `docker-update.sh`: actualización con comprobaciones previas, verificación del arranque y vuelta atrás automática a la imagen anterior.
- Las imágenes se etiquetan por versión (`dockermanager:1.0.0`).
- Contenedores agrupados por stack de Docker Compose o, si no lo hay, por el prefijo del nombre (`PorfolioManager-caddy` → `PorfolioManager`), con inicio, reinicio y parada del grupo completo.
- Imágenes y volúmenes clasificados en el grupo de su contenedor; los que no se usan se asignan por nombre (`porfoliomanager:3.0.0`) y el resto va a «Sin usar». Columna «Usada por».
- Tarjetas de resumen, filtro por estado, estado del healthcheck y grupos plegables.

### Corregido
- Los ficheros estáticos se revalidan siempre (`Cache-Control: no-cache`): tras actualizar ya no se sigue viendo la interfaz antigua.
- HTTP 500 al listar contenedores cuando la imagen de alguno ya no existía.
- Borrar una imagen o volumen en uso ya no se fuerza: Docker lo rechaza y se muestra el motivo.

### Cambiado
- `update.sh` sustituido por `docker-update.sh`.
