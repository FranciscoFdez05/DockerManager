# DockerManager documentation

[Read in Spanish](DOCUMENTACION.md) · [Back to the README](README.en.md)

Full reference for DockerManager: how it is built, how to configure it, its API, and how it is developed and published. To install it and get started, the [README](README.en.md) is enough. The interface is in Spanish, so buttons and menus appear here with their real names.

- [Architecture](#architecture)
- [How each part works](#how-each-part-works)
- [Configuration](#configuration)
- [Stored data](#stored-data)
- [Backups](#backups)
- [Updating](#updating)
- [API reference](#api-reference)
- [Building and development](#building-and-development)
- [Tests](#tests)
- [Publishing a version](#publishing-a-version)

## Architecture

The application is a single Python process that serves the web interface, the API and the WebSockets, and talks to Docker through its socket. Periodic tasks (connections, events, resource usage, new images, scheduled backups and Telegram) run in threads of the same process.

With Docker, `docker-compose.yml` starts three services:

| Container | Role |
|---|---|
| `dockermanager-permisos` | One-shot: hands the data volume over to your user and exits |
| `dockermanager` | The application. It runs without root and publishes no port |
| `dockermanager-caddy` | Caddy proxy. It publishes the HTTP and HTTPS ports and manages the certificates |

`docker-up.sh` writes to `.env` your user (`DM_UID`, `DM_GID`) and the group that owns the socket (`DOCKER_GID`), which the application runs as. Access to the Docker socket is still equivalent to root on the server.

In a native install there is only the application, as a systemd service.

### Technologies

| Layer | Technology |
|---|---|
| Backend | Python 3.12, FastAPI, Uvicorn |
| Docker SDK | `docker` 7.1 |
| Host stats | `psutil` 6.1 |
| Auth | `bcrypt` (cost 12) |
| Real-time | WebSocket (logs, stats, terminal) |
| Terminal | xterm.js 5.3 + FitAddon |
| Charts | Chart.js 4.4 |
| Frontend | HTML + CSS + Vanilla JS |
| Deploy | Docker Compose |

### Folder structure

```
DockerManager/
├── main.py              # FastAPI app: REST API, WebSockets, auth
├── config.py            # config.ini + env var loader
├── config.ini           # Editable configuration
├── .env.example         # .env template
├── requirements.txt
├── requirements-dev.txt # Test dependencies
├── version.py           # Version number
├── Dockerfile
├── docker-compose.yml
├── docker-up.sh         # Startup script (.env + ports + compose up)
├── docker-puertos.sh    # Port resolution shared by docker-up.sh and docker-update.sh
├── docker-imagen.sh     # Downloads the release image, or builds it
├── Caddyfile            # Caddy boot config (plain HTTP); the app loads the real one
├── install.sh           # Native installer (Ubuntu + systemd)
├── docker-update.sh     # Update + health check + auto-rollback
├── actualizacion.py     # Version check + update request for the host watcher
├── eventos.py           # Container event history (starts, crashes, health)
├── seguidorLogs.py      # Live logs of several containers at once
├── copias.py            # Temporary .tar.gz with container folders, for download
├── copiasProgramadas.py # Scheduled backups: when, where and how many are kept
├── almacenCopias.py     # Where they are stored: folder or S3
├── restauracion.py      # Puts a backup back into its containers
├── consumo.py           # CPU and RAM history per container, consumption alerts
├── imagenesNuevas.py    # Checks the registry for newer images
├── limites.py           # Container limits and restart policy
├── proyectosCompose.py  # Compose projects: read, edit, deploy
├── totp.py              # Two-step verification
├── limpieza.py          # Selective cleanup of old unused images and volumes
├── telegrama.py         # Telegram Bot API client, allow-list, alert queue
├── avisos.py            # What gets notified and when; text bot commands
├── menuTelegram.py      # Bot button menu: container state, logs and actions
├── configTelegram.py    # Telegram settings editable from the web (.env > web > config.ini)
├── servidor.py          # Host metrics: CPU, memory, disk, temperatures
├── ajustes.py           # Read-only configuration summary for the Ajustes (settings) screen
├── seguridad.py         # Session, login rate limiting, client IP, WebSocket Origin check
├── tls.py               # HTTPS: Caddy admin API, certificate state, diagnostics
├── conexiones.py        # Reads each container's TCP sockets from /proc
├── procesos.py          # Host processes: CPU, memory and container
├── trafico.py           # Open connections, busiest IPs and network speed
├── estadoContenedor.py  # Finished one-shot containers, uptime and restart count
├── fallos.py            # Failed healthchecks and error lines from container logs
├── ritmos.py            # Rates computed from kernel counters
├── registro.py          # SQLite activity log (connections, requests, actions)
├── auditoria.py         # ASGI middleware that logs every request and WebSocket
├── tareas.py            # Periodic background thread
├── clienteDocker.py     # Shared Docker client
├── tests/               # pytest suite
├── tools/actualizador/  # Host watcher (systemd timer) that runs docker-update.sh
├── tools/release/       # Builds the .tar.gz of each release
├── dockerManager.py     # Console menu with Docker cleanup commands; not used by the web
├── metricas.py          # In-memory performance history; not used by the app
├── .github/workflows/   # CI and publishing
├── README.en.md         # README in English
├── DOCUMENTACION.md     # This documentation, in Spanish
├── DOCUMENTATION.en.md  # This documentation, in English
├── docs/README.es.md    # Link to the Spanish README, for compatibility
├── img/logo.svg         # Project logo
├── assets/preview.png   # README screenshot
└── static/
    ├── index.html
    ├── style.css
    ├── app.js           # Main interface
    ├── inicio.js        # Inicio (home) view
    ├── mapa.js          # Connection map (SVG graph)
    ├── programadas.js   # Scheduled backups and restore
    ├── proyectos.js     # Compose projects
    ├── favicon.svg
    └── manifest.json
```

## How each part works

### Interface

The side menu picks which view fills the main area. Each view has its own URL (`#/contenedores`, `#/servidor`, `#/actividad`...), so reload, back, bookmarks and opening two views in separate tabs all work. On narrow screens the menu folds behind the header button.

- **Inicio** (home) — the view shown after login: overall status, what needs attention, stacks, host usage, top consumers and latest events.
- **Contenedores** (containers) — the main table, with status tabs, search and checkboxes to start, restart or stop several at once. Buttons per row for start/stop/restart/pause, logs, stats, inspect, live activity and terminal.
- **Imágenes / Volúmenes / Redes** (images, volumes, networks) — one view each to list and delete; images can also be pulled.
- **Proyectos** (projects) — edit and deploy your Compose projects.
- **Sistema** (system) — host and Docker daemon info.
- **Servidor** (server) — host status: CPU, memory, disk, temperatures and history chart. Running in the container, CPU, load, memory, disk I/O and temperatures are the host's (`/proc` and `/sys` are not isolated per container). Host network traffic and processes are not shown: in bridge mode the container only sees its own. Temperatures need a hardware sensor exposed in `/sys/class/hwmon`; virtual machines usually have none.
- **Actividad / Conexiones** (activity, connections) — what is happening on the server right now, and the history of who connects to what.
- **Eventos** (events) — history of container starts, stops, crashes (with exit code), out-of-memory kills and health changes. Works without Telegram, and catches up on what happened while the app was down as long as Docker still remembers it.
- **Registros** (logs) — live logs of up to 20 containers, or a whole group, merged by time, with highlighted search, errors only, pause and download. It follows the end until you scroll up, and remembers your selection in the browser. On opening it also brings back each container's errors from the last 24 hours. Errors are detected with the same heuristics as **Ver fallos**.
- **Avisos** (alerts) — log of every alert sent through Telegram: time, severity (critical, error, warning or info), category, text and whether it could not be delivered, with search and filters by category and severity. The severity of log errors is a heuristic based on the level and text of each line. Kept in `registro.db` with the same retention as the rest. Replies to bot commands and buttons are not included.
- **Copias** (backups) — pick the folders worth keeping from each container (volumes, mounted host folders, or any other path you type) and download them to the machine you are browsing from, or schedule them, and restore scheduled ones. See [Backups](#backups).
- **Limpieza** (cleanup) — previews old unused images/volumes before deleting them, and holds the prune button. The default age is `[limpieza] dias_por_defecto` in `config.ini`.
- **Ajustes** (settings) — at the bottom of the side menu. Read-only view of the configuration in force (`config.ini` and `.env`), grouped into *Cuenta y seguridad*, *HTTPS*, *Avisos*, *Actualizaciones* and *Servidor y limpieza*, plus the related actions: change password, Telegram test message, check/run update and open the **Limpieza** view. Values are still changed in `config.ini` / `.env` and applied on restart. The Telegram token is never sent to the browser, not even masked.

### Containers

- List all containers with name, image, status, ports, and live CPU/RAM stats
- Containers grouped by Docker Compose stack, or by name prefix when there is none (`App`, `App-db`, `App-caddy` share a group), with collapsible groups and one-click start/restart/stop for a whole group
- Start, stop, restart, pause, and resume containers
- Healthcheck status, uptime, automatic restart count, and status filter
- One-shot containers that ended successfully (exit code 0 and restart policy `no` or `on-failure`) show as **Finalizado** and do not count as down
- Stopping or pausing a container is not an error: only non-zero exits (other than a requested stop), out-of-memory kills, restart loops, and failed healthchecks raise a warning
- Sort by name, CPU, or RAM within the groups, with CPU/RAM totals for each expanded group
- Create containers via UI: image, name, command, restart policy, ports, environment variables, volumes, and network
- Real-time log streaming with autoscroll, clear, and download as `.log`
- **Ver fallos** button on unhealthy containers: failed healthchecks with their output, plus only the error lines (and tracebacks) from the last 5000 log lines, limited to the last 24 hours unless you pick **Todos**
- Interactive terminal (xterm.js) with automatic `bash`/`sh` detection and dynamic resize
- Live stats modal: CPU%, RAM%, network I/O, and a 60-point rolling chart (Chart.js)
- CPU and RAM history per container in the same modal (last 24 hours, 7 or 30 days), kept in SQLite as 5-minute averages and peaks
- Inspect modal: network interfaces, mounts, environment, restart policy, resource limits
- Change the memory limit, CPU limit and restart policy of a container from the inspect modal, applied at once without recreating it. Redeploying with Compose brings back the values of its file
- **En vivo** window per container, refreshed every 1.5 seconds: CPU, RAM and network speed, processes, open TCP connections, and a log of the processes and connections that appear and end while it is open. The full `docker top` command lines are in the **Comandos** tab. It samples, so anything that starts and ends between two readings may be missed, and containers with `network_mode: host` do not show their own connections. Needs `pid: host`, except for **Comandos**
- Browser notifications when a container transitions out of `running`

### Images

- List images with tag, ID, size, and creation date
- Images and volumes classified by owner (stack or container), with a "Sin usar" (unused) group
- Pull images by tag
- Delete images
- View layer history
- Checks every 12 hours whether the registry has a newer image under the tags in use. It marks the containers and sends a Telegram alert, but never pulls or recreates anything by itself. Images pinned by digest, built locally or in registries that need a login show as not checked

### Compose projects

- **Proyectos** view: lists the Compose projects inside the folder you choose, edits their Compose file and `.env`, creates new ones, and deploys, updates, stops or removes them while showing the output
- Every change is validated with `docker compose config` before it is written, and the previous version is kept in `proyectos-anteriores` in the data directory. Saving does not deploy
- Off until you set `PROYECTOS_DIR`. See [Server folders](#server-folders)
- It looks for folders with `compose.yaml`, `compose.yml`, `docker-compose.yaml` or `docker-compose.yml`, up to three levels below the chosen folder
- **Retirar** (take down) runs `docker compose down` without `--volumes`: it never deletes data
- DockerManager itself appears in the list, but cannot be changed from there

### Volumes and networks

- Summary cards in **Inicio** (home): running containers, stacks, images, volumes, networks
- List, inspect, and delete volumes and networks
- Connect and disconnect containers from networks via the inspect modal

### System and server

- Host stats bar (CPU%, RAM, disk and CPU temperature when available) updated every 4 seconds via `psutil`
- **Servidor** (server) view: live host status refreshed every 3 seconds while open: CPU (total, per core, frequency, load average), RAM and swap, disk usage and read/write speed, temperatures and fans, uptime, plus a CPU / RAM / temperature history chart. Values turn amber or red past their thresholds
- Docker daemon info: version, OS, kernel, architecture, storage driver
- One-click prune: stopped containers, dangling images, unused anonymous volumes and unused networks
- **Limpieza** (cleanup) view: lists images and volumes not used by any container (not even a stopped one) and older than N days (default 30), lets you pick images, volumes or both, and deletes only those

### Connections and audit log

- **Conexiones** (connections) view with four tabs: **Mapa** (interactive graph, see below), **Por contenedor** (which IPs connect to each container), **Por IP** (which containers each IP connects to) and **Panel** (who used DockerManager and what they did)
- **Mapa** (map): the server in the middle with its containers around it and lines between the ones that talk to each other. Click a container to centre it: what it receives is on the left and what it opens on the right, grouped into Internet, LAN and containers. Groups unfold into IPs, and clicking an IP centres it and shows every container it has talked to. The side panel lists ports, dates and samples. The group selector shows a single stack: the server in the middle, one node per container of the group and, hanging from each one, all its incoming (green) and outgoing (blue) connections. Wheel to zoom, drag to move, keyboard accessible
- **Mapa en vivo** (live map): the **En vivo** button swaps the history for the connections open right now, read every 2 seconds, with the Internet and the LAN as nodes. Dots move towards the side that receives the connection, thickness shows how many there are, new ones flash and closing ones fade. The side panel lists connections as they open and close. **Pantalla completa** (full screen) turns it on by itself; press Escape to leave
- Every few seconds (15 by default) the app reads the TCP sockets of each running container (`/proc/<pid>/net/tcp` and `tcp6`) and of the host itself (SSH and other non-container services). Each connection is classified as incoming (to a listening port) or outgoing, and IPs that belong to another container are labelled with its name
- Every request to the panel is logged with its client IP, route, target container and HTTP status, including failed logins and requests rejected for lack of session. Changes (start, stop, delete...), terminals and log streams are also kept one by one with date and duration
- Stored in SQLite (`registro.db` in the data volume), aggregated so the UI polling does not pile up rows. Anything not seen for 30 days is deleted (IPs are personal data), and each table is capped at 200,000 rows. Requests that never reach a known route (no session, 404) are grouped as `/api/*` so made-up URLs cannot create new rows
- Limitations: it is sampling, so a connection shorter than the interval may be missed (closing connections in `TIME_WAIT` are counted, which catches most short requests). Behind a reverse proxy you see the proxy's IP; the bundled Caddy container shows the real client IPs of the panel. Containers with `network_mode: host` appear under the host. TCP only

### Real-time activity

- **Actividad** (activity) view with four tabs, refreshed every 3 seconds: **Resumen**, **Procesos**, **Conexiones** and **Tráfico** (summary, processes, connections, traffic). It can be paused
- Host processes with PID, container, UID, CPU (100% = one core), RAM, threads, state and age, sortable and filterable
- TCP connections open right now, with their state and classified as LAN, Internet or Docker. The history is in the **Conexiones** view
- IPs with the most connections to and from the server, and network speed per container and per interface
- Process arguments never leave the server unless you enable `[actividad] mostrar_argumentos`: they often carry passwords or tokens
- Limitations: it relies on `pid: host` and asks for no further privileges, so bytes are known per container and per interface, not per IP, and each connection is attributed to a container, not to a process. A public IPv6 address from your own LAN is shown as Internet. TCP only

### Telegram alerts

- Every alert starts with its severity: critical, error, warning or info
- Alerts about crashed containers (non-zero exit code), OOM kills, `unhealthy` healthchecks and restart loops
- Security alerts: successful login (with IP), IP lockout, password change and initial setup
- New version published and update result (ok / failed with the script output)
- Critical CPU temperature and disk almost full, with a recovery notice
- Containers over a RAM or CPU threshold for several minutes in a row, with a recovery notice
- New versions of the images in use, and failed scheduled backups
- New errors in the logs of running containers: at most one alert per container every 30 minutes, with the rest summed up in the next one. Detection is heuristic, so expect some false positives
- Button menu: type `Dockers` (or `/dockers`) to list your containers, grouped by Compose project as in the web UI, see their state, read their latest logs and failures (log errors from the last 24 hours, or all of them with **Ver todos**), and start, stop or restart them. Stop and restart ask for confirmation, and container alerts carry the same buttons
- DockerManager and its Caddy cannot be stopped from the bot, only restarted. Containers cannot be deleted from it
- Text commands: `/estado`, `/contenedores`, `/ayuda`. Typing `/` suggests them all, only to authorized users
- Only the user IDs in `TELEGRAM_IDS_PERMITIDOS` receive alerts, get answers or can press buttons, and only in a private chat. Messages from anyone else are dropped without reading their text or replying
- Long polling, no webhook: no extra port is exposed

### Security

- Session cookie: `HttpOnly`, `SameSite=Strict`; the session expires server-side and survives container restarts (only its HMAC is stored in the data volume); logout and password changes invalidate it
- Password hashing: bcrypt (cost 12)
- Optional two-step verification (TOTP) with any authenticator app and 8 single-use recovery codes, enabled in **Ajustes › Cuenta y seguridad**. If you lose both, run `docker exec dockermanager python totp.py desactivar` on the server
- Brute-force protection: 5 failed attempts → 15-minute IP lockout. `X-Forwarded-For` is ignored unless the connection comes from a proxy listed in `trusted_proxies` (IPs, CIDRs or host names; in Docker, the bundled Caddy)
- Optional HTTPS on the LAN, managed from **Ajustes › HTTPS** without restarting anything: the bundled Caddy issues and renews the certificate with its internal CA. The HTTP port always stays plain as a fallback; over HTTPS the session cookie is `Secure`
- Login runs bcrypt even for unknown usernames, so response time does not reveal valid users
- WebSockets (logs, stats, terminal) reject handshakes whose `Origin` does not match the host
- CDN scripts and styles pinned with Subresource Integrity (`integrity`)
- Container runs as a non-root user with a read-only filesystem, `cap_drop: ALL` and `no-new-privileges`
- `pid: host` (for the **Conexiones** and **Actividad** views) lets the app see every host process and its arguments. With the Docker socket mounted it was already root-equivalent, so the added risk is small; remove that line and set `[registro] conexiones = false` if you do not want it. If the Docker daemon uses `userns-remap`, the container will not start with `pid: host`: remove the line
- XSS mitigation: all dynamic content escaped; CSP headers
- Anti-clickjacking: `X-Frame-Options: DENY`
- MIME sniffing prevention: `X-Content-Type-Options: nosniff`
- Timing-safe credential comparison via `secrets.compare_digest()`

## Configuration

Almost everything is set in `config.ini`. The environment variables `DATA_DIR`, `PORT`, `HOST` and `DOCKER_HOST` take priority over the file. In Docker, changes are applied with `docker compose restart dockermanager`, and changes to ports or `.env` with `./docker-up.sh`. In a native install, use `sudo systemctl restart dockergestor`.

### config.ini options

| Section | Key | Default | Description |
|---|---|---|---|
| `server` | `port` | `3080` | Listening port. In Docker, the plain HTTP port published by Caddy |
| `server` | `https_port` | `3443` | HTTPS port published by Caddy (Docker only) |
| `server` | `bind_host` | `0.0.0.0` | Bind address |
| `docker` | `data_dir` | `./data` | Where `config.json` (user + password hash) is stored |
| `docker` | `docker_socket` | `/var/run/docker.sock` | Docker Unix socket |
| `docker` | `contenedores_protegidos` | `dockermanager-caddy` | Containers the web UI will not stop, pause, remove or disconnect (comma-separated) |
| `security` | `session_max_age_days` | `30` | Session lifetime |
| `security` | `bcrypt_cost` | `12` | bcrypt hashing cost |
| `security` | `max_login_attempts` | `5` | Failed logins before lockout |
| `security` | `lockout_minutes` | `15` | Lockout duration |
| `security` | `trusted_proxies` | empty | Comma-separated IPs, CIDRs or host names of reverse proxies whose `X-Forwarded-For` and `X-Forwarded-Proto` are trusted. Host names are re-resolved every 30 s. Docker sets `TRUSTED_PROXIES=caddy` |
| `servidor` | `temperatura_aviso` | `70` | Warning temperature (°C) when the sensor does not publish its own |
| `servidor` | `temperatura_critica` | `85` | Critical temperature (°C) when the sensor does not publish its own |
| `servidor` | `ruta_disco` | `/` | Path whose filesystem the **Servidor** view measures |
| `copias` | `caducidad_minutos` | `60` | Minutes a finished backup stays on the server waiting to be downloaded |
| `copias` | `espacio_libre_minimo_mb` | `1024` | Free disk space a backup must never eat into; it is cancelled if it would |
| `copias` | `carpeta` | empty | Folder for scheduled backups in a native install; empty = inside `data_dir`. In Docker use `COPIAS_DIR` in `.env` |
| `imagenes` | `comprobar` | `true` | Check whether the images in use have a newer version |
| `imagenes` | `horas` | `12` | Hours between checks |
| `consumo` | `historico` | `true` | Keep the CPU and RAM history of each container. Consumption alerts need it |
| `consumo` | `intervalo_segundos` | `60` | Sampling interval |
| `consumo` | `retencion_dias` | `30` | Days kept. `0` = never delete |
| `proyectos` | `directorio` | empty | Compose projects folder in a native install. In Docker use `PROYECTOS_DIR` in `.env` |
| `registro` | `auditoria` | `true` | Log every request to the panel (IP, route, container, status) |
| `registro` | `conexiones` | `true` | Sample the TCP connections of each container and of the host. Needs `pid: host` in `docker-compose.yml` |
| `registro` | `eventos` | `true` | Keep the container event history |
| `registro` | `intervalo_conexiones_segundos` | `15` | Sampling interval |
| `registro` | `retencion_dias` | `30` | Days kept since an entry was last seen. `0` = never delete |
| `registro` | `volcado_segundos` | `10` | How often buffered requests are written to disk |
| `registro` | `max_filas` | `200000` | Row cap per table; the oldest rows are deleted first so a request flood cannot fill the disk. `0` = no cap |
| `actividad` | `mostrar_argumentos` | `false` | Show the full command line of each process. It may contain passwords or tokens |
| `actividad` | `max_conexiones` | `1000` | Maximum open connections sent to the browser. Totals and rankings count them all |
| `telegram` | `notificar` | all | Alert categories: `sistema`, `contenedores`, `seguridad`, `actualizaciones`, `recursos`, `logs`, `copias` |
| `telegram` | `timeout_segundos` | `10` | Timeout of each Telegram API request |
| `telegram` | `intervalo_segundos` | `60` | How often resources, updates and container logs are checked |
| `telegram` | `disco_aviso_pct` | `90` | Disk usage (%) that triggers an alert |
| `telegram` | `reinicios_bucle` | `3` | Crashes of one container that count as a restart loop... |
| `telegram` | `ventana_bucle_minutos` | `10` | ...within this many minutes |
| `telegram` | `consumo_memoria_pct` | `90` | Container RAM (% of its limit, or of the server's RAM if it has none) that triggers an alert. `0` = off |
| `telegram` | `consumo_cpu_pct` | `0` | Container CPU that triggers an alert; 100 is one full core. `0` = off |
| `telegram` | `consumo_minutos` | `5` | Minutes in a row over the threshold before alerting |
| `security` | `session_cookie_name` | `dm_session` | Name of the session cookie. Over HTTPS, `_https` is added |
| `actualizacion` | `comprobar` | `true` | Check whether there is a new version of DockerManager |
| `actualizacion` | `repositorio` | `FranciscoFdez05/DockerManager` | GitHub repository it updates from |
| `actualizacion` | `rama` | `main` | Branch to follow if the repository has no releases |
| `actualizacion` | `timeout_segundos` | `5` | Time limit for each request to GitHub |
| `actualizacion` | `cache_horas` | `6` | Hours the answer is remembered. **Comprobar versiones** (check versions) skips it |
| `actualizacion` | `directorio` | `./data/actualizacion` | Folder shared with the watcher. In Docker, `ACTUALIZACION_DIR` sets it |
| `limpieza` | `dias_por_defecto` | `30` | Minimum age suggested by the **Limpieza** view. `0` = any |
| `limpieza` | `dias_maximos` | `3650` | Highest value the API accepts |
| `cdn` | `jsdelivr` | `https://cdn.jsdelivr.net` | External origin allowed in the Content-Security-Policy |

### .env variables

`docker-up.sh` creates `.env` from `.env.example`.

| Variable | Default | Description |
|---|---|---|
| `SECRET_KEY` | generated | Protects sessions. Without it, every restart closes them; changing it does too |
| `HTTPS_ENABLED` | empty | `false` forces the proxy to HTTP |
| `DM_UID`, `DM_GID`, `DOCKER_GID` | automatic | User and groups of the container. The scripts fill them in |
| `PROYECTOS_DIR` | empty | Compose projects folder |
| `COPIAS_DIR` | empty | Scheduled backups folder |
| `TELEGRAM_BOT_TOKEN` | empty | Bot token |
| `TELEGRAM_IDS_PERMITIDOS` | empty | Authorized user IDs |

Ports are not set here: `docker-up.sh` uses the ones chosen in **Ajustes › HTTPS** or, failing that, those in `config.ini`. They must be between 1024 and 65535.

A native install does not create a `SECRET_KEY`. To keep sessions across restarts, set it with `sudo systemctl edit dockergestor`.

### Server folders

Two folders of the server are chosen in `.env` and applied with `./docker-up.sh`. Both must be absolute paths your user can write to:

| Variable | Description |
|---|---|
| `PROYECTOS_DIR` | Folder with your Compose projects, one subfolder each. Empty = the **Proyectos** view is off |
| `COPIAS_DIR` | Where scheduled backups are stored, ideally another disk or a mounted NAS. Empty = the data volume |

Whoever gets into the panel can read and change those Compose files and their `.env`, passwords included: turn on two-step verification.

### Telegram

Telegram is configured from **Ajustes › Avisos** in the web UI and applied without restarting:

1. Create the bot with [@BotFather](https://t.me/BotFather) (`/newbot`) and paste the token. It is checked against Telegram (`getMe`) before it is saved, and it is never sent back to the browser.
2. Add the user IDs allowed to receive alerts and send commands, separated by commas. Get yours from [@userinfobot](https://t.me/userinfobot). Group IDs (negative) are rejected.
3. Open a private chat with your bot and press **Start**. Telegram does not let a bot write to you first.
4. Use **Enviar prueba** (send test) to check that messages arrive.

The categories and thresholds can be changed from the same screen. If you had already saved your categories from the web, tick `copias` there to be told about failed scheduled backups. Values saved from the web are stored in `telegram-config.json` in the data directory, with `0600` permissions, and take priority over `[telegram]` in `config.ini`. **Borrar configuración guardada** (delete saved configuration) removes that file.

Anyone who gets into an authorized Telegram account can stop your containers: turn on two-step verification there. Logs sent by the bot go through Telegram's servers without end-to-end encryption and may contain secrets. Each action is written to DockerManager's log with the user ID.

If the token or the IDs change, the previously authorized IDs get a notice with the IP that made the change.

Precedence: environment variables > web > `config.ini`. The token and the IDs can also be set in `.env`. In that case they **override** the web, and the UI shows them as locked:

| Variable | Description |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Bot token |
| `TELEGRAM_IDS_PERMITIDOS` | Comma-separated authorized user IDs |

For a native install, set them with `sudo systemctl edit dockergestor` (`[Service]` → `Environment=TELEGRAM_BOT_TOKEN=...`).

What has already been notified (published version, last update result) is stored in `telegram.json` in the data directory, so a restart does not repeat it.

### HTTPS

The stack has its own Caddy in front, and the app reconfigures it on the fly through its admin API (`caddy:2019`, reachable only inside the Compose network). Caddy issues the certificate with its internal CA (`tls internal`) and renews it on its own. The HTTP port (`3080`) always stays plain, also with HTTPS on, so a certificate problem never locks you out. HTTPS runs on its own port (`3443`).

From **Ajustes › HTTPS**:

1. **Emitir** (issue). It covers the address you are using plus the server's LAN IPs. Nothing is switched on yet: the HTTPS port only serves a test page.
2. **Install the CA on each device.** Download it from `/ca.crt` (public, no login needed: it is the public part of the CA; the private key stays in Caddy's volume). Check that the SHA-256 fingerprint shown by the device matches the one in **Ajustes**. On iPhone, also enable it under *Settings → General → About → Certificate Trust Settings*.
3. **Comprobar** (check). The browser opens an encrypted connection to the HTTPS port and reports whether it trusts the certificate.
4. **Activar** (enable). Applied instantly, without restarting anything.

**Diagnóstico** (diagnostics) checks every step from the server, with real TLS handshakes name by name. Ports can be changed from the same screen and are applied by running `./docker-up.sh` (Docker only opens ports when it creates the containers). The state is stored in `tls/estado.json` in the data volume.

| Variable | Description |
|---|---|
| `HTTPS_ENABLED` | `false` forces the proxy to plain HTTP (emergency switch). Apply it with `./docker-up.sh` |

Without Docker (native install) there is no Caddy, and the HTTPS screen is informational only: put your own TLS proxy in front and add it to `trusted_proxies`.

Caddy runs as root inside its container. The official image keeps its CA and config in root-owned `/data` and `/config`, and its binary carries the port-binding capability, which breaks with `cap_drop: ALL`. It does get `no-new-privileges`.

> **Warning:** the HTTP port also goes through Caddy. Stopping or removing `dockermanager-caddy` cuts off access to the web UI until you run `./docker-up.sh` on the server again, so the web UI refuses to stop, pause, remove or disconnect it from its network (it can still be restarted). The list of protected containers is `[docker] contenedores_protegidos` in `config.ini`. Do not use `docker compose down -v`: it deletes Caddy's volume and its CA, and you would have to install a new one on every device. `docker-update.sh` copies the CA to `backups/caddy-pki` (which includes its private key) before each update.

## Stored data

In Docker it is in the `dockermanager-data` volume; in a native install, in `/opt/dockergestor/data`.

| File or folder | Contents |
|---|---|
| `config.json` | User, password hash and two-step verification |
| `session.json` | Session HMAC and its expiry |
| `registro.db` | SQLite with the tables `conexiones`, `peticiones`, `acciones`, `eventos` and `avisos` |
| `consumo.db` | SQLite with the average and peak CPU and RAM of each container, in 5-minute blocks |
| `imagenes.json` | Result of the last image check |
| `telegram-config.json` | Telegram configuration saved from the web |
| `telegram.json` | What has already been notified |
| `copias-programadas.json` | Schedules and S3 connection, including its key |
| `copias-programadas/` | Scheduled backups, if no other folder was chosen |
| `copias-temporales/` | Backup being prepared or ready to download |
| `proyectos-anteriores/` | The last 10 versions of each edited Compose file and `.env` |
| `tls/estado.json` | HTTPS state and chosen ports |

Caddy's certificates are kept separately, in the `dockermanager-caddy-data` volume. The project's `data/actualizacion` folder is the mailbox shared by the application and the watcher:

| File | Written by | Contents |
|---|---|---|
| `solicitada.json` | The application | Update request |
| `progreso.json` | `docker-update.sh` | Current step, total and title |
| `estado.json` | The watcher | `en_marcha` (running), `ok` or `fallo` (failed), with the end of the output |
| `latido` | The watcher | Touched on every pass: shows that it is installed |

## Backups

The **Copias** view builds a temporary `.tar.gz` on the server and the browser downloads it. Each folder is stored as `<container>/<path inside the container>`, keeping owners and permissions.

- Each container is paused while it is read, so a database in use is not copied half-written. The panel itself and protected containers are copied while running.
- The file is not encrypted and may contain passwords. Use the HTTPS port to download it, and keep it somewhere safe.
- The server copy is deleted after an hour. Preparing a new backup replaces the previous one.
- Files downloaded this way are restored by hand, following [Restoring a backup by hand](README.en.md#restoring-a-backup-by-hand).

### Scheduled backups

Tick the folders and press **Programar** to repeat a backup on the days and time you choose. It is stored in `COPIAS_DIR` or in an S3-compatible bucket (AWS, Backblaze B2, Cloudflare R2, MinIO...), keeping the last N. If the server was off at that time, it runs on startup. Failures are sent through Telegram (category `copias`).

**Restaurar** checks the file, stops the containers, saves how they are now in `antes-de-restaurar` (the last 3 are kept), replaces the content of the folders with the backup's and starts the containers again. If writing fails halfway, they are left stopped so they do not run on half-restored data.

Backups are not encrypted, neither in the folder nor in S3. Test a restore before you need one.

- Up to 50 schedules are allowed, each keeping between 1 and 365 backups.
- The time uses the time zone of the browser that created the schedule.
- For S3, press **Configurar S3** (set up S3). The connection is tested before it is saved.

## Updating

```bash
./docker-update.sh
```

The script moves to the latest [release](https://github.com/FranciscoFdez05/DockerManager/releases)
(tag `vX.Y.Z`) and downloads its prebuilt image from `ghcr.io`. If you changed the code, or the image
cannot be downloaded, it builds it on the server instead. A repository without releases (a fork, for
example) follows its branch.

**From the web UI** — click the version badge in the header (`2.0.0`) to open the update
dropdown: installed vs. latest published version (the latest GitHub release), **Comprobar versiones** (check versions)
and **Actualizar ahora** (update now). A dot appears on the badge when a new version is out. Both buttons open the
update window, with both versions and the release notes of every version in between, read from the
`CHANGELOG.md` of that release. The app cannot replace its own container without killing itself mid-update, so the
button only leaves a request; a small **watcher** on the host (a systemd timer that checks
every 30 s) picks it up and runs `docker-update.sh`. Install it once:

```bash
sudo ./tools/actualizador/instalar-vigilante.sh
```

After confirming, the same window shows each step as the server reports it: request picked up,
local checks, download, image, restart and health check, with the time each one took. You
can close it (the update keeps running on the server) and reopen it with **Ver cómo va** (see progress) on the
version badge. When it finishes it offers **Recargar** (reload). If the new version does not start, the script
goes back to the version that was running, and the window shows the failed step, the script output
and **Reintentar**.

> If the download does not finish within 3 minutes (server without network, for example), the update
> stops with an error, the running container is left untouched and the window offers **Reintentar** (retry).

> If you installed the watcher on 1.2.0 or earlier, run the installer once more after updating: the
> systemd unit now launches the script with `sh`, so it no longer depends on its executable bit.

To recreate the containers without changing version:

```bash
docker compose down
./docker-up.sh
```

A native install does not use `docker-update.sh`. Update the clone and run the installer again, which keeps `config.ini`:

```bash
git pull
bash install.sh
sudo systemctl restart dockergestor
```

## API reference

Every `/api` route requires a session, except `/api/health`, `/api/auth/status`, `/api/auth/setup` and `/api/auth/login`. Without a session they answer 401, or 403 if the account has not been created yet. Errors carry the reason in `detail`.

### API: Auth

| Method | Route | Description |
|---|---|---|
| `GET` | `/api/auth/status` | Auth status (`setup_needed`, `authenticated`) |
| `POST` | `/api/auth/setup` | Initial account creation |
| `POST` | `/api/auth/login` | Login (rate-limited: 5 attempts / 15 min). With two-step verification on, add `codigo`; without it the answer is 401 with `requiereCodigo: true` |
| `POST` | `/api/auth/2fa/iniciar` | Start enabling it: `{"password"}` → secret and QR |
| `POST` | `/api/auth/2fa/confirmar` | Enable it: `{"codigo"}` → recovery codes |
| `POST` | `/api/auth/2fa/desactivar` | Disable it: `{"password", "codigo"}` |
| `POST` | `/api/auth/logout` | Logout |
| `POST` | `/api/auth/change-password` | Change password |

### API: Containers

| Method | Route | Description |
|---|---|---|
| `GET` | `/api/containers` | List all (`finalizado: true` on finished one-shot containers, `error_salida` with the exit code on those that failed) |
| `POST` | `/api/containers/create` | Create |
| `POST` | `/api/containers/{id}/start` | Start |
| `POST` | `/api/containers/{id}/stop` | Stop |
| `POST` | `/api/containers/{id}/restart` | Restart |
| `POST` | `/api/containers/{id}/pause` | Pause |
| `POST` | `/api/containers/{id}/unpause` | Unpause |
| `DELETE` | `/api/containers/{id}` | Remove |
| `GET` | `/api/containers/{id}/inspect` | Full inspect |
| `GET` | `/api/containers/{id}/processes` | Process list (top) |
| `GET` | `/api/containers/{id}/actividad` | Processes, open connections and network speed of one container. `activo: false` and `motivo` when the app cannot see the host processes |
| `GET` | `/api/containers/{id}/stats_once` | Snapshot stats, uptime and restart count (CPU and memory are `null` when there is no reading) |
| `GET` | `/api/containers/{id}/logs/download` | Download logs |
| `GET` | `/api/containers/{id}/consumo` | CPU and RAM history (`?horas=N`) |
| `GET` | `/api/containers/{id}/limites` | Limits and restart policy in force |
| `PUT` | `/api/containers/{id}/limites` | Change them: any of `memoriaMb`, `cpus`, `politica`, `reintentos`; `null` removes a limit |
| `GET` | `/api/containers/{id}/fallos` | Failed healthchecks and log errors only; `?horas=24` limits the log errors to the last 24 hours |
| `POST` | `/api/containers/{id}/networks/connect` | Connect to network |
| `POST` | `/api/containers/{id}/networks/disconnect` | Disconnect from network |
| `POST` | `/api/projects/{project}/{op}` | Action on every container of a stack: `start`, `stop` or `restart`. Stopping skips the protected ones |

### API: Images

| Method | Route | Description |
|---|---|---|
| `GET` | `/api/images` | List |
| `DELETE` | `/api/images/{id}` | Remove |
| `POST` | `/api/images/pull` | Pull by tag |
| `GET` | `/api/images/{id}/history` | Layer history |
| `GET` | `/api/imagenes-nuevas` | Images in use with a newer version |
| `POST` | `/api/imagenes-nuevas` | Check now |

### API: Compose projects

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/proyectos` | Projects, and the last operation with its output |
| `POST` | `/api/proyectos` | Create: `{"nombre", "contenido"}` |
| `GET` | `/api/proyectos/ficheros` | Compose file and `.env` of a project (`?proyecto=`) |
| `PUT` | `/api/proyectos/ficheros` | Save one: `{"proyecto", "nombre", "contenido", "huella"}`. 409 if it changed meanwhile |
| `POST` | `/api/proyectos/operacion` | `{"proyecto", "accion": "desplegar"}`, or `actualizar`, `detener`, `retirar` |

### API: Volumes, Networks & System

| Method | Route | Description |
|---|---|---|
| `GET` | `/api/volumes` | List volumes |
| `DELETE` | `/api/volumes/{name}` | Remove volume |
| `GET` | `/api/networks` | List networks |
| `DELETE` | `/api/networks/{id}` | Remove network |
| `GET` | `/api/system/info` | Docker + host info |
| `GET` | `/api/system/host` | CPU / RAM / disk / CPU temperature |
| `GET` | `/api/system/metrics` | Detailed host metrics: CPU per core, load, memory, swap, disk I/O, temperatures, fans, uptime |
| `POST` | `/api/system/prune` | System prune |
| `GET` | `/api/copias` | Backup being prepared or ready (`copia`, `null` if none) |
| `GET` | `/api/copias/carpetas` | Containers and the folders that can be backed up |
| `POST` | `/api/copias` | Prepare one: `{"seleccion": [{"contenedor": "web", "rutas": ["/data"]}], "pausar": true, "configuracion": false}` |
| `GET` | `/api/copias/{id}/descarga` | Download the `.tar.gz` |
| `DELETE` | `/api/copias/{id}` | Cancel it or delete it from the server |
| `GET`, `POST` | `/api/copias/programadas` | List or create scheduled backups |
| `PUT`, `DELETE` | `/api/copias/programadas/{id}` | Change or delete one (stored files are kept) |
| `POST` | `/api/copias/programadas/{id}/ejecutar` | Run it now |
| `GET` | `/api/copias/programadas/{id}/ficheros` | Stored files; add `/{name}` to download one kept in the folder |
| `POST` | `/api/copias/programadas/{id}/restaurar` | Restore: `{"fichero", "contenedores": ["web"]}` |
| `PUT`, `DELETE` | `/api/ajustes/copias-s3` | Save (after testing it) or forget the S3 connection |
| `GET` | `/api/limpieza` | Preview old unused images/volumes (`?dias=N`, default from `config.ini`) |
| `POST` | `/api/limpieza` | Delete them: `{"dias": 30, "tipos": ["imagenes", "volumenes"]}` |
| `GET` | `/api/actualizacion` | Installed / published version and update status (`?refrescar=1` skips the cache) |
| `POST` | `/api/actualizacion` | Request an update from the host watcher |
| `GET` | `/api/health` | Public. 200 if the app can talk to Docker, 503 if not. Includes the version |
| `GET` | `/api/ajustes` | Configuration in force. It never includes the Telegram token |
| `PUT`, `DELETE` | `/api/ajustes/telegram` | Save or delete the Telegram configuration. Fields: `token`, `ids`, `categorias` and the thresholds |
| `POST` | `/api/ajustes/telegram/prueba` | Send a test message. 409 if Telegram is not active |

### API: Connections and audit log

| Method | Route | Description |
|---|---|---|
| `GET` | `/api/conexiones` | Connections seen per container (`?contenedor=`, `?ip=`, `?direccion=entrante\|saliente`, `?limite=`). `activo`/`motivo` explain whether sampling is running. Each row includes `ambito` (`lan`, `internet` or `docker`). |
| `GET` | `/api/eventos` | Container events, newest first (`?contenedor=`, `?limite=`) |
| `GET` | `/api/avisos` | Alerts sent through Telegram, newest first (`?limite=`) |
| `GET` | `/api/auditoria` | Requests to the panel, aggregated (`peticiones`), and individual actions (`acciones`). Filters: `?ip=`, `?contenedor=`, `?limite=` |

### API: Activity

| Method | Route | Description |
|---|---|---|
| `GET` | `/api/actividad/procesos` | Host processes (`procesos`) and usage added up per container (`grupos`). `cpu` is `null` on the first reading |
| `GET` | `/api/actividad/red` | Open connections, IPs with the most connections (`entrantes`, `salientes`) and network speed per container and interface |

Both return `activo: false` and `motivo` when the app cannot see the host processes.

### API: HTTPS

| Method | Route | Description |
|---|---|---|
| `GET` | `/ca.crt` | Caddy's root CA certificate (public, no session) |
| `GET` | `/api/ajustes/https` | HTTPS state, ports, CA fingerprint |
| `POST` | `/api/ajustes/https/emitir` | Issue (or re-issue) the certificate |
| `POST` | `/api/ajustes/https/comprobar` | Bring up the test page so the browser can check the device |
| `POST` | `/api/ajustes/https/activar` | Enable HTTPS |
| `POST` | `/api/ajustes/https/desactivar` | Disable HTTPS (the CA is kept) |
| `PUT` | `/api/ajustes/https/puertos` | Choose ports: `{"puertoHttp": 3080, "puertoHttps": 3443}` |
| `GET` | `/api/ajustes/https/diagnostico` | Step-by-step check with real TLS handshakes |

### API: WebSockets

| Route | Description |
|---|---|
| `WS /ws/containers/{id}/logs` | Real-time log stream |
| `WS /ws/registros?contenedores=a,b` | Live logs of several containers, in JSON batches |
| `WS /ws/containers/{id}/stats` | CPU / RAM / network stats (~1 s interval) |
| `WS /ws/containers/{id}/exec` | Interactive shell |

WebSockets without a valid session, or opened from another origin, are closed with code 4001.

## Building and development

The interface is HTML, CSS and JavaScript with no build step. The Docker image is based on `python:3.12-slim` and includes Docker Compose and Buildx for the **Proyectos** view.

To build the image with your code and start it:

```bash
DM_CONSTRUIR=1 ./docker-up.sh
```

To run the application without a container, on Linux:

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt
python main.py
```

It listens on port `3080` and stores its data in `./data`. In this mode the HTTPS screen is informational only.

A new Python module has to be added to the lists in `Dockerfile` and `install.sh`; a test checks it.

`dockerManager.py` is a separate utility: a console menu to view, stop and delete containers, images, volumes and networks. Its cleanup options affect all of Docker.

```bash
python3 dockerManager.py
```

## Tests

```bash
python -m pytest -q
```

They do not need Docker. The ones for the update scripts run `docker-update.sh` and the watcher with fake `docker`, `git` and `curl` commands in a temporary folder; without an `sh` shell they are skipped.

On every push to `main` and every Pull Request, `.github/workflows/ci.yml` runs two jobs:

- **tests:** runs the test suite with Python 3.12.
- **imagen:** builds the image, starts it with `docker-up.sh` and checks that it responds through Caddy with the version in the code, that it holds no secrets or data, and that the installation package is valid.

## Publishing a version

1. Set the new number in `version.py` and in the badge of `README.md`, `README.en.md` and `docs/README.es.md`, and add its `## [X.Y.Z] - date` section to `CHANGELOG.md`.
2. Push to `main` and wait for **CI** to go green in **Actions**.
3. Push the tag, with the `v` in front:

```bash
git tag v2.0.1
git push origin v2.0.1
```

`.github/workflows/release.yml` runs the tests, starts the image, pushes it to `ghcr.io` for amd64 and arm64 and, last, creates the release as a **draft** with the changelog notes, the `.tar.gz` and its `SHA256SUMS`. Servers do not see drafts.

4. Check the draft and publish it from the website, or with:

```bash
gh release edit v2.0.1 --draft=false --latest
```

You can also start from the website by creating a **pre-release** with that new tag: the workflow completes it and leaves it as a draft. It never touches a release that is already published.

If it fails, there is no release and servers do not update. For a one-off failure, use **Re-run failed jobs**. If you had to change code, the tag must move to the new commit; do that only if the version was never published.

The first time only, check that the package is public (your GitHub profile → **Packages** → `dockermanager` → **Package settings** → **Change visibility**). While it is private, servers cannot download the image and build it themselves.
