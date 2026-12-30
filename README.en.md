<p align="center">
	<a href="README.md"><img src="https://img.shields.io/badge/Espa%C3%B1ol-30363D?style=for-the-badge" alt="Leer en español" /></a>
	<a href="README.en.md"><img src="https://img.shields.io/badge/English-238636?style=for-the-badge" alt="English (current language)" /></a>
</p>

<p align="center">
	<img src="img/logo.svg" alt="DockerManager logo" width="140" />
</p>

<h1 align="center">DockerManager</h1>

<p align="center">
	<a href="https://github.com/FranciscoFdez05/DockerManager/releases/latest"><img src="https://img.shields.io/badge/version-2.0.0-3DDC97" alt="Version 2.0.0" /></a>
	<a href="https://github.com/FranciscoFdez05/DockerManager/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/FranciscoFdez05/DockerManager/ci.yml?branch=main&label=CI&logo=github" alt="CI status" /></a>
	<a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT license" /></a>
</p>

<p align="center">
	<img src="https://img.shields.io/badge/Linux-compatible-E95420" alt="Compatible with Linux" />
	<img src="https://img.shields.io/badge/architecture-x64%20%7C%20ARM64-6E7681" alt="x64 and ARM64 architectures" />
	<img src="https://img.shields.io/badge/Python-3.12-3776AB" alt="Python 3.12" />
	<img src="https://img.shields.io/badge/FastAPI-0.115-009688" alt="FastAPI 0.115" />
	<img src="https://img.shields.io/badge/Docker-Compose-2496ED" alt="Docker Compose" />
</p>

DockerManager is a self-hosted web interface for managing the Docker containers on a Linux server from your browser. It is for people who run their own server and want to see what is going on, take action and get alerts without opening a terminal. It uses FastAPI and JavaScript with no frameworks.

> [!NOTE]
> DockerManager is an independent project. It is not an official Docker product and is not endorsed by that company.

<p align="center">
	<img src="assets/preview.png" alt="DockerManager main window" width="840" />
</p>

## ✨ Features ✨

| Area | What it does |
|---|---|
| Containers | Create, start, stop, restart, pause and remove them, one at a time, several at once or by Compose group |
| Troubleshooting | Live logs, terminal, stats, CPU and RAM history, and **Ver fallos** (view failures): failed health checks and log errors |
| Limits | Changes memory, CPU and restart policy without recreating the container |
| Images, volumes and networks | List them, pull images, delete them and see which container each resource belongs to |
| New versions | Checks every 12 hours for newer images. It tells you, but never pulls or recreates anything |
| Compose projects | Edit the Compose file and `.env`, deploy, update, stop and take down |
| Server | Live CPU, RAM, disk, temperatures and fans, with a history chart |
| Activity and connections | Processes, traffic and a live map of what connects to what |
| Logs and events | Logs from up to 20 containers at once, and a history of starts, stops and crashes |
| Backups | Container folders in a `.tar.gz`, on demand or scheduled to a folder or S3, with restore |
| Telegram alerts | Crashes, log errors, resource usage, disk, temperature, logins and new versions. The bot can also start, stop and restart containers |
| Security | Two-step verification, HTTPS on the local network, lockout after failed logins and a record of who did what |
| Updates | From the web or with a script, rolling back automatically if the new version does not start |

The interface is in Spanish. It can be installed as an app from Chrome, Edge or Safari.

## 🖥 Requirements

**To use it with Docker (recommended)**

- An x64 or ARM64 Linux server with Docker Engine and the Compose plugin (`docker compose`).
- Access to the Docker socket (`/var/run/docker.sock`): your user must belong to the `docker` group.
- A POSIX shell (`sh`) with `awk`, and either `openssl` or `/dev/urandom`.
- `git`, if you install by cloning the repository.
- Two free TCP ports: `3080` (HTTP) and `3443` (HTTPS). Both can be changed.
- `systemd`, only if you want to update from the web.

**To install it without Docker Compose**

- Ubuntu with systemd, and Docker installed. The installer adds Python 3 and `python3-venv` if they are missing. The tested version is Python 3.12.

**To develop it**

- Python 3.12 and the dependencies in `requirements-dev.txt`. The interface needs no build step.

The browser needs access to `cdn.jsdelivr.net`, which serves the terminal (xterm.js) and the charts (Chart.js).

## 📦 Installation guide ⚙

### With Docker, without cloning the repository

1. Download `dockermanager-docker-X.Y.Z.tar.gz` from the [latest release](https://github.com/FranciscoFdez05/DockerManager/releases/latest) to the server.
2. Extract it and start:

   ```bash
   tar -xzf dockermanager-docker-*.tar.gz
   cd dockermanager
   ./docker-up.sh
   ```

3. Open the address shown when it finishes.

The package only holds the Compose file, the configuration and the scripts. The application is downloaded from `ghcr.io`.

### With Docker, cloning the repository

```bash
git clone https://github.com/FranciscoFdez05/DockerManager.git
cd DockerManager
./docker-up.sh
```

`docker-up.sh` creates the `.env` with a random key, picks the ports and starts the application together with its Caddy proxy. It downloads the published image or, if you changed the code or the download fails, builds it on the server.

### Build the image from source

In a clone of the repository:

```bash
DM_CONSTRUIR=1 ./docker-up.sh
```

### Native install (Ubuntu and systemd)

In a clone of the repository:

```bash
bash install.sh
```

It installs the application in `/opt/dockergestor` and registers the `dockergestor` service. Caddy is not included: to use HTTPS, put your own proxy in front and add it to `trusted_proxies`.

### Updating

```bash
./docker-update.sh
```

It moves to the latest published version and checks that it responds. If it does not start, it goes back to the previous one. `config.ini`, `.env` and your data are kept.

To update from the web, install the watcher on the server once:

```bash
sudo ./tools/actualizador/instalar-vigilante.sh
```

Then click the version in the header and **Actualizar ahora** (update now).

## 📋 User guide 🕹

### Getting started

1. Open `http://SERVER_IP:3080` from a computer on the same network.
2. Create the administrator account. The password must be at least 8 characters long.
3. Turn on two-step verification in **Ajustes › Cuenta y seguridad** (Settings › Account and security) and keep the recovery codes.
4. Turn on HTTPS in **Ajustes › HTTPS**: **Emitir** (issue), install the certificate on each device, **Comprobar** (check) and **Activar** (enable).
5. If you want alerts, set up the bot in **Ajustes › Avisos** (Settings › Alerts).

### Views

| View | What it is for |
|---|---|
| **Inicio** (home) | Overall status, what needs attention and what uses the most |
| **Contenedores** (containers) | Main table, with status filters, search and multiple selection |
| **Imágenes**, **Volúmenes** and **Redes** (images, volumes, networks) | List and delete. Images can also be pulled |
| **Proyectos** (projects) | Edit and deploy Compose projects |
| **Servidor** and **Sistema** (server, system) | Machine status and Docker details |
| **Actividad** (activity) | Processes, connections and traffic right now |
| **Eventos** (events) | Starts, stops, crashes and health changes |
| **Registros** (logs) | Live logs from several containers, merged by time |
| **Avisos** (alerts) | Everything sent through Telegram, with its severity |
| **Conexiones** (connections) | Map and history of who connects to each container and to the panel |
| **Copias** (backups) | Download, schedule and restore folder backups |
| **Limpieza** (cleanup) | Delete old unused images and volumes after reviewing the list |

### Main settings

They are changed in `config.ini` and applied with `docker compose restart dockermanager`. Ports and `.env` are applied with `./docker-up.sh`.

| Where | Setting | Default | What it controls |
|---|---|---|---|
| `config.ini` | `[server] port` | `3080` | HTTP port. Also in **Ajustes › HTTPS** |
| `config.ini` | `[server] https_port` | `3443` | HTTPS port. Also in **Ajustes › HTTPS** |
| `config.ini` | `[security] max_login_attempts` | `5` | Failed attempts before the IP is locked out |
| `config.ini` | `[security] lockout_minutes` | `15` | Lockout minutes |
| `config.ini` | `[registro] retencion_dias` | `30` | Days that connections, actions, events and alerts are kept |
| `config.ini` | `[consumo] retencion_dias` | `30` | Days of CPU and RAM history |
| `config.ini` | `[imagenes] horas` | `12` | Hours between checks for new images |
| `config.ini` | `[limpieza] dias_por_defecto` | `30` | Minimum age suggested by **Limpieza** |
| `.env` | `PROYECTOS_DIR` | empty | Folder with your Compose projects. When empty, the **Proyectos** view is off |
| `.env` | `COPIAS_DIR` | empty | Folder for scheduled backups. When empty, they go to the data volume |

The full list is in the [documentation](DOCUMENTATION.en.md#configuration).

### Restoring a backup by hand

Scheduled backups are restored with **Restaurar** (restore). Downloaded ones, and those of protected containers or DockerManager itself, are restored by hand. For example, to put `/data` back into the `web` container, from the folder that holds the file:

```bash
docker stop web
docker run --rm --volumes-from web -v "$PWD":/copia:ro debian:12-slim \
  tar -xzpf /copia/copia-web-20261216-105731.tar.gz --numeric-owner -C / --strip-components=1 web/data
docker start web
```

It overwrites files with the same name and does not delete files newer than the backup.

### Limitations

- Access to the Docker socket is equivalent to being root on the server. Protect the account and do not expose the panel to the Internet without HTTPS.
- There is a single administrator account.
- Backups are not encrypted and may contain passwords.
- Connections and activity are sampled, and TCP only: anything shorter than the interval may be missed. They need `pid: host` in `docker-compose.yml`.
- Error detection in logs is approximate and can be wrong.
- Images that are local, pinned by digest or in registries that require a password are not checked.

### Common problems

| Problem | Solution |
|---|---|
| Another computer cannot connect | Open the ports: `sudo ufw allow 3080/tcp && sudo ufw allow 3443/tcp` |
| The web stops responding after stopping `dockermanager-caddy` | Run `./docker-up.sh`: all access goes through that container |
| HTTPS fails | Use the HTTP port, which stays on, and run **Diagnóstico** (diagnostics) in **Ajustes › HTTPS** |
| You lost your phone and the recovery codes | `docker exec dockermanager python totp.py desactivar` |
| The container does not start with `userns-remap` | Remove `pid: host` from `docker-compose.yml` and set `[registro] conexiones = false` |
| `docker-update.sh` reports local changes | `git stash && ./docker-update.sh && git stash pop` |
| Telegram messages do not arrive | Open a private chat with the bot, press **Start** and use **Enviar prueba** (send test) |

> [!WARNING]
> Do not use `docker compose down -v`: it deletes DockerManager's data and its certificate, which would have to be installed again on every device.

### Documentation

- [Full documentation](DOCUMENTATION.en.md)
- [Changelog](CHANGELOG.md)

## 🤝 Contributing 🤝

1. Fork the repository and create a branch: `git checkout -b feature/my-feature`.
2. Keep the project's style: JavaScript with no frameworks and no new runtime dependencies.
3. Run the tests in a virtual environment:

   ```bash
   python3 -m venv .venv
   . .venv/bin/activate
   pip install -r requirements-dev.txt
   python -m pytest -q
   ```

4. Try the application with `./docker-up.sh`.
5. Open a Pull Request that explains the change.

CI runs the tests again, builds the image and checks that it starts. For bugs or ideas, open an [issue](https://github.com/FranciscoFdez05/DockerManager/issues).

A version is published by pushing its `vX.Y.Z` tag: GitHub Actions builds the image and leaves the release as a draft for review. The steps are in [Publishing a version](DOCUMENTATION.en.md#publishing-a-version).

## 📜 License

DockerManager is distributed under the [MIT license](LICENSE).

It uses third-party components with their own licenses:

| License | Components |
|---|---|
| MIT | FastAPI, xterm.js, xterm-addon-fit, Chart.js |
| BSD | Uvicorn, websockets, psutil, Segno |
| Apache 2.0 | Docker SDK for Python, bcrypt, tzdata, Caddy, Docker Compose, Buildx |

Docker is a trademark of Docker, Inc. All other trademarks belong to their owners.

---

<p align="center">Developed with ❤ by <a href="https://github.com/FranciscoFdez05">Francisco</a></p>
