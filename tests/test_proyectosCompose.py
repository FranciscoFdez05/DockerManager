"""Tests de los proyectos de Compose (proyectosCompose.py) con un Compose falso."""

import os
import sys
import textwrap
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import proyectosCompose as pc  # noqa: E402

# Apunta cómo lo llaman; rechaza lo que contenga «MAL» y falla en «pull» si existe el fichero «sin-red».
COMPOSE = textwrap.dedent('''
    import os, sys
    entrada = sys.stdin.read() if "-" in sys.argv else ""
    if "--env-file" in sys.argv:
        entrada = open(sys.argv[sys.argv.index("--env-file") + 1], encoding="utf-8").read()
    with open(os.path.join(os.path.dirname(__file__), "llamadas.txt"), "a", encoding="utf-8") as f:
        f.write(" ".join(sys.argv[1:]) + "|" + os.getcwd() + "|" + os.environ.get("TELEGRAM_BOT_TOKEN", "") + "\\n")
    if "MAL" in entrada:
        print("yaml: line 3", file=sys.stderr); sys.exit(15)
    if "pull" in sys.argv and os.path.exists("sin-red"):
        print("sin conexion"); sys.exit(1)
    print("hecho")
''')


@pytest.fixture
def entorno(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "secreto")
    raiz = tmp_path / "proyectos"
    (raiz / "blog").mkdir(parents=True)
    (raiz / "blog" / "compose.yml").write_text("services: {}\n", encoding="utf-8", newline="")
    (raiz / "media" / "plex").mkdir(parents=True)
    (raiz / "media" / "plex" / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    (raiz / "blog" / ".git").mkdir()
    (raiz / "blog" / ".git" / "compose.yml").write_text("x", encoding="utf-8")
    script = tmp_path / "compose.py"
    script.write_text(COMPOSE, encoding="utf-8")

    class Entorno:
        contenedores: list[dict] = []
        carpeta = raiz
        servicio = pc.ServicioProyectos(str(raiz), lambda: Entorno.contenedores,
                                        lambda c: c["Names"] == ["/dockermanager"], str(tmp_path / "anteriores"),
                                        [sys.executable, str(script)])

        @staticmethod
        def llamadas() -> list[list[str]]:
            fichero = tmp_path / "llamadas.txt"
            return [l.split("|") for l in fichero.read_text(encoding="utf-8").splitlines()] if fichero.exists() else []

        @staticmethod
        def huella(proyecto: str, indice: int = 0) -> str:
            return Entorno.servicio.leer(proyecto)["ficheros"][indice]["huella"]
    return Entorno


def contenedor(nombre: str, carpeta: Path | str, proyecto: str = "blog", estado: str = "running") -> dict:
    return {"Id": nombre, "Names": [f"/{nombre}"], "State": estado,
            "Labels": {pc.etiquetaProyecto: proyecto, pc.etiquetaCarpeta: str(carpeta)}}


def test_lista_proyectos_y_externos(entorno):
    entorno.contenedores = [contenedor("web", entorno.carpeta / "blog"), contenedor("db", entorno.carpeta / "blog", estado="exited"),
                            contenedor("otro", "/opt/otro", "otro")]
    estado = entorno.servicio.listar()
    assert [(p["id"], p["fichero"], p["enMarcha"], p["total"]) for p in estado["proyectos"]] == [
        ("blog", "compose.yml", 1, 2), ("media/plex", "docker-compose.yml", 0, 0)]
    assert [e["nombre"] for e in estado["externos"]] == ["otro"]


def test_sin_configurar_explica_que_falta(tmp_path):
    servicio = pc.ServicioProyectos("", lambda: [], lambda c: False, str(tmp_path), ["x"])
    assert "PROYECTOS_DIR" in servicio.listar()["motivo"]
    with pytest.raises(pc.ConflictoProyecto):
        servicio.leer("blog")


@pytest.mark.parametrize("ident", ["..", "../..", "blog/../../x", "/etc", "no-existe", "", None, "a\0b"])
def test_no_se_sale_de_la_carpeta(entorno, ident):
    (entorno.carpeta.parent / "compose.yml").write_text("x", encoding="utf-8")
    with pytest.raises(pc.ProyectoInexistente):
        entorno.servicio.leer(ident)


def test_guardar_valida_y_conserva_la_version_anterior(entorno, tmp_path):
    nuevo = "services:\n  a: {image: nginx}\n"
    entorno.servicio.guardar("blog", "compose.yml", nuevo, entorno.huella("blog"))
    assert (entorno.carpeta / "blog" / "compose.yml").read_bytes() == nuevo.encode()
    [anterior] = (tmp_path / "anteriores" / "blog").iterdir()
    assert anterior.read_text(encoding="utf-8") == "services: {}\n"


def test_lo_que_compose_rechaza_no_se_guarda(entorno):
    with pytest.raises(pc.ErrorProyecto, match="line 3"):
        entorno.servicio.guardar("blog", "compose.yml", "MAL", entorno.huella("blog"))
    assert (entorno.carpeta / "blog" / "compose.yml").read_text(encoding="utf-8") == "services: {}\n"


def test_env_nuevo_se_valida_y_se_crea(entorno):
    with pytest.raises(pc.ErrorProyecto):
        entorno.servicio.guardar("blog", ".env", "MAL", entorno.huella("blog", 1))
    assert not (entorno.carpeta / "blog" / ".env").exists()
    entorno.servicio.guardar("blog", ".env", "A=1\n", entorno.huella("blog", 1))
    assert (entorno.carpeta / "blog" / ".env").read_text(encoding="utf-8") == "A=1\n"


def test_no_pisa_un_cambio_hecho_en_el_servidor(entorno):
    huella = entorno.huella("blog")
    (entorno.carpeta / "blog" / "compose.yml").write_text("services: {b: {}}", encoding="utf-8")
    with pytest.raises(pc.ConflictoProyecto, match="ha cambiado"):
        entorno.servicio.guardar("blog", "compose.yml", "services: {}", huella)


@pytest.mark.parametrize("nombre", ["../media/plex/docker-compose.yml", "Dockerfile", None])
def test_solo_se_editan_compose_y_env(entorno, nombre):
    with pytest.raises(pc.ErrorProyecto):
        entorno.servicio.guardar("blog", nombre, "x", "")


def test_actualizar_descarga_y_levanta_sin_el_entorno_de_la_app(entorno):
    entorno.contenedores = [contenedor("web", entorno.carpeta / "blog", "mi-blog")]
    entorno.servicio.operar("blog", "actualizar")
    entorno.servicio.esperar(20)
    operacion = entorno.servicio.listar()["operacion"]
    assert operacion["estado"] == "ok" and "hecho" in operacion["salida"]
    ordenes = entorno.llamadas()
    assert [o[0] for o in ordenes] == ["--ansi never -p mi-blog pull --ignore-buildable", "--ansi never -p mi-blog up -d"]
    assert all(os.path.samefile(o[1], entorno.carpeta / "blog") and o[2] == "" for o in ordenes)


def test_si_falla_la_descarga_no_se_levanta(entorno):
    (entorno.carpeta / "blog" / "sin-red").touch()
    entorno.servicio.operar("blog", "actualizar")
    entorno.servicio.esperar(20)
    operacion = entorno.servicio.listar()["operacion"]
    assert operacion["estado"] == "error" and "sin conexion" in operacion["salida"]
    assert len(entorno.llamadas()) == 1


def test_el_propio_dockermanager_no_se_toca(entorno):
    entorno.contenedores = [contenedor("dockermanager", entorno.carpeta / "blog")]
    assert entorno.servicio.listar()["proyectos"][0]["intocable"]
    with pytest.raises(pc.ConflictoProyecto):
        entorno.servicio.operar("blog", "retirar")
    with pytest.raises(pc.ConflictoProyecto):
        entorno.servicio.guardar("blog", "compose.yml", "services: {}", entorno.huella("blog"))


def test_retirar_nunca_borra_volumenes():
    assert not any("-v" in paso or "--volumes" in paso for pasos in pc.operaciones.values() for paso in pasos)


def test_crear(entorno):
    assert entorno.servicio.crear("nuevo", "services: {}") == "nuevo"
    assert "nuevo" in [p["id"] for p in entorno.servicio.listar()["proyectos"]]
    with pytest.raises(pc.ConflictoProyecto):
        entorno.servicio.crear("nuevo", "services: {}")
    with pytest.raises(pc.ErrorProyecto):
        entorno.servicio.crear("malo", "MAL")
    assert not (entorno.carpeta / "malo").exists()
    for nombre in ("../x", "Con Espacios", "", ".oculto"):
        with pytest.raises(pc.ErrorProyecto):
            entorno.servicio.crear(nombre, "services: {}")
