"""Lee y escribe las notas de un proyecto en la bóveda y construye su resumen de arranque."""

import codecs
import fcntl
import json
import os
import re
import sys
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
_ITEM = re.compile(r"^\s*[-*]\s+")
_SANGRIA = re.compile(r"[ \t]*")
# Lo que en Markdown empieza algo nuevo aunque vaya pegado a un párrafo; cualquier otra línea lo continúa, sin sangrar también.
_EMPIEZA_ALGO = re.compile(r"[-*+](\s|$)|\d{1,9}[.)](\s|$)|#{1,6}(\s|$)|>|<|```|~~~|([-*_][ \t]*){3,}$")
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
    hecha: bool
    auto: bool  # la puede tomar el agente autónomo
    revisar: bool = False  # el agente la dejó hecha en su rama, pendiente de que alguien la revise


@dataclass
class Hecha:
    fecha: str  # vacía si se apuntó a mano sin ella
    texto: str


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


def _comentarios(lineas):
    """De cada línea, el índice de la que abre su comentario HTML (None si está fuera), y el del que no se cierra."""
    abren, abierto = [], None
    for indice, linea in enumerate(lineas):
        if abierto is not None:
            abren.append(abierto)
            if "-->" in linea:
                abierto = None
        elif "<!--" in linea:
            abren.append(indice)
            if "-->" not in linea.split("<!--", 1)[1]:
                abierto = indice
        else:
            abren.append(None)
    return abren, abierto


def _fuera_de_comentarios(lineas):
    """Pares (índice, línea) de las líneas que no están dentro de un comentario HTML."""
    abren, _ = _comentarios(lineas)
    return ((indice, linea) for indice, linea in enumerate(lineas) if abren[indice] is None)


def leer_tareas(texto):
    tareas = []
    ambito = ""
    for indice, linea in _fuera_de_comentarios(texto.splitlines()):
        if linea.startswith("## "):
            ambito = linea[3:].strip()
            continue
        casilla = _CASILLA.match(linea)
        if casilla:
            contenido = casilla.group(4).strip()
            tareas.append(
                Tarea(
                    linea=indice,
                    ambito=ambito,
                    texto=contenido,
                    hecha=casilla.group(2) != " ",
                    auto=bool(_AUTO.search(contenido)),
                    revisar=bool(_REVISAR.search(contenido)),
                )
            )
    return tareas


def marcar_tarea(ruta, linea, texto, hecha):
    """Marca o desmarca la casilla de una tarea.

    La tarea se identifica por su línea y su texto. Si el fichero cambió y la línea ya no
    coincide, se busca por el texto; si no aparece una sola vez, no se escribe nada.
    """
    with en_exclusiva(Path(ruta).parent):
        lineas = leer(ruta).splitlines(keepends=True)

        def es_la_tarea(indice):
            casilla = _CASILLA.match(lineas[indice].rstrip("\n"))
            return bool(casilla) and casilla.group(4).strip() == texto

        if not (0 <= linea < len(lineas) and es_la_tarea(linea)):
            candidatas = [
                indice
                for indice, _ in _fuera_de_comentarios([l.rstrip("\n") for l in lineas])
                if es_la_tarea(indice)
            ]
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


def _de_quien_es_cada_linea(lineas, tareas):
    """De cada línea, la de la casilla de su tarea (None si no es de ninguna), y de cada casilla, la de la tarea que la contiene.

    De una tarea es lo que Markdown pinta dentro de ella: lo que va debajo más sangrado, con sus líneas en blanco, y
    el texto pegado que la continúa sin sangrar. Una casilla de dentro es otra tarea, con lo suyo.
    """
    casillas = {tarea.linea for tarea in tareas}
    abren, sin_cerrar = _comentarios(lineas)
    duenas, madres = [None] * len(lineas), {}
    dentro_de = []  # las tareas que siguen abiertas en este punto, de fuera adentro
    anterior, en_parrafo = None, False
    indice = 0
    while indice < len(lineas):
        linea, fin = lineas[indice], indice + 1
        if not linea.strip():
            en_parrafo, indice = False, fin
            continue
        while fin < len(lineas) and abren[fin] == indice:  # un comentario va entero
            fin += 1
        columnas, texto = _columnas(linea), linea.lstrip(" \t")
        if indice in casillas or not en_parrafo or _EMPIEZA_ALGO.match(texto):
            while dentro_de and _columnas(lineas[dentro_de[-1]]) >= columnas:
                dentro_de.pop()
        if indice in casillas:
            madres[indice] = dentro_de[-1] if dentro_de else None
            dentro_de.append(indice)
        elif dentro_de and abren[indice] is not None:
            # Uno sin cerrar escondería lo que haya debajo allí adonde fuera; uno que abarca cosas de fuera se las llevaría.
            tope = _columnas(lineas[dentro_de[-1]])
            if sin_cerrar == indice or any(
                _columnas(otra) <= tope and _EMPIEZA_ALGO.match(otra.lstrip(" \t")) for otra in lineas[indice + 1 : fin]
            ):
                dentro_de.clear()
        duena = dentro_de[-1] if dentro_de else None
        desde = indice if anterior is None or duenas[anterior] != duena else anterior + 1  # con los blancos de en medio
        duenas[desde:fin] = [duena] * (fin - desde)
        en_parrafo = abren[indice] is None and not _CIERRA_PARRAFO.match(texto)
        anterior, indice = fin - 1, fin
    return duenas, madres


def archivar_hechas(carpeta, fecha):
    """Pasa las tareas marcadas de `Tareas.md` al principio de `Tareas-hechas.md`, cada una con las líneas que lleva debajo.

    Una subtarea abierta no se va con la suya: se queda, y sube al sitio de la que la contenía. Devuelve cuántas ha movido.
    """
    carpeta = Path(carpeta)
    with en_exclusiva(carpeta):
        ruta_tareas = carpeta / "Tareas.md"
        texto = leer(ruta_tareas)
        tareas = leer_tareas(texto)
        hechas = {tarea.linea: [f"- {fecha} · {tarea.texto}\n"] for tarea in tareas if tarea.hecha}
        if not hechas:
            return 0

        lineas = texto.splitlines(keepends=True)
        duenas, madres = _de_quien_es_cada_linea(lineas, tareas)
        suben = {None: 0}  # columnas que pierde cada tarea al irse las que la contienen
        for casilla, madre in madres.items():
            suben[casilla] = suben[madre] + (_columnas(lineas[casilla]) - _columnas(lineas[madre]) if madre in hechas else 0)

        quedan = []
        for indice, (linea, duena) in enumerate(zip(lineas, duenas)):
            if duena not in hechas:
                quedan.append(_sangrar_menos(linea, suben[duena]))
            elif indice != duena:
                suya = _sangrar_menos(linea, _columnas(lineas[duena]))
                hechas[duena].append(suya if suya.endswith("\n") else suya + "\n")

        ruta_hechas = carpeta / "Tareas-hechas.md"
        archivo = leer(ruta_hechas) or t("# Tareas hechas — {carpeta}\n\n", carpeta=carpeta.name)
        if not archivo.endswith("\n"):
            archivo += "\n"
        lineas_archivo = archivo.splitlines(keepends=True)
        destino = next(
            (
                indice
                for indice, linea in _fuera_de_comentarios([l.rstrip("\n") for l in lineas_archivo])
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
    encontradas = (_HECHA.match(linea) for _, linea in _fuera_de_comentarios(texto.splitlines()))
    return [Hecha(hecha.group(1) or "", hecha.group(2).strip()) for hecha in encontradas if hecha]


def leer_bitacora(texto, limite=None):
    """Entradas de la bitácora en el orden del fichero (la más reciente, primero)."""
    entradas = []
    for _, linea in _fuera_de_comentarios(texto.splitlines()):
        if linea.startswith("## "):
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
        for indice, linea in _fuera_de_comentarios([l.rstrip("\n") for l in lineas]):
            if linea.startswith("## "):
                lineas.insert(indice, f"{entrada}\n\n")
                break
        else:
            lineas = [texto.rstrip("\n"), f"\n\n{entrada}\n"]
        _escribir(ruta, "".join(lineas))


def seguir_por(cuerpo):
    """Paso siguiente que dejó apuntado una entrada de la bitácora, o cadena vacía."""
    lineas = cuerpo.splitlines()
    for indice, linea in enumerate(lineas):
        hallado = _SEGUIR_POR.match(linea)
        if not hallado:
            continue
        partes = [hallado.group(1)]
        for siguiente in lineas[indice + 1 :]:
            if not siguiente.strip() or _ITEM.match(siguiente):
                break
            partes.append(siguiente)
        return " ".join(parte.strip() for parte in partes if parte.strip())
    return ""


def _reglas_de_lecciones(texto):
    """La regla de cada lección (lo que va antes del « — por qué »); el porqué se queda en el fichero."""
    lineas = [linea for _, linea in _fuera_de_comentarios(texto.splitlines()) if linea.startswith("- ")]
    return [linea.split(" — ")[0].rstrip() for linea in lineas]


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


def _recortar_tareas(cabecera, lineas, cupo, ruta):
    """Acorta las más largas: siguen estando todas, que es lo que dice el panel."""
    entero = "".join([cabecera, *lineas])
    if len(entero) <= cupo:
        return entero
    aviso = t("\n[Tareas recortadas: enteras, en `{ruta}`]\n", ruta=ruta)
    cupos = _repartir(cupo - len(cabecera) - len(aviso), [len(linea) for linea in lineas])
    return "".join([cabecera, *(_recortar(linea, suyo, "…\n") for linea, suyo in zip(lineas, cupos)), aviso])


def _recortar_entrada(texto, cuerpo, cupo, ruta):
    """Se corta por el final, donde suele estar «Seguir por»: si se queda fuera, se repite tras el aviso."""
    aviso = t("\n\n[Entrada recortada: entera, en `{ruta}`]\n", ruta=ruta)
    corto = _recortar(texto, cupo, aviso)
    paso = seguir_por(cuerpo)
    if not paso or paso in corto or len(paso) > cupo // 2:
        return corto
    return _recortar(texto, cupo, f"{aviso}\n- {t('Seguir por')}: {paso}\n")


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
    _, para_tareas, para_entrada = _repartir(hueco, [len(ficha), len(cabecera) + sum(map(len, lineas)), len(entrada)])
    tareas = _recortar_tareas(cabecera, lineas, para_tareas, carpeta / "Tareas.md")
    entrada = _recortar_entrada(entrada, cuerpo, para_entrada, carpeta / "Bitacora.md")
    aviso = t("\n\n[Ficha recortada: entera, en `{ruta}`]\n", ruta=carpeta / "Ficha.md")
    ficha = _recortar(ficha, hueco - len(tareas) - len(entrada), aviso)

    resumen = "\n".join([presentacion, ficha, tareas, *([entrada] if entradas else []), reglas])
    return resumen.rstrip("\n") + "\n\n" + lecciones if lecciones else resumen
