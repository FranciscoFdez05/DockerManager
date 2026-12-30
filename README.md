<p align="center">
	<a href="README.md"><img src="https://img.shields.io/badge/Espa%C3%B1ol-238636?style=for-the-badge" alt="Español (idioma actual)" /></a>
	<a href="README.en.md"><img src="https://img.shields.io/badge/English-30363D?style=for-the-badge" alt="Read in English" /></a>
</p>

<p align="center">
	<img src="img/logo.svg" alt="Logo de DockerManager" width="140" />
</p>

<h1 align="center">DockerManager</h1>

<p align="center">
	<a href="https://github.com/FranciscoFdez05/DockerManager/releases/latest"><img src="https://img.shields.io/badge/versi%C3%B3n-2.0.0-3DDC97" alt="Versión 2.0.0" /></a>
	<a href="https://github.com/FranciscoFdez05/DockerManager/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/FranciscoFdez05/DockerManager/ci.yml?branch=main&label=CI&logo=github" alt="Estado del CI" /></a>
	<a href="LICENSE"><img src="https://img.shields.io/badge/licencia-MIT-blue" alt="Licencia MIT" /></a>
</p>

<p align="center">
	<img src="https://img.shields.io/badge/Linux-compatible-E95420" alt="Compatible con Linux" />
	<img src="https://img.shields.io/badge/arquitectura-x64%20%7C%20ARM64-6E7681" alt="Arquitecturas x64 y ARM64" />
	<img src="https://img.shields.io/badge/Python-3.12-3776AB" alt="Python 3.12" />
	<img src="https://img.shields.io/badge/FastAPI-0.115-009688" alt="FastAPI 0.115" />
	<img src="https://img.shields.io/badge/Docker-Compose-2496ED" alt="Docker Compose" />
</p>

DockerManager es una interfaz web autoalojada para gestionar los contenedores de Docker de un servidor Linux desde el navegador. Está pensada para quien administra su propio servidor y quiere ver qué pasa en él, actuar y recibir avisos sin abrir una terminal. Usa FastAPI y JavaScript sin frameworks.

> [!NOTE]
> DockerManager es un proyecto independiente. No es un producto oficial de Docker ni está respaldado por esa empresa.

<p align="center">
	<img src="assets/preview.png" alt="Ventana principal de DockerManager" width="840" />
</p>

## ✨ Características ✨

| Área | Qué hace |
|---|---|
| Contenedores | Crear, iniciar, detener, reiniciar, pausar y eliminar, de uno en uno, varios a la vez o por grupos de Compose |
| Diagnóstico | Logs en vivo, terminal, estadísticas, histórico de CPU y RAM, y **Ver fallos**: comprobaciones de salud fallidas y errores de los logs |
| Límites | Cambia la memoria, la CPU y la política de reinicio sin recrear el contenedor |
| Imágenes, volúmenes y redes | Listar, descargar imágenes, eliminar y ver a qué contenedor pertenece cada recurso |
| Versiones nuevas | Comprueba cada 12 horas si hay una imagen más reciente. Avisa, pero nunca descarga ni recrea nada |
| Proyectos de Compose | Editar el fichero de Compose y el `.env`, desplegar, actualizar, detener y retirar |
| Servidor | CPU, RAM, disco, temperaturas y ventiladores en vivo, con gráfica histórica |
| Actividad y conexiones | Procesos, tráfico y un mapa en vivo de qué se conecta con qué |
| Registros y eventos | Logs de hasta 20 contenedores a la vez, e historial de arranques, paradas y caídas |
| Copias | Carpetas de los contenedores en un `.tar.gz`, a mano o programadas en una carpeta o en S3, con restauración |
| Avisos por Telegram | Caídas, errores en los logs, consumo, disco, temperatura, accesos y versiones nuevas. El bot también inicia, detiene y reinicia contenedores |
| Seguridad | Verificación en dos pasos, HTTPS en la red local, bloqueo por intentos fallidos y registro de quién hace qué |
| Actualización | Desde la web o con un script, con vuelta atrás automática si la versión nueva no arranca |

La interfaz está en español. Se puede instalar como aplicación desde Chrome, Edge o Safari.

## 🖥 Requisitos

**Para usarlo con Docker (recomendado)**

- Un servidor Linux x64 o ARM64 con Docker Engine y el plugin Compose (`docker compose`).
- Acceso al socket de Docker (`/var/run/docker.sock`): tu usuario debe pertenecer al grupo `docker`.
- Un shell POSIX (`sh`) con `awk`, y `openssl` o `/dev/urandom`.
- `git`, si instalas clonando el repositorio.
- Dos puertos TCP libres: `3080` (HTTP) y `3443` (HTTPS), que se pueden cambiar.
- `systemd`, solo si quieres actualizar desde la web.

**Para instalarlo sin Docker Compose**

- Ubuntu con systemd y Docker instalado. El instalador añade Python 3 y `python3-venv` si faltan. La versión probada es Python 3.12.

**Para desarrollarlo**

- Python 3.12 y las dependencias de `requirements-dev.txt`. No hay que compilar la interfaz.

El navegador necesita acceso a `cdn.jsdelivr.net`, de donde se cargan la terminal (xterm.js) y las gráficas (Chart.js).

## 📦 Guía de instalación ⚙

### Con Docker, sin clonar el repositorio

1. Descarga `dockermanager-docker-X.Y.Z.tar.gz` de la [última versión](https://github.com/FranciscoFdez05/DockerManager/releases/latest) en el servidor.
2. Descomprímelo y arranca:

   ```bash
   tar -xzf dockermanager-docker-*.tar.gz
   cd dockermanager
   ./docker-up.sh
   ```

3. Abre la dirección que aparece al terminar.

El paquete solo lleva el fichero de Compose, la configuración y los scripts. La aplicación se descarga de `ghcr.io`.

### Con Docker, clonando el repositorio

```bash
git clone https://github.com/FranciscoFdez05/DockerManager.git
cd DockerManager
./docker-up.sh
```

`docker-up.sh` crea el `.env` con una clave aleatoria, elige los puertos y levanta la aplicación junto a su proxy Caddy. Descarga la imagen publicada y, si has cambiado el código o no puede descargarla, la construye en el servidor.

### Compilar la imagen desde el código

En un clon del repositorio:

```bash
DM_CONSTRUIR=1 ./docker-up.sh
```

### Instalación nativa (Ubuntu y systemd)

En un clon del repositorio:

```bash
bash install.sh
```

Instala la aplicación en `/opt/dockergestor` y registra el servicio `dockergestor`. No incluye Caddy: para usar HTTPS, pon delante tu propio proxy y añádelo a `trusted_proxies`.

### Actualizar

```bash
./docker-update.sh
```

Pasa a la última versión publicada y comprueba que responde. Si no arranca, vuelve a la anterior. Conserva `config.ini`, `.env` y tus datos.

Para actualizar desde la web, instala una vez el vigilante en el servidor:

```bash
sudo ./tools/actualizador/instalar-vigilante.sh
```

Después, pulsa la versión de la cabecera y **Actualizar ahora**.

## 📋 Guía de uso 🕹

### Primeros pasos

1. Abre `http://IP_DEL_SERVIDOR:3080` desde un equipo de la misma red.
2. Crea la cuenta de administrador. La contraseña debe tener al menos 8 caracteres.
3. Activa la verificación en dos pasos en **Ajustes › Cuenta y seguridad** y guarda los códigos de recuperación.
4. Activa el HTTPS en **Ajustes › HTTPS**: **Emitir**, instalar el certificado en cada aparato, **Comprobar** y **Activar**.
5. Si quieres avisos, configura el bot en **Ajustes › Avisos**.

### Vistas

| Vista | Para qué sirve |
|---|---|
| **Inicio** | Estado general, lo que requiere atención y lo que más consume |
| **Contenedores** | Tabla principal, con filtros por estado, búsqueda y selección múltiple |
| **Imágenes**, **Volúmenes** y **Redes** | Listar y eliminar. Las imágenes también se descargan |
| **Proyectos** | Editar y desplegar proyectos de Compose |
| **Servidor** y **Sistema** | Estado del equipo y datos de Docker |
| **Actividad** | Procesos, conexiones y tráfico de ahora mismo |
| **Eventos** | Arranques, paradas, caídas y cambios de salud |
| **Registros** | Logs en vivo de varios contenedores, mezclados por hora |
| **Avisos** | Todo lo enviado por Telegram, con su criticidad |
| **Conexiones** | Mapa e historial de quién se conecta a cada contenedor y al panel |
| **Copias** | Descargar, programar y restaurar copias de carpetas |
| **Limpieza** | Borrar imágenes y volúmenes viejos sin usar, tras revisar la lista |

### Ajustes principales

Se cambian en `config.ini` y se aplican con `docker compose restart dockermanager`. Los puertos y el `.env` se aplican con `./docker-up.sh`.

| Dónde | Ajuste | Por defecto | Qué controla |
|---|---|---|---|
| `config.ini` | `[server] port` | `3080` | Puerto HTTP. También en **Ajustes › HTTPS** |
| `config.ini` | `[server] https_port` | `3443` | Puerto HTTPS. También en **Ajustes › HTTPS** |
| `config.ini` | `[security] max_login_attempts` | `5` | Intentos fallidos antes de bloquear la IP |
| `config.ini` | `[security] lockout_minutes` | `15` | Minutos de bloqueo |
| `config.ini` | `[registro] retencion_dias` | `30` | Días que se guardan conexiones, acciones, eventos y avisos |
| `config.ini` | `[consumo] retencion_dias` | `30` | Días de histórico de CPU y RAM |
| `config.ini` | `[imagenes] horas` | `12` | Horas entre comprobaciones de imágenes nuevas |
| `config.ini` | `[limpieza] dias_por_defecto` | `30` | Antigüedad mínima que propone **Limpieza** |
| `.env` | `PROYECTOS_DIR` | vacío | Carpeta con tus proyectos de Compose. Vacía, la vista **Proyectos** queda desactivada |
| `.env` | `COPIAS_DIR` | vacío | Carpeta de las copias programadas. Vacía, van al volumen de datos |

La lista completa está en la [documentación](DOCUMENTACION.md#configuración).

### Restaurar una copia a mano

Las copias programadas se restauran con **Restaurar**. Las descargadas, y las de contenedores protegidos o del propio DockerManager, se restauran a mano. Por ejemplo, para devolver `/data` al contenedor `web`, desde la carpeta donde esté el fichero:

```bash
docker stop web
docker run --rm --volumes-from web -v "$PWD":/copia:ro debian:12-slim \
  tar -xzpf /copia/copia-web-20261216-105731.tar.gz --numeric-owner -C / --strip-components=1 web/data
docker start web
```

Sobrescribe los ficheros con el mismo nombre y no borra los posteriores a la copia.

### Limitaciones

- El acceso al socket de Docker equivale a ser root en el servidor. Protege la cuenta y no publiques el panel en Internet sin HTTPS.
- Hay una sola cuenta de administrador.
- Las copias no van cifradas y pueden llevar contraseñas.
- Las conexiones y la actividad son un muestreo solo de TCP: lo que dura menos que el intervalo puede no verse. Necesitan `pid: host` en `docker-compose.yml`.
- La detección de errores en los logs es aproximada y puede equivocarse.
- Las imágenes locales, fijadas por digest o de registros con contraseña no se comprueban.

### Problemas frecuentes

| Problema | Solución |
|---|---|
| Otro equipo no conecta | Abre los puertos: `sudo ufw allow 3080/tcp && sudo ufw allow 3443/tcp` |
| La web no responde tras parar `dockermanager-caddy` | Ejecuta `./docker-up.sh`: todo el acceso pasa por ese contenedor |
| El HTTPS falla | Entra por el puerto HTTP, que sigue activo, y usa **Diagnóstico** en **Ajustes › HTTPS** |
| Has perdido el móvil y los códigos de recuperación | `docker exec dockermanager python totp.py desactivar` |
| El contenedor no arranca con `userns-remap` | Quita `pid: host` de `docker-compose.yml` y pon `[registro] conexiones = false` |
| `docker-update.sh` avisa de cambios locales | `git stash && ./docker-update.sh && git stash pop` |
| No llegan mensajes de Telegram | Abre un chat privado con el bot, pulsa **Iniciar** y usa **Enviar prueba** |

> [!WARNING]
> No uses `docker compose down -v`: borra los datos de DockerManager y su certificado, que habría que volver a instalar en todos los aparatos.

### Documentación

- [Documentación completa](DOCUMENTACION.md)
- [Historial de cambios](CHANGELOG.md)

## 🤝 Contribuciones 🤝

1. Haz un fork y crea una rama: `git checkout -b feature/mi-mejora`.
2. Mantén el estilo del proyecto: JavaScript sin frameworks y sin dependencias nuevas de ejecución.
3. Pasa las pruebas en un entorno virtual:

   ```bash
   python3 -m venv .venv
   . .venv/bin/activate
   pip install -r requirements-dev.txt
   python -m pytest -q
   ```

4. Prueba la aplicación con `./docker-up.sh`.
5. Abre un Pull Request que explique el cambio.

El CI repite las pruebas, construye la imagen y comprueba que arranca. Para errores o ideas, abre un [issue](https://github.com/FranciscoFdez05/DockerManager/issues).

Una versión se publica subiendo su etiqueta `vX.Y.Z`: GitHub Actions crea la imagen y deja la release en borrador para revisarla. Los pasos están en [Publicar una versión](DOCUMENTACION.md#publicar-una-versión).

## 📜 Licencia

DockerManager se distribuye bajo la [licencia MIT](LICENSE).

Usa componentes de terceros con sus propias licencias:

| Licencia | Componentes |
|---|---|
| MIT | FastAPI, xterm.js, xterm-addon-fit, Chart.js |
| BSD | Uvicorn, websockets, psutil, Segno |
| Apache 2.0 | Docker SDK para Python, bcrypt, tzdata, Caddy, Docker Compose, Buildx |

Docker es una marca de Docker, Inc. Las demás marcas pertenecen a sus propietarios.

---

<p align="center">Developed with ❤ by <a href="https://github.com/FranciscoFdez05">Francisco</a></p>
