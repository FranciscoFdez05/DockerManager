"""Comprueba si hay una versión nueva publicada de las imágenes que usan los contenedores.

Se compara el digest de la imagen con la que corre cada contenedor con el que
publica ahora el registro para la misma etiqueta. La consulta la hace el daemon
de Docker (``GET /distribution/{imagen}/json``): no descarga nada y vale para
cualquier registro al que el servidor llegue.

Solo avisa. Actualizar un contenedor es recrearlo, y eso lo decide el
administrador (con Compose, desde la vista «Proyectos»).

No se pueden comprobar las imágenes construidas en el propio servidor, las
fijadas por digest (nunca cambian) ni las de registros con contraseña.
"""

import logging
import os
import re
import threading
import time
from typing import Any, Callable

import docker.errors

import avisos
import seguridad
from telegrama import escapar

logger = logging.getLogger(__name__)

nombreFichero = "imagenes.json"
maxImagenesPorAviso = 20
nueva, alDia, sinComprobar = "nueva", "al_dia", "sin_comprobar"
_soloId = re.compile(r"(sha256:)?[0-9a-f]{12,64}")


def digestsLocales(imagen: dict) -> set[str]:
    """Digests con los que el registro conoce una imagen descargada (``docker image inspect``)."""
    return {referencia.partition("@")[2] for referencia in imagen.get("RepoDigests") or [] if "@" in referencia}


class ComprobadorImagenes:
    """Comprueba las imágenes cada cierto tiempo y recuerda el resultado.

    El resultado se guarda por ID de contenedor: al recrearlo con la imagen
    nueva cambia de ID y la marca desaparece sola.

    Args:
        obtenerCliente: Devuelve el cliente de Docker compartido.
        ruta: Fichero JSON con el último resultado y lo ya avisado.
        horas: Horas entre comprobaciones automáticas.
        ahora: Reloj (inyectable en tests).
    """

    def __init__(self, obtenerCliente: Callable[[], Any], ruta: str, horas: float,
                 ahora: Callable[[], float] = time.time) -> None:
        self._obtenerCliente = obtenerCliente
        self._ruta = ruta
        self._horas = horas
        self._ahora = ahora
        self._cerrojo = threading.Lock()
        self._enCurso = threading.Lock()
        datos = seguridad.leerJson(ruta)
        self._datos = datos if isinstance(datos, dict) else {}

    # ── Consulta ──────────────────────────────────────────────────────────────
    def estado(self) -> dict[str, Any]:
        """Último resultado, para la interfaz."""
        with self._cerrojo:
            return {"comprobadoEn": self._datos.get("comprobadoEn"), "comprobando": self._enCurso.locked(),
                    "imagenes": list(self._datos.get("imagenes") or [])}

    def contenedoresConNueva(self) -> frozenset[str]:
        """IDs completos de los contenedores con una versión nueva de su imagen."""
        with self._cerrojo:
            return frozenset(ident for imagen in self._datos.get("imagenes") or [] if imagen["estado"] == nueva
                             for ident in imagen["ids"])

    # ── Comprobación ──────────────────────────────────────────────────────────
    def comprobarSiToca(self) -> None:
        """Comprueba si han pasado las horas configuradas desde la última vez."""
        with self._cerrojo:
            ultima = self._datos.get("comprobadoEn")
        # Una fecha futura (reloj corregido hacia atrás) no debe parar las comprobaciones.
        if ultima is None or not 0 <= self._ahora() - ultima < self._horas * 3600:
            self.comprobar()

    def solicitar(self) -> bool:
        """Lanza una comprobación en segundo plano. ``False`` si ya hay una en curso."""
        if self._enCurso.locked():
            return False
        threading.Thread(target=self._comprobarSeguro, name="imagenes-nuevas", daemon=True).start()
        return True

    def _comprobarSeguro(self) -> None:
        try:
            self.comprobar()
        except Exception:
            logger.exception("No se pudieron comprobar las imágenes")

    def comprobar(self) -> None:
        """Consulta el registro por cada imagen en uso. No hace nada si ya hay una comprobación en curso.

        Raises:
            docker.errors.DockerException: Si no se puede hablar con Docker.
        """
        if not self._enCurso.acquire(blocking=False):
            return
        try:
            api = self._obtenerCliente().api
            grupos: dict[tuple[str, str], list[dict]] = {}
            for contenedor in api.containers(all=True):
                referencia = self._referencia(api, contenedor)
                if referencia:
                    grupos.setdefault((referencia, contenedor.get("ImageID") or ""), []).append(contenedor)
            publicados: dict[str, tuple[str | None, str]] = {}
            imagenes = [self._comprobarImagen(api, referencia, idImagen, contenedores, publicados)
                        for (referencia, idImagen), contenedores in sorted(grupos.items())]
            with self._cerrojo:
                self._datos = {**self._datos, "comprobadoEn": self._ahora(), "imagenes": imagenes}
                self._guardar()
        finally:
            self._enCurso.release()

    @staticmethod
    def _referencia(api: Any, contenedor: dict) -> str:
        """Etiqueta con la que se creó el contenedor.

        Si la etiqueta ya apunta a otra imagen (se descargó la nueva sin
        recrear el contenedor), el listado da el ID y hay que inspeccionar.
        """
        referencia = contenedor.get("Image") or ""
        if referencia and not _soloId.fullmatch(referencia):
            return referencia
        try:
            return (api.inspect_container(contenedor["Id"]).get("Config") or {}).get("Image") or ""
        except docker.errors.NotFound:
            return ""  # lo borraron mientras tanto

    def _comprobarImagen(self, api: Any, referencia: str, idImagen: str, contenedores: list[dict],
                         publicados: dict[str, tuple[str | None, str]]) -> dict[str, Any]:
        resultado = {"imagen": referencia, "estado": sinComprobar, "motivo": "", "publicada": None,
                     "ids": [c["Id"] for c in contenedores],
                     "contenedores": sorted((c.get("Names") or [c["Id"][:12]])[0].lstrip("/") for c in contenedores)}
        if "@" in referencia:
            return {**resultado, "estado": alDia, "motivo": "Fijada por digest: no cambia nunca"}
        if _soloId.fullmatch(referencia):
            return {**resultado, "motivo": "El contenedor se creó a partir de un ID, sin etiqueta"}
        try:
            locales = digestsLocales(api.inspect_image(idImagen))
        except docker.errors.DockerException as error:
            return {**resultado, "motivo": f"No se pudo leer la imagen: {error}"}
        if not locales:
            return {**resultado, "motivo": "Construida en este servidor: no viene de un registro"}
        if referencia not in publicados:
            publicados[referencia] = self._publicado(api, referencia)
        digest, motivo = publicados[referencia]
        if digest is None:
            return {**resultado, "motivo": motivo}
        return {**resultado, "estado": alDia if digest in locales else nueva, "publicada": digest}

    @staticmethod
    def _publicado(api: Any, referencia: str) -> tuple[str | None, str]:
        try:
            digest = ((api.inspect_distribution(referencia) or {}).get("Descriptor") or {}).get("digest")
        except docker.errors.APIError as error:
            detalle = str(error.explanation or error)
            if "toomanyrequests" in detalle.lower() or "rate limit" in detalle.lower():
                return None, "El registro ha cortado por demasiadas consultas: se reintentará en la próxima comprobación"
            if error.status_code in (401, 403, 404):
                return None, "El registro no la ofrece: es privada, se construyó aquí o ya no existe"
            return None, f"El registro no responde: {detalle[:200]}"
        except (docker.errors.DockerException, OSError) as error:
            return None, f"No se pudo consultar el registro: {str(error)[:200]}"
        return (digest, "") if digest else (None, "El registro no da el digest")

    # ── Avisos ────────────────────────────────────────────────────────────────
    def avisosPendientes(self) -> list[avisos.Aviso]:
        """Un solo aviso con las versiones nuevas de las que aún no se ha avisado."""
        with self._cerrojo:
            avisadas = dict(self._datos.get("avisadas") or {})
            pendientes = {i["imagen"]: i for i in self._datos.get("imagenes") or []
                          if i["estado"] == nueva and avisadas.get(i["imagen"]) != i["publicada"]}
            if not pendientes:
                return []
            avisadas.update({imagen: i["publicada"] for imagen, i in pendientes.items()})
            self._datos["avisadas"] = avisadas
            self._guardar()
        lineas = [f"<code>{escapar(imagen)}</code> ({escapar(', '.join(i['contenedores'][:5]))})"
                  for imagen, i in list(pendientes.items())[:maxImagenesPorAviso]]
        if len(pendientes) > maxImagenesPorAviso:
            lineas.append(f"... y {len(pendientes) - maxImagenesPorAviso} más")
        huella = "|".join(sorted(str(i["publicada"]) for i in pendientes.values()))
        return [(f"imagenes:{huella}", "<b>Imágenes con versión nueva</b>\n" + "\n".join(lineas))]

    def _guardar(self) -> None:
        """Escribe el resultado. Llamar con ``_cerrojo`` adquirido. Un fallo se registra, no se propaga."""
        try:
            os.makedirs(os.path.dirname(self._ruta) or ".", exist_ok=True)
            seguridad.escribirJsonPrivado(self._ruta, self._datos)
        except OSError as error:
            logger.warning("No se pudo guardar %s (puede repetirse algún aviso): %s", self._ruta, error)
