"""Los cambios de la rama de un agente, para leerlos junto a su informe: qué ficheros cambió y sus líneas.

Compara dos commits: del que salió la rama y el último del agente (`informe.de_git`). El diff lo interpreta el
servidor, no cada cliente, y se pide fichero a fichero: uno enorme no deja fuera a los demás.
"""

import re
from dataclasses import dataclass, field

from managents import servicios
from managents.idioma import t

MAS_LINEAS = 2000  # de un fichero
LARGO_DE_LINEA = 2000  # caracteres

# Que ni la configuración de la persona ni la del repo cambien lo que se lee ni ejecuten nada.
_COMO = ("-M", "--no-ext-diff", "--no-textconv", "--no-color", "--no-relative", "--submodule=short")
CUENTAS = ("diff", "--numstat", "-z", *_COMO)
_PARCHE = ("--literal-pathspecs", "diff", "-U3", *_COMO)

_TROZO = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)", re.DOTALL)
# Lo que no se ve o cambia el orden en que se lee: con ello, un cambio puede parecer otro.
_INVISIBLE = re.compile("[\x00-\x08\x0a-\x1f\x7f-\x9f\u061c\u200b\u200e\u200f\u2028-\u202e\u2060-\u2069\ufeff]")


class Fallo(Exception):
    """git no pudo comparar los dos commits. El mensaje se enseña tal cual."""


@dataclass
class Cambio:
    """Lo que cambió en un fichero."""

    trozos: list = field(default_factory=list)  # (cabecera, [(tipo, número antes, número ahora, texto)])
    notas: list = field(default_factory=list)  # lo que no son líneas: nuevo, permisos, binario…
    recortado: bool = False


def visible(texto):
    """El texto con lo invisible a la vista: `␍` por un retorno de carro, `⟨U+202E⟩` por uno que da la vuelta al texto."""

    def signo(hallado):
        codigo = ord(hallado.group())
        if codigo < 0x20:
            return chr(0x2400 + codigo)
        return "␡" if codigo == 0x7F else f"⟨U+{codigo:04X}⟩"

    return _INVISIBLE.sub(signo, texto)


def leer_cuentas(salida):
    """(añadidas, quitadas, ruta, ruta de antes) de cada fichero, de `git diff --numstat -z`. Las cuentas son «-» en
    los binarios, y la ruta de antes, None si no cambió de nombre. Lo que siga al último NUL está cortado."""
    trozos = salida.split("\0")[:-1]
    ficheros = []
    while trozos:
        partes = trozos.pop(0).split("\t", 2)
        if len(partes) != 3:
            break
        antes = None
        if not partes[2]:  # renombrado: las dos rutas van detrás
            if len(trozos) < 2:
                break
            antes, partes[2] = trozos.pop(0), trozos.pop(0)
        ficheros.append((*partes, antes))
    return ficheros


def nombre(ruta, antes=None):
    return visible(f"{antes} → {ruta}" if antes else ruta)


def _git(repo, argumentos, ejecutar):
    try:
        resultado = ejecutar(["git", "-C", str(repo), *argumentos])
    except OSError as error:
        raise Fallo(t("no se pudo ejecutar git: {error}", error=error.strerror or error)) from error
    if resultado.codigo is None:
        raise Fallo(t("git no ha contestado a tiempo"))
    if resultado.codigo != 0:
        raise Fallo(servicios.motivo(resultado))
    return resultado.salida


def esta(repo, commit, ejecutar=servicios.ejecutar):
    """Si el repo todavía tiene ese commit."""
    try:
        _git(repo, ("cat-file", "-e", f"{commit}^{{commit}}"), ejecutar)
    except Fallo:
        return False
    return True


def ficheros(repo, base, punta, ejecutar=servicios.ejecutar):
    return leer_cuentas(_git(repo, (*CUENTAS, base, punta), ejecutar))


def commits(repo, base, punta, ejecutar=servicios.ejecutar):
    return int(_git(repo, ("rev-list", "--count", f"{base}..{punta}"), ejecutar))


def de_fichero(repo, base, punta, ruta, antes=None, ejecutar=servicios.ejecutar):
    # De un renombrado, las dos rutas: con la nueva sola sale como un fichero entero.
    rutas = [antes, ruta] if antes else [ruta]
    salida = _git(repo, (*_PARCHE, base, punta, "--", *rutas), ejecutar)
    cambio = leer_parche(salida)
    if len(salida.encode("utf-8")) >= servicios.LECTURA_MAXIMA:
        cambio.recortado = True
    return cambio


def leer_parche(salida):
    """El `Cambio` de un parche de un solo fichero. Cada trozo se lee contando las líneas que anuncia: una quitada que
    empieza por `-- ` se escribe como la cabecera de un fichero."""
    # Solo por saltos de línea: dentro de una puede haber retornos de carro o saltos de página.
    lineas = salida.split("\n")
    if lineas[-1] == "":
        lineas.pop()
    cambio = Cambio()
    i = 0
    while i < len(lineas) and not _TROZO.fullmatch(lineas[i]):
        i += 1
    cabecera, leidas = lineas[:i], 0
    while i < len(lineas):
        hallado = _TROZO.fullmatch(lineas[i])
        if not hallado:
            break
        i += 1
        antes, ahora = int(hallado[1]), int(hallado[3])
        quedan_antes, quedan_ahora = (int(cuantas) if cuantas else 1 for cuantas in (hallado[2], hallado[4]))
        trozo = []
        cambio.trozos.append((visible(hallado[5]), trozo))
        while i < len(lineas) and (quedan_antes or quedan_ahora or lineas[i].startswith("\\")):
            if leidas >= MAS_LINEAS:
                cambio.recortado = True
                return _con_notas(cambio, cabecera)
            # Una línea vacía del contexto puede venir sin su espacio (`diff.suppressBlankEmpty`).
            tipo, texto = lineas[i][:1] or " ", lineas[i][1:]
            i += 1
            if tipo == "\\":
                trozo.append(("\\", None, None, t("Sin salto de línea al final")))
                continue
            if len(texto) > LARGO_DE_LINEA:
                texto = texto[:LARGO_DE_LINEA] + "…"
                cambio.recortado = True
            de_antes, de_ahora = tipo != "+", tipo != "-"
            trozo.append((tipo, antes if de_antes else None, ahora if de_ahora else None, visible(texto)))
            antes, quedan_antes = antes + de_antes, quedan_antes - de_antes
            ahora, quedan_ahora = ahora + de_ahora, quedan_ahora - de_ahora
            leidas += 1
        if quedan_antes or quedan_ahora:  # `ejecutar` cortó la salida
            cambio.recortado = True
    return _con_notas(cambio, cabecera)


def _con_notas(cambio, cabecera):
    def tras(principio):
        return next((linea[len(principio) :] for linea in cabecera if linea.startswith(principio)), None)

    nuevo, borrado = tras("new file mode "), tras("deleted file mode ")
    antes, ahora = tras("old mode "), tras("new mode ")
    binario = tras("Binary files ") is not None
    if nuevo:
        cambio.notas.append(t("Fichero nuevo."))
    if borrado:
        cambio.notas.append(t("Fichero borrado."))
    if tras("rename to ") is not None:
        cambio.notas.append(t("Cambia de nombre."))
    if antes and ahora:
        cambio.notas.append(t("Cambian sus permisos: {antes} → {ahora}.", antes=antes, ahora=ahora))
    if nuevo == "100755":
        cambio.notas.append(t("Se puede ejecutar."))
    if "120000" in (nuevo, borrado):
        cambio.notas.append(t("Es un enlace simbólico: su contenido es adónde apunta."))
    if binario:
        cambio.notas.append(t("Git lo trata como binario: no hay líneas que enseñar."))
    elif not cambio.trozos and (nuevo or borrado):
        cambio.notas.append(t("Está vacío."))
    elif not cambio.trozos and not cambio.notas:
        cambio.notas.append(t("Git no da ninguna línea de este fichero."))
    return cambio
