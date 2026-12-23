# DockerManager

Necesitas un servidor Linux con Docker y Docker Compose. Tu usuario tiene que estar en el grupo `docker`.

## Instalar

Desde esta carpeta:

```bash
./docker-up.sh
```

Descarga la imagen, crea el `.env` con su clave y arranca. Al terminar enseña la dirección para entrar. La primera vez, la web te pide crear el usuario y la contraseña.

## Configurar

- `config.ini`: puertos y opciones generales.
- `.env`: carpeta de tus proyectos de Compose y de las copias. No lo compartas: lleva la clave de las sesiones.

Aplica los cambios con `./docker-up.sh`.

## Actualizar

```bash
./docker-update.sh
```

Pasa a la última versión publicada. Si no arranca, vuelve a la anterior. Conserva `config.ini`, `.env` y tus datos. El `docker-compose.yml` se sustituye y el que tenías queda en `docker-compose.yml.anterior`.

Para actualizar desde el botón de la web, instala una vez el vigilante:

```bash
sudo ./tools/actualizador/instalar-vigilante.sh
```

Documentación completa: https://github.com/FranciscoFdez05/DockerManager
