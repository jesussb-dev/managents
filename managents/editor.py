"""Con qué se abren las notas de un proyecto: la clave `editor` de la configuración.

Es un enlace, que abre el navegador o la aplicación, o una orden, que ejecuta este servidor. La orden sale
siempre de la configuración, nunca del navegador.
"""

import re
import subprocess
import threading
from urllib.parse import quote

from managents.idioma import t

RUTA = "{ruta}"  # donde va la nota que se abre
OBSIDIAN = "obsidian://open?path={ruta}"
ESPERA = 5  # segundos que se espera a `xdg-mime`
# Los que ejecutarían algo en la página, y `file:`, que el navegador no abre desde una.
_VETADOS = ("javascript", "data", "vbscript", "blob", "file")


class Invalido(ValueError):
    pass


class NoSeAbre(Exception):
    pass


def definir(crudo):
    """El valor de `editor` ya comprobado: un enlace, una orden o None."""
    if crudo is None:
        return None
    if isinstance(crudo, str):
        esquema = _esquema(crudo)
        if not esquema:
            raise Invalido(t("«editor» no es un enlace: «{crudo}». Si es una orden, ponla en una lista, como [\"kate\", \"{{ruta}}\"]", crudo=crudo))
        if esquema in _VETADOS:
            raise Invalido(t("«editor» no admite enlaces {esquema}:", esquema=esquema))
        con_ruta = RUTA in crudo
    elif isinstance(crudo, list) and crudo and all(isinstance(parte, str) for parte in crudo) and crudo[0]:
        con_ruta = any(RUTA in parte for parte in crudo[1:])
    else:
        raise Invalido(t("«editor» debe ser un enlace entre comillas o una orden en una lista de textos"))
    if not con_ruta:
        raise Invalido(t("«editor» debe llevar {ruta}, donde va la nota que se abre (en una orden, detrás del programa)"))
    return crudo


def _esquema(enlace):
    encontrado = re.match(r"([a-z][a-z0-9+.-]*):", enlace, re.IGNORECASE)
    return encontrado[1].lower() if encontrado else ""


def detectar(ejecutar=subprocess.run):
    """Sin nada en la configuración: Obsidian, si el sistema sabe abrir sus enlaces; si no, None."""
    try:
        hecho = ejecutar(["xdg-mime", "query", "default", "x-scheme-handler/obsidian"], capture_output=True, text=True, timeout=ESPERA)
    except (OSError, UnicodeDecodeError, subprocess.TimeoutExpired):
        return None
    return OBSIDIAN if hecho.stdout.strip() else None


def boton(editor, fichero):
    """Lo que pintan la web y la aplicación: el texto y el enlace, que es None si lo abre `abrir`."""
    if editor is None:
        return None
    if not isinstance(editor, str):
        return {"texto": t("Abrir las notas"), "enlace": None}
    texto = t("Abrir en Obsidian") if _esquema(editor) == "obsidian" else t("Abrir las notas")
    return {"texto": texto, "enlace": editor.replace(RUTA, quote(str(fichero)))}


def abrir(orden, fichero, lanzar=subprocess.Popen, espera=1.0):
    """Ejecuta la orden con la nota y vuelve sin esperar a que se cierre. Solo espera un momento, por si no llega a abrirse."""
    programa = orden[0]
    try:
        proceso = lanzar(
            [parte.replace(RUTA, str(fichero)) for parte in orden],
            cwd=str(fichero.parent),
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as error:
        raise NoSeAbre(t("No se pudo abrir «{programa}»: {error}", programa=programa, error=error.strerror or error)) from error
    try:
        codigo = proceso.wait(timeout=espera)
    except subprocess.TimeoutExpired:
        # Sigue abierto. Alguien tiene que recogerlo cuando se cierre, o queda como zombi.
        threading.Thread(target=proceso.wait, daemon=True).start()
        return
    if codigo:
        raise NoSeAbre(t("«{programa}» acabó con el código {codigo} nada más abrirlo.", programa=programa, codigo=codigo))
