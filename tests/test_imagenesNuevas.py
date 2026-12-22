"""Tests de la comprobación de imágenes nuevas (imagenesNuevas.py)."""

import os
import sys
from types import SimpleNamespace

import docker.errors
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import imagenesNuevas  # noqa: E402

VIEJO, NUEVO = "sha256:" + "a" * 64, "sha256:" + "b" * 64


class ApiFalsa:
    def __init__(self) -> None:
        self.lista: list[dict] = []
        self.locales: dict[str, list[str]] = {}
        self.publicados: dict[str, object] = {}
        self.inspecciones: dict[str, str] = {}
        self.consultas: list[str] = []

    def poner(self, nombre: str, imagen: str, digests: list[str], publicado: object = None) -> None:
        self.lista.append({"Id": (nombre * 64)[:64], "Names": [f"/{nombre}"], "Image": imagen, "ImageID": f"id-{nombre}"})
        self.locales[f"id-{nombre}"] = digests
        if publicado is not None:
            self.publicados[imagen] = publicado

    def containers(self, all: bool) -> list[dict]:
        return self.lista

    def inspect_image(self, ident: str) -> dict:
        return {"RepoDigests": self.locales[ident]}

    def inspect_container(self, ident: str) -> dict:
        return {"Config": {"Image": self.inspecciones[ident]}}

    def inspect_distribution(self, imagen: str) -> dict:
        self.consultas.append(imagen)
        publicado = self.publicados[imagen]
        if isinstance(publicado, Exception):
            raise publicado
        return {"Descriptor": {"digest": publicado}}


def errorApi(codigo: int, texto: str) -> docker.errors.APIError:
    return docker.errors.APIError("fallo", response=SimpleNamespace(status_code=codigo, reason=""), explanation=texto)


@pytest.fixture
def api() -> ApiFalsa:
    return ApiFalsa()


@pytest.fixture
def crear(api, tmp_path):
    reloj = SimpleNamespace(t=1_800_000_000.0)

    def _crear() -> imagenesNuevas.ComprobadorImagenes:
        creado = imagenesNuevas.ComprobadorImagenes(lambda: SimpleNamespace(api=api), str(tmp_path / "i.json"), 12,
                                                    lambda: reloj.t)
        creado.reloj = reloj
        return creado
    return _crear


def estados(comprobador) -> dict[str, str]:
    return {i["imagen"]: i["estado"] for i in comprobador.estado()["imagenes"]}


def test_distingue_nueva_y_al_dia(api, crear):
    api.poner("web", "nginx:1", [f"nginx@{VIEJO}"], NUEVO)
    api.poner("db", "postgres:16", [f"postgres@{VIEJO}"], VIEJO)
    c = crear()
    c.comprobar()
    assert estados(c) == {"nginx:1": "nueva", "postgres:16": "al_dia"}
    assert c.contenedoresConNueva() == {("web" * 64)[:64]}


def test_una_consulta_por_imagen_aunque_la_usen_varios(api, crear):
    for nombre in ("a", "b", "c"):
        api.poner(nombre, "redis:7", [f"redis@{VIEJO}"], NUEVO)
    crear().comprobar()
    assert api.consultas == ["redis:7"]


def test_descargada_sin_recrear_sigue_marcada(api, crear):
    api.poner("web", "sha256:" + "c" * 64, [f"nginx@{VIEJO}"])
    api.inspecciones[("web" * 64)[:64]] = "nginx:1"
    api.publicados["nginx:1"] = NUEVO
    c = crear()
    c.comprobar()
    assert estados(c) == {"nginx:1": "nueva"}


@pytest.mark.parametrize("imagen, digests, publicado, estado, motivo", [
    ("app:local", [], None, "sin_comprobar", "Construida"),
    (f"caddy@{VIEJO}", [f"caddy@{VIEJO}"], None, "al_dia", "digest"),
    ("privada:1", [f"p@{VIEJO}"], errorApi(403, "denied"), "sin_comprobar", "privada"),
    ("nginx:1", [f"n@{VIEJO}"], errorApi(500, "toomanyrequests: limit"), "sin_comprobar", "demasiadas"),
])
def test_lo_que_no_se_puede_comprobar_dice_por_que(api, crear, imagen, digests, publicado, estado, motivo):
    api.poner("x", imagen, digests, publicado)
    c = crear()
    c.comprobar()
    [resultado] = c.estado()["imagenes"]
    assert resultado["estado"] == estado and motivo in resultado["motivo"]


def test_avisa_una_vez_por_version_aunque_se_reinicie(api, crear):
    api.poner("web", "nginx:1", [f"nginx@{VIEJO}"], NUEVO)
    c = crear()
    c.comprobar()
    [(_, texto)] = c.avisosPendientes()
    assert "nginx:1" in texto and "web" in texto
    assert c.avisosPendientes() == [] and crear().avisosPendientes() == []
    api.publicados["nginx:1"] = "sha256:" + "d" * 64
    c.comprobar()
    assert len(c.avisosPendientes()) == 1


def test_respeta_las_horas(api, crear):
    api.poner("web", "nginx:1", [f"nginx@{VIEJO}"], NUEVO)
    c = crear()
    c.comprobarSiToca()
    c.comprobarSiToca()
    assert len(api.consultas) == 1
    c.reloj.t += 12 * 3600
    c.comprobarSiToca()
    assert len(api.consultas) == 2
