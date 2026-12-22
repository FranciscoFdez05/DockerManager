"""Tests de las copias programadas, sus almacenes y la restauración.

El Docker falso guarda los ficheros de cada contenedor en memoria y extrae de
verdad los tar que recibe, como hace el daemon.
"""

import gzip
import io
import json
import os
import posixpath
import sys
import tarfile
from datetime import datetime, timezone
from types import SimpleNamespace

import docker.errors
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import almacenCopias as ac  # noqa: E402
import copias  # noqa: E402
import copiasProgramadas as cp  # noqa: E402
import restauracion  # noqa: E402

LARGO = "ñ" * 120 + ".txt"


class ContenedorFalso:
    def __init__(self, nombre: str, ficheros: dict[str, bytes], montajes: list[str], estado: str = "running") -> None:
        self.name, self.id, self.status, self.ficheros = nombre, nombre * 3, estado, dict(ficheros)
        self.attrs = {"Image": "img", "HostConfig": {}, "Mounts": [{"Destination": m, "RW": True} for m in montajes]}
        self.hecho: list[str] = []
        self.falloAlEscribir: Exception | None = None

    def get_archive(self, ruta: str):
        dentro = {r: d for r, d in self.ficheros.items() if r == ruta or r.startswith(ruta + "/")}
        if not dentro:
            raise docker.errors.NotFound("no existe")
        memoria, base = io.BytesIO(), posixpath.dirname(ruta).rstrip("/")
        with tarfile.open(fileobj=memoria, mode="w", format=tarfile.PAX_FORMAT) as salida:
            if ruta not in dentro:
                raiz = tarfile.TarInfo(posixpath.basename(ruta))
                raiz.type, raiz.mode, raiz.uid = tarfile.DIRTYPE, 0o700, 999
                salida.addfile(raiz)
            for nombre, datos in sorted(dentro.items()):
                info = tarfile.TarInfo(nombre[len(base) + 1:])
                info.size, info.uid = len(datos), 999
                salida.addfile(info, io.BytesIO(datos))
        return iter([memoria.getvalue()]), {}

    def put_archive(self, base: str, datos) -> bool:
        self.hecho.append(f"escribir {base}")
        if self.falloAlEscribir:
            raise self.falloAlEscribir
        with tarfile.open(fileobj=io.BytesIO(b"".join(datos))) as entrada:
            for m in entrada:
                assert m.uid == 999
                if m.isreg():
                    self.ficheros[posixpath.normpath(posixpath.join(base, m.name))] = entrada.extractfile(m).read()
        return True

    def _cambiar(self, accion: str, estado: str) -> None:
        self.hecho.append(accion)
        self.status = estado

    def stop(self) -> None: self._cambiar("stop", "exited")
    def start(self) -> None: self._cambiar("start", "running")
    def pause(self) -> None: self._cambiar("pause", "paused")
    def unpause(self) -> None: self._cambiar("unpause", "running")


class DockerFalso:
    def __init__(self, *contenedores: ContenedorFalso) -> None:
        self.todos = {c.name: c for c in contenedores}
        self.containers = SimpleNamespace(get=self._get, run=self._run)

    def _get(self, ref: str) -> ContenedorFalso:
        for c in self.todos.values():
            if ref in (c.name, c.id):
                return c
        raise docker.errors.NotFound("no existe")

    def _run(self, imagen, command, volumes_from, **resto) -> None:
        """El auxiliar que vacía las carpetas."""
        contenedor = self._get(volumes_from[0])
        contenedor.hecho.append(f"vaciar {' '.join(command)}")
        contenedor.ficheros = {r: d for r, d in contenedor.ficheros.items()
                               if not any(r.startswith(ruta + "/") for ruta in command)}

    def close(self) -> None: ...


@pytest.fixture
def db() -> ContenedorFalso:
    return ContenedorFalso("db", {"/data/a.txt": b"original", f"/data/{LARGO}": b"x" * 1500, "/etc/app.conf": b"v1"}, ["/data"])


@pytest.fixture
def crear(tmp_path):
    def _crear(*contenedores: ContenedorFalso, intocables=()) -> SimpleNamespace:
        falso, reloj, avisos = DockerFalso(*contenedores), SimpleNamespace(t=datetime(2027, 1, 4, 12, tzinfo=timezone.utc).timestamp()), []
        copia = copias.ServicioCopias(lambda: falso, str(tmp_path / "temporal"), 60, 0, ahora=lambda: reloj.t)
        carpeta = ac.AlmacenCarpeta(str(tmp_path / "copias"))
        restaurador = restauracion.Restaurador(copia, lambda: falso, cp.guardarPrevia(carpeta, "/nas", lambda: reloj.t), intocables)
        servicio = cp.ServicioProgramadas(copia, restaurador, str(tmp_path / "p.json"), carpeta,
                                          lambda texto, clave: avisos.append(texto), ahora=lambda: reloj.t)
        return SimpleNamespace(copias=copia, servicio=servicio, reloj=reloj, avisos=avisos, raiz=tmp_path / "copias",
                               esperar=lambda: copia._hilo.join(10))
    return _crear


def programa(**cambios) -> dict:
    return {"nombre": "Base de datos", "activa": True, "hora": "03:00", "zona": "Europe/Madrid", "dias": list(range(7)),
            "destino": "carpeta", "conservar": 2, "pausar": True, "configuracion": False,
            "seleccion": [{"contenedor": "db", "rutas": ["/data", "/etc/app.conf"]}], **cambios}


# ── Horario ───────────────────────────────────────────────────────────────────
def momento(*partes: int) -> float:
    return datetime(*partes, tzinfo=timezone.utc).timestamp()


def test_citas_en_la_zona_del_usuario():
    p = programa()  # las 3:00 de Madrid son las 2:00 UTC en invierno y la 1:00 en verano
    assert cp.proximaCita(p, momento(2027, 1, 4, 12)) == momento(2027, 1, 5, 2)
    assert cp.ultimaCita(p, momento(2027, 1, 4, 1)) == momento(2027, 1, 3, 2)
    assert cp.proximaCita(p, momento(2027, 7, 4, 12)) == momento(2027, 7, 5, 1)


def test_citas_un_solo_dia_por_semana():
    p = programa(dias=[0])
    assert cp.proximaCita(p, momento(2027, 1, 4, 2)) == momento(2027, 1, 11, 2)
    assert cp.ultimaCita(p, momento(2027, 1, 4, 1)) == momento(2026, 12, 28, 2)


def test_se_hace_a_su_hora_una_vez_y_se_conservan_las_ultimas(crear, db):
    e = crear(db)
    ident = e.servicio.guardar(programa())["id"]
    e.servicio.revisar()
    assert e.copias._hilo is None  # la de hoy ya pasó al crearla
    for _ in range(3):
        e.reloj.t += 86400
        e.servicio.revisar()
        e.esperar()
        assert e.servicio.estado()["programas"][0]["ultimo"]["estado"] == "ok"
        e.servicio.revisar()
        e.esperar()
    assert len(e.servicio.ficheros(ident)) == 2
    assert db.hecho.count("pause") == db.hecho.count("unpause") == 3
    assert e.copias.estado() is None and not list((e.raiz.parent / "temporal").glob("*.tar.gz"))


def test_una_copia_perdida_se_hace_al_arrancar(crear, db):
    e = crear(db)
    e.servicio.guardar(programa())
    e.reloj.t += 3 * 86400
    otro = crear(db)
    otro.reloj.t = e.reloj.t
    otro.servicio.revisar()
    otro.esperar()
    assert otro.servicio.estado()["programas"][0]["ultimo"]["estado"] == "ok"


def test_no_pisa_una_copia_manual_sin_descargar(crear, db):
    e = crear(db)
    e.servicio.guardar(programa())
    e.reloj.t += 86400
    e.copias.iniciar([{"contenedor": "db", "rutas": ["/data"]}])
    e.esperar()
    e.servicio.revisar()
    assert e.copias.estado()["estado"] == "lista"
    e.reloj.t += 61  # caduca
    e.servicio.revisar()
    e.esperar()
    assert e.servicio.estado()["programas"][0]["ultimo"]["estado"] == "ok"


def test_un_fallo_se_avisa_y_espera_a_la_siguiente(crear, db):
    e = crear(db)
    e.servicio.guardar(programa(seleccion=[{"contenedor": "borrado", "rutas": ["/x"]}]))
    e.reloj.t += 86400
    e.servicio.revisar()
    e.servicio.revisar()
    assert len(e.avisos) == 1 and "borrado" in e.avisos[0]
    assert e.servicio.estado()["programas"][0]["ultimo"]["estado"] == "error"


@pytest.mark.parametrize("cambios", [
    {"nombre": " "}, {"hora": "24:00"}, {"hora": 3}, {"zona": "Marte/Base"}, {"zona": None}, {"zona": "../etc/passwd"},
    {"dias": []}, {"dias": [7]}, {"dias": [True]}, {"destino": "ftp"}, {"destino": "s3"}, {"conservar": 0},
    {"activa": "si"}, {"seleccion": []}, {"seleccion": [{"contenedor": "db", "rutas": ["../x"]}]}])
def test_programas_invalidos(crear, db, cambios):
    with pytest.raises(copias.SeleccionInvalida):
        crear(db).servicio.guardar(programa(**cambios))


def test_un_fichero_danado_se_aparta(crear, db, tmp_path):
    (tmp_path / "p.json").write_text("{mal", encoding="utf-8")
    assert crear(db).servicio.estado()["programas"] == []
    assert (tmp_path / "p.json.danado").exists()


# ── Restauración ──────────────────────────────────────────────────────────────
def conCopia(e: SimpleNamespace, **cambios) -> tuple[str, str]:
    ident = e.servicio.guardar(programa(**cambios))["id"]
    e.servicio.ejecutar(ident)
    e.esperar()
    return ident, e.servicio.ficheros(ident)[0]["nombre"]


def restaurar(e: SimpleNamespace, ident: str, nombre: str, contenedores=None) -> dict:
    e.servicio.restaurar(ident, nombre, contenedores)
    e.esperar()
    return e.copias.estado()


def test_restaurar_deja_los_datos_como_estaban(crear, db):
    e = crear(db)
    ident, nombre = conCopia(e)
    original = dict(db.ficheros)
    db.ficheros.update({"/data/a.txt": b"roto", "/data/nuevo.wal": b"sobra", "/etc/app.conf": b"v2"})
    estropeado = dict(db.ficheros)
    db.hecho.clear()
    estado = restaurar(e, ident, nombre)
    assert estado["estado"] == "restaurada", estado
    assert db.ficheros == original
    assert db.hecho == ["stop", "vaciar /data", "escribir /data", "escribir /", "start"]
    # Y con la copia previa se puede volver atrás.
    [previa] = e.servicio.ficheros(cp.carpetaPrevias)
    e.copias.descartar(estado["id"])
    assert restaurar(e, cp.carpetaPrevias, previa["nombre"])["estado"] == "restaurada"
    assert db.ficheros == estropeado


def test_un_contenedor_parado_sigue_parado(crear, db):
    e = crear(db)
    ident, nombre = conCopia(e)
    db.status = "exited"
    db.hecho.clear()
    assert restaurar(e, ident, nombre)["estado"] == "restaurada"
    assert "start" not in db.hecho and db.status == "exited"


def test_una_copia_danada_no_toca_nada(crear, db):
    e = crear(db)
    ident, nombre = conCopia(e)
    fichero = e.raiz / ident / nombre
    datos = bytearray(fichero.read_bytes())
    datos[-6] ^= 0xFF  # el CRC del final
    fichero.write_bytes(datos)
    db.hecho.clear()
    estado = restaurar(e, ident, nombre)
    assert estado["estado"] == "error" and "dañada" in estado["error"]
    assert db.hecho == []


@pytest.mark.parametrize("romper, mensaje", [
    (lambda c: c.attrs["Mounts"][0].update(RW=False), "solo lectura"),
    (lambda c: c.attrs["HostConfig"].update(ReadonlyRootfs=True), "solo lectura"),
    (lambda c: c.attrs["HostConfig"].update(AutoRemove=True), "--rm"),
    (lambda c: c.attrs["Mounts"].append({"Destination": "/etc/app.conf", "RW": True}), "fichero montado")])
def test_lo_que_no_se_puede_escribir_se_dice_antes_de_parar(crear, db, romper, mensaje):
    e = crear(db)
    ident, nombre = conCopia(e)
    romper(db)
    db.hecho.clear()
    estado = restaurar(e, ident, nombre)
    assert estado["estado"] == "error" and mensaje in estado["error"]
    assert db.hecho == []


def test_los_protegidos_no_se_restauran(crear, db):
    e = crear(db, intocables=["db"])
    ident, nombre = conCopia(e)
    db.hecho.clear()
    assert restaurar(e, ident, nombre)["estado"] == "error" and db.hecho == []


def test_montajes_anidados_no_se_vacian(crear, db):
    db.attrs["Mounts"].append({"Destination": "/data/otro", "RW": True})
    e = crear(db)
    ident, nombre = conCopia(e)
    estado = restaurar(e, ident, nombre)
    assert estado["estado"] == "restaurada" and not any(h.startswith("vaciar") for h in db.hecho)
    assert any("otros montajes" in a for a in estado["avisos"])


def test_si_falla_la_copia_previa_se_vuelve_a_arrancar(crear, db, monkeypatch):
    e = crear(db)
    ident, nombre = conCopia(e)
    antes = dict(db.ficheros)
    def fallar(*_):
        raise ac.ErrorAlmacen("disco lleno")
    monkeypatch.setattr(ac.AlmacenCarpeta, "guardar", fallar)
    estado = restaurar(e, ident, nombre)
    assert estado["estado"] == "error" and "no se ha tocado nada" in estado["error"]
    assert db.status == "running" and db.ficheros == antes


def test_si_falla_al_escribir_queda_parado_y_se_recuerda(crear, db):
    e = crear(db)
    ident, nombre = conCopia(e)
    db.falloAlEscribir = docker.errors.APIError("disco lleno")
    estado = restaurar(e, ident, nombre)
    assert estado["estado"] == "error" and "/nas/antes-de-restaurar/previa-" in estado["error"]
    assert db.status == "exited"
    reinicio = crear(db)
    reinicio.copias.recuperar()
    pendiente = reinicio.copias.estado()
    assert pendiente["estado"] == "error" and "previa-" in pendiente["error"] and db.status == "exited"
    reinicio.copias.descartar(pendiente["id"])
    reinicio.copias.recuperar()
    assert reinicio.copias.estado() is None


def test_un_cierre_antes_de_escribir_vuelve_a_arrancar(crear, db):
    e = crear(db)
    e.copias.anotarRestauracion({"contenedores": ["db"]})
    db.status = "exited"
    e.copias.recuperar()
    assert db.status == "running" and e.copias.estado() is None


def test_restaurar_solo_un_contenedor(crear, db):
    web = ContenedorFalso("web", {"/data/w": b"1"}, ["/data"])
    e = crear(db, web)
    ident, nombre = conCopia(e, seleccion=[{"contenedor": n, "rutas": ["/data"]} for n in ("db", "web")])
    db.hecho.clear(), web.hecho.clear()
    assert restaurar(e, ident, nombre, ["web"])["estado"] == "restaurada"
    assert db.hecho == [] and web.hecho


@pytest.mark.parametrize("nombre", ["../p.json", "no-20270104-000000.tar.gz", None])
def test_no_se_puede_pedir_otro_fichero(crear, db, nombre):
    e = crear(db)
    ident, _ = conCopia(e)
    with pytest.raises(copias.CopiaNoDisponible):
        e.servicio.restaurar(ident, nombre)


# ── S3 ────────────────────────────────────────────────────────────────────────
CONFIG = ac.ConfigS3("https://s3.ejemplo.com", "eu-west-1", "cubo", "pre fijo", "AKIA", "secreta")


def test_firma_del_ejemplo_de_aws():
    # «GET Object» de la documentación de Signature Version 4 de Amazon S3.
    config = ac.ConfigS3("https://examplebucket.s3.amazonaws.com", "us-east-1", "", "", "AKIAIOSFODNN7EXAMPLE",
                         "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY")
    vacio = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    cabeceras = ac.firmar(config, "GET", "/test.txt", {}, {"Host": "examplebucket.s3.amazonaws.com", "Range": "bytes=0-9"},
                          vacio, datetime(2013, 5, 24, tzinfo=timezone.utc))
    assert cabeceras["authorization"].endswith(
        "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41")


class SesionFalsa:
    """Bucket en memoria con subida por partes y listado paginado."""

    def __init__(self) -> None:
        self.objetos: dict[str, bytes] = {}
        self.partes: dict[int, bytes] = {}
        self.fallos: list[int] = []
        self.pedidas: list[str] = []

    def request(self, metodo, url, data, headers, stream, timeout, allow_redirects):
        from urllib.parse import parse_qs, unquote, urlsplit
        partes = urlsplit(url)
        clave = unquote(partes.path).removeprefix("/cubo").lstrip("/")
        consulta = {k: v[0] for k, v in parse_qs(partes.query, keep_blank_values=True).items()}
        self.pedidas.append(f"{metodo} {sorted(consulta)}")
        if self.fallos:
            return self._respuesta(self.fallos.pop(0), b"<Error><Code>SlowDown</Code></Error>")
        if "uploads" in consulta:
            return self._respuesta(200, b'<R xmlns="http://s3"><UploadId>u1</UploadId></R>')
        if metodo == "PUT" and "partNumber" in consulta:
            self.partes[int(consulta["partNumber"])] = data
            return self._respuesta(200, b"", ETag=f'"{consulta["partNumber"]}"')
        if metodo == "POST":
            self.objetos[clave] = b"".join(self.partes[n] for n in sorted(self.partes))
        elif metodo == "PUT":
            self.objetos[clave] = data
        elif metodo == "DELETE" and "uploadId" not in consulta:
            self.objetos.pop(clave, None)
        elif metodo == "GET" and "list-type" in consulta:
            return self._listar(consulta)
        elif metodo == "GET":
            return self._respuesta(200, self.objetos[clave])
        return self._respuesta(200, b"")

    def _listar(self, consulta):
        nombres = sorted(n for n in self.objetos if n.startswith(consulta["prefix"]))
        i = int(consulta.get("continuation-token", 0))
        xml = "".join(f"<Contents><Key>{n}</Key><Size>{len(self.objetos[n])}</Size>"
                      f"<LastModified>2027-01-01T00:00:00.000Z</LastModified></Contents>" for n in nombres[i:i + 1])
        mas = i + 1 < len(nombres)
        xml += f"<IsTruncated>{str(mas).lower()}</IsTruncated>" + (f"<NextContinuationToken>{i + 1}</NextContinuationToken>" if mas else "")
        return self._respuesta(200, f'<L xmlns="http://s3">{xml}</L>'.encode())

    @staticmethod
    def _respuesta(codigo: int, cuerpo: bytes, **cabeceras):
        import requests
        import urllib3
        r = requests.Response()
        r.status_code, r.raw = codigo, urllib3.HTTPResponse(io.BytesIO(cuerpo), preload_content=False)
        r.headers.update({"Content-Length": str(len(cuerpo)), **cabeceras})
        return r


@pytest.fixture
def s3():
    sesion = SesionFalsa()
    almacen = ac.AlmacenS3(CONFIG, sesion, dormir=lambda _: None)
    almacen.sesion = sesion
    return almacen


@pytest.mark.parametrize("tamano", [10, 2500])
def test_s3_ida_y_vuelta(s3, tmp_path, monkeypatch, tamano):
    monkeypatch.setattr(ac, "tamanoParte", 1000)
    origen, destino, datos = tmp_path / "o", tmp_path / "d", os.urandom(tamano)
    origen.write_bytes(datos)
    for dia in (1, 2, 3):
        s3.guardar(str(origen), "prog", f"x-2027010{dia}-000000.tar.gz", lambda _: None)
    assert [c.nombre[2:10] for c in s3.listar("prog")] == ["20270103", "20270102", "20270101"]
    assert ac.conservarUltimas(s3, "prog", 1) == ["x-20270102-000000.tar.gz", "x-20270101-000000.tar.gz"]
    s3.descargar("prog", "x-20270103-000000.tar.gz", str(destino), lambda _: None)
    assert destino.read_bytes() == datos


def test_s3_cancelar_a_mitad_no_deja_partes(s3, tmp_path, monkeypatch):
    monkeypatch.setattr(ac, "tamanoParte", 1000)
    (tmp_path / "o").write_bytes(b"x" * 3000)
    leidos = []
    def avanzar(n):
        leidos.append(n)
        if len(leidos) == 2:
            raise copias.CopiaCancelada
    with pytest.raises(copias.CopiaCancelada):
        s3.guardar(str(tmp_path / "o"), "p", "x-20270101-000000.tar.gz", avanzar)
    assert s3.sesion.pedidas[-1] == "DELETE ['uploadId']" and not s3.sesion.objetos


def test_s3_reintenta_lo_pasajero_y_explica_lo_demas(s3):
    s3.sesion.fallos = [503, 503]
    s3.comprobar()
    s3.sesion.fallos = [403]
    with pytest.raises(ac.ErrorAlmacen, match="403"):
        s3.listar("p")
    assert s3.sesion.fallos == []


def test_la_clave_de_s3_no_sale_y_se_conserva(crear, db, tmp_path):
    e = crear(db)
    probadas = []
    e.servicio._crearS3 = lambda config: probadas.append(config) or SimpleNamespace(comprobar=lambda: None)
    datos = {"endpoint": "https://s3.x.com/", "bucket": "cubo", "claveAcceso": "AK", "claveSecreta": "SECRETA"}
    e.servicio.guardarS3(datos)
    assert "SECRETA" not in json.dumps(e.servicio.estado())
    e.servicio.guardarS3({**datos, "claveSecreta": "", "prefijo": "/a/"})
    assert probadas[-1].claveSecreta == "SECRETA" and probadas[-1].prefijo == "a"
    for malo in ({"endpoint": "file:///etc"}, {"endpoint": "https://a/b"}, {"bucket": "a/b"}, {"prefijo": "../x"}):
        with pytest.raises(copias.SeleccionInvalida):
            e.servicio.guardarS3({**datos, **malo})


def test_leer_una_copia_manual_dice_que_no_tiene_indice(tmp_path):
    with gzip.open(tmp_path / "c.tar.gz", "wb") as f, tarfile.open(fileobj=f, mode="w"):
        pass
    with pytest.raises(copias.ErrorCopia, match="índice"):
        restauracion.leerIndice(str(tmp_path / "c.tar.gz"))
