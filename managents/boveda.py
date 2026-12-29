"""Lee y escribe las notas de un proyecto en la bóveda y construye su resumen de arranque."""

import codecs
import fcntl
import json
import os
import re
import sys
import textwrap
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from managents.idioma import en_todos, t

TOPE_RESUMEN = 7000
TOPE_LECCIONES = 4500
LECCIONES_SIEMPRE = "Proceso"
TAREAS_EN_RESUMEN = 5

_CASILLA = re.compile(r"^(\s*[-*] \[)([ xX])(\] )(.*)$")
_AUTO = re.compile(r"(^|\s)#auto\b")
_REVISAR = re.compile(r"(^|\s)#revisar\b")
_HECHA = re.compile(r"- (?:(\d{4}-\d{2}-\d{2}) · )?(.+)")  # como las escribe `archivar_hechas`
_SANGRIA = re.compile(r"[ \t]*")
# Lo que en Markdown empieza algo nuevo aunque vaya pegado a un párrafo; cualquier otra línea lo continúa, sin sangrar también.
_EMPIEZA_ALGO = re.compile(r"[-*+](\s|$)|\d{1,9}[.)](\s|$)|#{1,6}(\s|$)|>|<|```|~~~|([-*_][ \t]*){3,}$")
_PUNTO = re.compile(r"[ \t]*([-*+]|\d{1,9}[.)])(?=[ \t]|$)")  # con el que empieza algo en una lista
_VALLA = re.compile(r"(`{3,})[^`]*$|(~{3,})")
# Lo que puede cambiar cómo se lee un `<!--` dentro de un párrafo: algo escapado, unas comillas de código o él mismo.
_EN_PARRAFO = re.compile(r"\\[!-/:-@\[-`{-~]|`+|<!--")
_COMENTARIO = re.compile(r"<!--(?:-?>|.*?-->)")
_CIERRA_PARRAFO = re.compile(r"#{1,6}(\s|$)|```|~~~")
_SEGUIR_POR = re.compile(rf"^\s*[-*]\s+(?:{'|'.join(map(re.escape, en_todos('Seguir por')))}):\s*(.*)$", re.IGNORECASE)


class TareaNoEncontrada(Exception):
    """La tarea que se quiere marcar ya no está en el fichero."""


class NotaIlegible(OSError):
    """La nota está pero el sistema no deja leerla (permisos, un enlace roto…). Su texto dice cuál es y por qué.

    No es lo mismo que no tener nota: quien la tomara por vacía escribiría encima."""


@dataclass
class Tarea:
    linea: int
    ambito: str
    texto: str
    primera: str  # su primera línea: da nombre a su agente y a su rama, que así no cambian al añadir un detalle debajo
    hecha: bool
    auto: bool  # la puede tomar el agente autónomo
    revisar: bool = False  # el agente la dejó hecha en su rama, pendiente de que alguien la revise
    debajo: str = ""  # el Markdown que lleva dentro tras su primer párrafo, sin su sangría ni sus subtareas


@dataclass
class Hecha:
    fecha: str  # vacía si se apuntó a mano sin ella
    texto: str
    debajo: str = ""


@dataclass
class Entrada:
    titulo: str
    cuerpo: str


def _de_windows(error):
    """Los bytes que no son UTF-8, como Windows-1252; los cinco que allí no son nada, como Latin-1. Cada byte da una letra
    distinta, así que al reescribir la nota no se pierde ninguno."""
    crudo = error.object[error.start : error.end]
    return "".join(bytes([byte]).decode("latin-1" if byte in b"\x81\x8d\x8f\x90\x9d" else "cp1252") for byte in crudo), error.end


codecs.register_error("managents-de-windows", _de_windows)


def _descifrar(crudo):
    if crudo.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        try:
            return crudo.decode("utf-16")
        except UnicodeDecodeError:
            pass
    # `utf-8-sig` quita la marca que ponen algunos editores: delante de la cabecera, la ficha parecía no tenerla.
    return crudo.decode("utf-8-sig", "managents-de-windows")


def leer(ruta):
    """Texto de una nota, o cadena vacía si no existe. Si existe y no se puede leer, `NotaIlegible`.

    Las notas las escriben también otros programas, y no todos en UTF-8: se leen igual, y si ManAgents las reescribe
    quedan en UTF-8.
    """
    try:
        crudo = Path(ruta).read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return ""
    except OSError as error:
        raise NotaIlegible(t("No se puede leer {ruta}: {motivo}", ruta=ruta, motivo=error.strerror or error)) from error
    return _descifrar(crudo).replace("\r\n", "\n").replace("\r", "\n")


def en_otra_codificacion(ruta):
    """Si la nota se lee pero no es UTF-8: ManAgents la entiende, pero otros programas verán mal las tildes."""
    try:
        Path(ruta).read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return True
    except OSError:
        pass
    return False


def _escribir(ruta, texto, errores="strict"):
    """Cambia el fichero entero de una vez. El temporal es de cada escritura: compartido, dos a la vez se lo quitan."""
    ruta = Path(ruta)
    temporal = ruta.with_name(f".{ruta.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporal.write_text(texto, encoding="utf-8", errors=errores)
        os.replace(temporal, ruta)
    except BaseException:
        temporal.unlink(missing_ok=True)
        raise


@contextmanager
def en_exclusiva(carpeta):
    """El turno para leer notas de una carpeta y reescribirlas: hasta soltarlo, los demás esperan.

    Vale entre hilos y entre procesos (la web y la aplicación pueden ser dos ManAgents). Se cierra la propia
    carpeta, así que no deja ficheros en la bóveda, y el sistema lo suelta si el proceso muere. No se puede pedir
    otra vez desde dentro: se esperaría a sí mismo.
    """
    try:
        abierta = os.open(carpeta, os.O_RDONLY | os.O_DIRECTORY)
    except (FileNotFoundError, NotADirectoryError):  # sin carpeta no hay notas que perder
        yield
        return
    try:
        fcntl.flock(abierta, fcntl.LOCK_EX)
        yield
    finally:
        os.close(abierta)


def leer_json(ruta):
    """El objeto de un fichero JSON. Solo si no hay fichero está vacío: si no se puede leer da `OSError`, y roto, `ValueError`."""
    try:
        leido = json.loads(Path(ruta).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(leido, dict):
        raise ValueError("no es un objeto")
    return leido


def cambiar_json(ruta, cambio):
    """Cambia un fichero JSON sobre lo que haya ahora en el disco, también lo que acabe de escribir otro ManAgents.

    `cambio(datos)` devuelve los nuevos, o None para dejarlo como está. Si no se puede leer da `OSError` y no escribe: lo haría
    encima de todo. Si está roto lo aparta entero, por si se puede recuperar algo a mano, y empieza otro.
    """
    ruta = Path(ruta)
    ruta.parent.mkdir(parents=True, exist_ok=True)  # antes de pedir el turno, que sin carpeta no lo hay
    with en_exclusiva(ruta.parent):
        datos, roto = {}, False
        try:
            datos = leer_json(ruta)
        except ValueError:
            roto = True
        nuevos = cambio(datos)
        if nuevos is None:
            return
        if roto:
            apartado = ruta.with_name(f"{ruta.name}.{uuid.uuid4().hex}.roto")
            os.replace(ruta, apartado)
            print(t("managents: {fichero} no se entiende; se aparta en {ruta}", fichero=ruta.name, ruta=apartado), file=sys.stderr)
        _escribir(ruta, json.dumps(nuevos, ensure_ascii=False, indent=1) + "\n")


def leer_cabecera(texto):
    """Separa la cabecera `clave: valor` del cuerpo. Devuelve (cabecera, cuerpo)."""
    if not texto.startswith("---\n"):
        return {}, texto
    fin = texto.find("\n---", 3)
    if fin == -1:
        return {}, texto
    cabecera = {}
    for linea in texto[4:fin].splitlines():
        clave, separador, valor = linea.partition(":")
        if separador and clave.strip():
            cabecera[clave.strip()] = valor.strip().strip("\"'")
    cuerpo = texto[fin + 1 :].partition("\n")[2]
    return cabecera, cuerpo.lstrip("\n")


@dataclass
class _Lineas:
    """Las líneas de una nota y lo que son para Markdown, en listas paralelas."""

    crudas: list
    vistas: list  # sin los comentarios; None si la línea no deja nada que ver
    comentario: list  # si es de un comentario que empieza línea, el índice de la que lo abre
    codigo: list  # si es de un bloque de código entre vallas, con ellas
    sin_cerrar: set  # las que empiezan por un `<!--` que no se cierra: se ven, pero en otro programa esconderían lo de debajo

    def sueltas(self):
        """Pares (índice, línea) de las que pueden ser un título, una casilla o un punto: las demás no son nada de eso."""
        for indice, vista in enumerate(self.vistas):
            if vista is not None and self.comentario[indice] is None and not self.codigo[indice]:
                yield indice, vista


def _quitar(trozo, desde, hasta):
    """El texto sin ese trozo, y sin dejar dos espacios donde estaba."""
    antes, despues = trozo[:desde], trozo[hasta:]
    return antes + (despues.lstrip(" ") if antes.endswith(" ") else despues)


def _comentarios_de_parrafo(texto):
    """Dónde empieza y acaba cada comentario de un párrafo. Entre comillas de código, escapado o sin cerrar es texto."""
    hallados, sitio = [], 0
    while signo := _EN_PARRAFO.search(texto, sitio):
        sitio = signo.end()
        if signo.group().startswith("`"):
            cierre = re.compile(rf"(?<!`){signo.group()}(?!`)").search(texto, sitio)
            sitio = cierre.end() if cierre else sitio
        elif signo.group() == "<!--":
            fin = texto.find("-->", signo.start() + 2)  # `<!-->` ya está cerrado
            if fin != -1:
                sitio = fin + 3
                hallados.append((signo.start(), sitio))
    return hallados


def _leer_lineas(crudas):
    """Separa lo que se ve de los comentarios HTML como lo hace Markdown (CommonMark), y no por buscar `<!--` sin más.

    Al principio de una línea, un comentario llega hasta su `-->`, sin salir de la tarea o el punto que lo contiene; en
    medio de un párrafo no sale de él. Si ahí no se cierra, no es un comentario: esconder lo que sigue sería perderlo de
    vista sin aviso. En un bloque de código no hay ninguno.
    """
    total = len(crudas)
    lineas = _Lineas(crudas, [linea.rstrip("\r\n") for linea in crudas], [None] * total, [False] * total, set())
    vistas = lineas.vistas
    puntos = []  # las columnas de los puntos de lista abiertos aquí, de fuera adentro
    valla = None  # la que abrió el bloque de código, y la columna del punto que lo contiene
    indice = 0
    while indice < total:
        linea = vistas[indice]
        if not linea.strip():
            lineas.codigo[indice] = valla is not None
            indice += 1
            continue
        columnas = _columnas(linea)
        if valla and columnas > valla[1]:
            lineas.codigo[indice] = True
            resto = linea.strip()
            if len(resto) >= len(valla[0]) and not resto.strip(valla[0][0]):
                valla = None
            indice += 1
            continue
        valla = None
        while puntos and puntos[-1] >= columnas:
            puntos.pop()
        empieza = 0
        while punto := _PUNTO.match(linea, empieza):
            puntos.append(len(linea[: punto.start(1)].expandtabs(4)))
            empieza = punto.end()
        dentro_de = puntos[-1] if puntos else -1
        empieza += len(linea[empieza:]) - len(linea[empieza:].lstrip())

        if abre := _VALLA.match(linea, empieza):
            valla = (abre.group(1) or abre.group(2), dentro_de)
            lineas.codigo[indice] = True
            indice += 1
            continue

        if linea.startswith("<!--", empieza):
            fin, cierre = indice, linea.find("-->", empieza + 2)
            while cierre == -1 and fin + 1 < total:
                fin += 1
                otra = vistas[fin]
                if otra.strip() and _columnas(otra) <= dentro_de and _EMPIEZA_ALGO.match(otra.lstrip()):
                    break
                cierre = otra.find("-->")
            if cierre != -1:
                ultima = _COMENTARIO.sub("", vistas[fin][cierre + 3 :]).rstrip()
                lineas.comentario[indice : fin + 1] = [indice] * (fin + 1 - indice)
                vistas[indice : fin + 1] = [None] * (fin + 1 - indice)
                vistas[fin] = ultima or None
                vistas[indice] = (linea[:empieza] + (ultima if fin == indice else "")).rstrip()
                indice = fin + 1
                continue
            lineas.sin_cerrar.add(indice)

        fin = indice + 1
        if not _CIERRA_PARRAFO.match(linea, empieza):
            while fin < total and (otra := vistas[fin].strip()) and not _EMPIEZA_ALGO.match(otra) and not otra.startswith("|"):
                fin += 1
        _quitar_de_parrafo(vistas, indice, fin)
        indice = fin
    return lineas


def _quitar_de_parrafo(vistas, desde, hasta):
    if not any("<!--" in vista for vista in vistas[desde:hasta]):
        return
    hallados = _comentarios_de_parrafo("\n".join(vistas[desde:hasta]))
    principio = 0
    for indice in range(desde, hasta):
        linea = vista = vistas[indice]
        for abre, cierra in reversed(hallados):
            if abre < principio + len(linea) and cierra > principio:
                vista = _quitar(vista, max(0, abre - principio), cierra - principio)
        principio += len(linea) + 1
        if vista != linea:
            sangria = _SANGRIA.match(linea).group()
            vistas[indice] = (sangria + vista.lstrip(" \t")).rstrip() if vista.strip() else None


def sin_comentarios(texto):
    """El texto de una nota sin sus comentarios HTML, que es como se enseña."""
    return "\n".join(vista for vista in _leer_lineas(texto.splitlines()).vistas if vista is not None)


def leer_tareas(texto):
    """Las tareas de una nota. El texto de cada una es su primer párrafo entero, en una sola línea, aunque la nota lo parta."""
    casillas = {}
    ambito = ""
    lineas = _leer_lineas(texto.splitlines())
    for indice, linea in lineas.sueltas():
        if linea.startswith("## "):
            ambito = linea[3:].strip()
            continue
        casilla = _CASILLA.match(linea)
        if casilla:
            casillas[indice] = (ambito, casilla.group(2) != " ", casilla.group(4))
    enteras = _enteras(lineas, {indice: primera for indice, (_, _, primera) in casillas.items()})
    return [
        Tarea(
            linea=indice,
            ambito=ambito,
            texto=contenido,
            primera=primera.strip(),
            hecha=hecha,
            auto=bool(_AUTO.search(contenido)),
            revisar=bool(_REVISAR.search(contenido)),
            debajo=debajo,
        )
        for (indice, (ambito, hecha, primera)), (contenido, debajo) in zip(casillas.items(), enteras)
    ]


def marcar_tarea(ruta, linea, texto, hecha):
    """Marca o desmarca la casilla de una tarea.

    La tarea se identifica por su línea y su texto. Si el fichero cambió y la línea ya no
    coincide, se busca por el texto; si no aparece una sola vez, no se escribe nada.
    """
    with en_exclusiva(Path(ruta).parent):
        nota = leer(ruta)
        lineas = nota.splitlines(keepends=True)
        candidatas = [tarea.linea for tarea in leer_tareas(nota) if tarea.texto == texto]
        if linea not in candidatas:
            if len(candidatas) != 1:
                raise TareaNoEncontrada(texto)
            linea = candidatas[0]

        sin_salto = lineas[linea].rstrip("\n")
        salto = lineas[linea][len(sin_salto) :]
        casilla = _CASILLA.match(sin_salto)
        marca = "x" if hecha else " "
        lineas[linea] = f"{casilla.group(1)}{marca}{casilla.group(3)}{casilla.group(4)}{salto}"
        _escribir(ruta, "".join(lineas))


def _columnas(linea):
    return len(_SANGRIA.match(linea).group().expandtabs(4))


def _sangrar_menos(linea, columnas):
    if not columnas:
        return linea
    sangria = _SANGRIA.match(linea).group()
    if sangria.startswith("\t" * (columnas // 4)) and columnas % 4 == 0:
        return linea[columnas // 4 :]
    return " " * max(0, _columnas(linea) - columnas) + linea[len(sangria) :]


def _de_quien_es_cada_linea(lineas, casillas):
    """De cada línea, la de la casilla de su tarea (None si no es de ninguna), y de cada casilla, la de la tarea que la contiene.

    De una tarea es lo que Markdown pinta dentro de ella: lo que va debajo más sangrado, con sus líneas en blanco, y
    el texto pegado que la continúa sin sangrar. Una casilla de dentro es otra tarea, con lo suyo.
    """
    crudas = lineas.crudas
    duenas, madres = [None] * len(crudas), {}
    dentro_de = []  # las tareas que siguen abiertas en este punto, de fuera adentro
    anterior, en_parrafo = None, False
    indice = 0
    while indice < len(crudas):
        linea, fin = crudas[indice], indice + 1
        if not linea.strip():
            en_parrafo, indice = False, fin
            continue
        while fin < len(crudas) and lineas.comentario[fin] == indice:  # un comentario va entero
            fin += 1
        columnas, texto = _columnas(linea), linea.lstrip(" \t")
        if indice in casillas or not en_parrafo or _EMPIEZA_ALGO.match(texto):
            while dentro_de and _columnas(crudas[dentro_de[-1]]) >= columnas:
                dentro_de.pop()
        if indice in casillas:
            madres[indice] = dentro_de[-1] if dentro_de else None
            dentro_de.append(indice)
        duena = dentro_de[-1] if dentro_de else None
        desde = indice if anterior is None or duenas[anterior] != duena else anterior + 1  # con los blancos de en medio
        duenas[desde:fin] = [duena] * (fin - desde)
        en_parrafo = lineas.comentario[indice] is None and not lineas.codigo[indice] and not _CIERRA_PARRAFO.match(texto)
        anterior, indice = fin - 1, fin
    return duenas, madres


def _enteras(lineas, primeras):
    """De cada tarea (o cada punto de una lista), su primer párrafo en una línea y el Markdown que lleva detrás.

    `primeras` da, por el índice de su línea, el texto con el que empieza cada una. Los comentarios no salen.
    """
    duenas, _ = _de_quien_es_cada_linea(lineas, primeras)
    suyas = {indice: [] for indice in primeras}
    for indice, (linea, duena) in enumerate(zip(lineas.vistas, duenas)):
        if duena is not None and duena != indice and linea is not None:
            if duenas[indice - 1] != duena:  # detrás de una subtarea: que no se junte con lo de antes
                suyas[duena].append("")
            suyas[duena].append(linea)
    enteras = []
    for indice, primera in primeras.items():
        resto = suyas[indice]
        parrafo = [primera.strip()]
        while resto and resto[0].strip() and not _EMPIEZA_ALGO.match(resto[0].lstrip()) and not resto[0].lstrip().startswith("|"):
            parrafo.append(resto.pop(0).strip())
        propia = _columnas(lineas.crudas[indice])
        sangria = min((_columnas(linea) for linea in resto if linea.strip() and _columnas(linea) > propia), default=0)
        debajo = "\n".join(_sangrar_menos(linea, sangria).rstrip() for linea in resto).strip("\n")
        enteras.append((" ".join(filter(None, parrafo)), debajo))
    return enteras


def archivar_hechas(carpeta, fecha):
    """Pasa las tareas marcadas de `Tareas.md` al principio de `Tareas-hechas.md`, cada una con las líneas que lleva debajo.

    Una subtarea abierta no se va con la suya: se queda, y sube al sitio de la que la contenía. Devuelve cuántas ha movido.
    """
    carpeta = Path(carpeta)
    with en_exclusiva(carpeta):
        ruta_tareas = carpeta / "Tareas.md"
        texto = leer(ruta_tareas)
        tareas = leer_tareas(texto)
        lineas = texto.splitlines(keepends=True)
        hechas = {
            tarea.linea: [f"- {fecha} · {_CASILLA.match(lineas[tarea.linea].rstrip()).group(4)}\n"] for tarea in tareas if tarea.hecha
        }
        if not hechas:
            return 0

        leidas = _leer_lineas(lineas)
        duenas, madres = _de_quien_es_cada_linea(leidas, {tarea.linea for tarea in tareas})
        suben = {None: 0}  # columnas que pierde cada tarea al irse las que la contienen
        for casilla, madre in madres.items():
            suben[casilla] = suben[madre] + (_columnas(lineas[casilla]) - _columnas(lineas[madre]) if madre in hechas else 0)

        quedan = []
        for indice, (linea, duena) in enumerate(zip(lineas, duenas)):
            if duena not in hechas:
                quedan.append(_sangrar_menos(linea, suben[duena]))
            elif indice != duena:
                suya = _sangrar_menos(linea, _columnas(lineas[duena]))
                if indice in leidas.sin_cerrar:  # así se lee igual, y en Markdown no esconde las archivadas de debajo
                    suya = suya.replace("<!--", "\\<!--", 1)
                hechas[duena].append(suya if suya.endswith("\n") else suya + "\n")

        ruta_hechas = carpeta / "Tareas-hechas.md"
        archivo = leer(ruta_hechas) or t("# Tareas hechas — {carpeta}\n\n", carpeta=carpeta.name)
        if not archivo.endswith("\n"):
            archivo += "\n"
        lineas_archivo = archivo.splitlines(keepends=True)
        destino = next(
            (
                indice
                for indice, linea in _leer_lineas(lineas_archivo).sueltas()
                if linea.startswith("- ")
            ),
            len(lineas_archivo),
        )
        lineas_archivo[destino:destino] = [linea for suyas in hechas.values() for linea in suyas]

        _escribir(ruta_hechas, "".join(lineas_archivo))
        _escribir(ruta_tareas, "".join(quedan))
        return len(hechas)


def leer_hechas(texto):
    """Las tareas de `Tareas-hechas.md`, en el orden del fichero: la más reciente, primero."""
    lineas = _leer_lineas(texto.splitlines())
    encontradas = {indice: hecha for indice, linea in lineas.sueltas() if (hecha := _HECHA.match(linea))}
    enteras = _enteras(lineas, {indice: hecha.group(2) for indice, hecha in encontradas.items()})
    return [Hecha(hecha.group(1) or "", *entera) for hecha, entera in zip(encontradas.values(), enteras)]


def leer_bitacora(texto, limite=None):
    """Entradas de la bitácora en el orden del fichero (la más reciente, primero)."""
    entradas = []
    lineas = _leer_lineas(texto.splitlines())
    titulos = {indice for indice, linea in lineas.sueltas() if linea.startswith("## ")}
    for indice, linea in enumerate(lineas.vistas):
        if linea is None:
            continue
        if indice in titulos:
            if limite is not None and len(entradas) == limite:
                break
            entradas.append(Entrada(titulo=linea[3:].strip(), cuerpo=""))
        elif entradas:
            entradas[-1].cuerpo += linea + "\n"
    for entrada in entradas:
        entrada.cuerpo = entrada.cuerpo.strip("\n")
    return entradas


def anadir_a_bitacora(ruta, entrada, salvo_si=None):
    """Pone una entrada encima de la más reciente. Lo demás del fichero no cambia.

    Con `salvo_si`, no la pone si ese texto ya está en la bitácora.
    """
    ruta = Path(ruta)
    with en_exclusiva(ruta.parent):
        texto = leer(ruta) or t("# Bitácora — {carpeta}\n", carpeta=ruta.parent.name)
        if salvo_si and salvo_si in texto:
            return
        lineas = texto.splitlines(keepends=True)
        for indice, linea in _leer_lineas(lineas).sueltas():
            if linea.startswith("## "):
                lineas.insert(indice, f"{entrada}\n\n")
                break
        else:
            lineas = [texto.rstrip("\n"), f"\n\n{entrada}\n"]
        _escribir(ruta, "".join(lineas))


def seguir_por(cuerpo):
    """Paso siguiente que dejó apuntado una entrada de la bitácora: su primer párrafo en una línea y el Markdown que lleva debajo.

    Los dos vacíos si no apuntó ninguno. Sin párrafo, y con algo debajo, si el campo es solo una lista.
    """
    lineas = _leer_lineas(cuerpo.splitlines())
    for indice, linea in lineas.sueltas():
        if hallado := _SEGUIR_POR.match(linea):
            return _enteras(lineas, {indice: hallado.group(1)})[0]
    return "", ""


def _reglas_de_lecciones(texto):
    """La regla de cada lección (lo que va antes del « — por qué »); el porqué se queda en el fichero."""
    lineas = _leer_lineas(texto.splitlines())
    primeras = {indice: linea for indice, linea in lineas.sueltas() if linea.startswith("- ")}
    return [regla.split(" — ")[0].rstrip() for regla, _ in _enteras(lineas, primeras)]


def lecciones_de(raiz, tope=TOPE_LECCIONES):
    """Lecciones de proceso (`Agente/Lecciones/Proceso.md`): las que valen siempre y viajan en el resumen.

    Las de cada herramienta no van aquí: son skills (`Agente/Skills/`) que el agente invoca cuando las
    necesita. Solo viaja la regla de cada lección; nunca pasa de `tope` caracteres.
    """
    lineas = _reglas_de_lecciones(leer(Path(raiz) / "Agente" / "Lecciones" / f"{LECCIONES_SIEMPRE}.md"))
    if not lineas:
        return ""
    texto = t("## Lecciones de proceso\n\n") + "\n".join(lineas) + "\n"
    if len(texto) > tope:
        texto = texto[:tope].rsplit("\n", 1)[0] + t("\n\n[Recortadas: enteras en `Agente/Lecciones/Proceso.md`]\n")
    return texto


def _repartir(hueco, largos):
    """Cuánto le toca a cada texto: lo suyo si cabe en su parte, y lo que uno no gasta pasa a los más largos."""
    cupos = [0] * len(largos)
    for hechos, indice in enumerate(sorted(range(len(largos)), key=largos.__getitem__)):
        cupos[indice] = min(largos[indice], max(0, hueco) // (len(largos) - hechos))
        hueco -= cupos[indice]
    return cupos


def _recortar(texto, cupo, aviso):
    if len(texto) <= cupo:
        return texto
    return texto[: max(0, cupo - len(aviso))].rstrip() + aviso


def _recortar_tareas(cabecera, lineas, detalles, cupo, ruta):
    """Acorta las más largas: siguen estando todas, que es lo que dice el panel. Lo que llevan debajo (`detalles`)
    se queda con el sitio que dejan sus textos."""
    entero = "".join([cabecera, *(linea + detalle for linea, detalle in zip(lineas, detalles))])
    if len(entero) <= cupo:
        return entero
    aviso = t("\n[Tareas recortadas: enteras, en `{ruta}`]\n", ruta=ruta)
    hueco = cupo - len(cabecera) - len(aviso)
    cupos = _repartir(hueco, [len(linea) for linea in lineas])
    de_debajo = _repartir(hueco - sum(cupos), [len(detalle) for detalle in detalles])
    partes = [cabecera]
    for linea, suyo, detalle, resto in zip(lineas, cupos, detalles, de_debajo):
        partes += [_recortar(linea, suyo, "…\n"), _recortar(detalle, resto, "…\n") if resto > 2 else ""]
    return "".join([*partes, aviso])


def _recortar_entrada(texto, cuerpo, cupo, ruta):
    """Se corta por el final, donde suele estar «Seguir por»: si se queda fuera, se repite tras el aviso. Si no cabe
    en la mitad del sitio, se acorta lo que lleva debajo."""
    aviso = t("\n\n[Entrada recortada: entera, en `{ruta}`]\n", ruta=ruta)
    corto = _recortar(texto, cupo, aviso)
    (paso, debajo), (ya, ya_debajo) = ((suyo, textwrap.indent(resto, "  ")) for suyo, resto in map(seguir_por, (cuerpo, corto)))
    hueco = cupo // 2 - len(paso)
    debajo = _recortar(debajo, hueco, "…") if hueco > 2 else ""
    se_ve = ya == paso and len(ya_debajo) >= len(debajo)
    if not (paso or debajo) or hueco < 0 or se_ve:
        return corto
    repetido = "\n".join(filter(None, [f"- {t('Seguir por')}: {paso}".rstrip(), debajo]))
    return _recortar(texto, cupo, f"{aviso}\n{repetido}\n")


def construir_resumen(nombre, carpeta, reglas, tope=TOPE_RESUMEN, lecciones=""):
    """Texto con el que arranca una sesión: ficha, tareas abiertas, última entrada y reglas.

    Las reglas van siempre enteras: su sitio se aparta antes que ninguno. El resto, hasta `tope` caracteres,
    se lo reparten la ficha, las tareas y la entrada, y ninguna deja sin sitio a las otras; la que no cabe se
    recorta y dice dónde está entera. Solo se pasa de `tope` si las reglas casi lo llenan ellas solas. Las
    `lecciones` van aparte, detrás, con su propio tope (`lecciones_de`), y no restan sitio.
    """
    carpeta = Path(carpeta)
    _, ficha = leer_cabecera(leer(carpeta / "Ficha.md"))
    ficha = ficha.strip("\n") + "\n"
    abiertas = [t for t in leer_tareas(leer(carpeta / "Tareas.md")) if not t.hecha]
    entradas = leer_bitacora(leer(carpeta / "Bitacora.md"), 1)
    reglas = reglas.strip("\n") + "\n"

    presentacion = t(
        "Resumen de arranque de {nombre}, sacado de la bóveda (`{carpeta}`). Ya está cargado: no vuelvas a leer "
        "estas notas.\n", nombre=nombre, carpeta=carpeta)

    primeras = abiertas[:TAREAS_EN_RESUMEN]
    lineas = [f"- [ ] {tarea.texto}\n" for tarea in primeras]
    detalles = [textwrap.indent(tarea.debajo + "\n", "  ") if tarea.debajo else "" for tarea in primeras]
    if abiertas:
        cuantas = (
            t("{primeras} de {abiertas}; el resto, en `Tareas.md`", primeras=len(primeras), abiertas=len(abiertas))
            if len(abiertas) > len(primeras)
            else str(len(abiertas))
        )
        cabecera = t("## Tareas abiertas ({cuantas})\n\n", cuantas=cuantas)
    else:
        cabecera = t("## Tareas abiertas\n\nNinguna.\n")

    entrada = cuerpo = ""
    if entradas:
        cuerpo = entradas[0].cuerpo
        entrada = t("## Última entrada de la bitácora\n\n### {titulo}\n\n{cuerpo}\n", titulo=entradas[0].titulo, cuerpo=cuerpo)

    hueco = tope - len(presentacion) - len(reglas) - 4  # los saltos que separan las cinco partes
    _, para_tareas, para_entrada = _repartir(hueco, [len(ficha), len(cabecera) + sum(map(len, lineas + detalles)), len(entrada)])
    tareas = _recortar_tareas(cabecera, lineas, detalles, para_tareas, carpeta / "Tareas.md")
    entrada = _recortar_entrada(entrada, cuerpo, para_entrada, carpeta / "Bitacora.md")
    aviso = t("\n\n[Ficha recortada: entera, en `{ruta}`]\n", ruta=carpeta / "Ficha.md")
    ficha = _recortar(ficha, hueco - len(tareas) - len(entrada), aviso)

    resumen = "\n".join([presentacion, ficha, tareas, *([entrada] if entradas else []), reglas])
    return resumen.rstrip("\n") + "\n\n" + lecciones if lecciones else resumen
