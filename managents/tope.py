"""Lo que ejecuta el temporizador del tope de un agente de Claude Code: `python -I -S tope.py <claude> <id> <marca>`.

Lo para con `claude stop` y deja dicho en `<marca>` que lo ha parado él, para que el informe no tenga que deducirlo de lo que
duró la sesión. Solo si seguía en pie: el temporizador también salta con el agente ya parado. Se ejecuta suelto, sin el
paquete y aunque ManAgents esté cerrado. Pase lo que pase con la marca, la orden de pararlo se da.

Con `--provisional <claude> <worktree> <nombre> <carpeta de las marcas>` es el tope que se pone antes de lanzarlo, cuando aún no
tiene identificador: lo busca por su worktree y el nombre de su sesión. Solo salta si ManAgents se cerró antes de cambiarlo por
el suyo, o si no supo si se había lanzado.
"""

import contextlib
import json
import os
import re
import subprocess
import sys
import time

ESPERA = 8  # segundos que se le dan a la lista: hasta que contesta, el agente sigue trabajando
INTENTOS = 40  # sin identificador no se le puede parar a ciegas: si la lista no contesta, se insiste unos diez minutos
PAUSA = 15

_ID = re.compile(r"[0-9a-f]{8}")


def unidad(identificador):
    return f"managents-tope-{identificador}"


def _lista(claude):
    return json.loads(subprocess.run([claude, "agents", "--json", "--all"], capture_output=True, timeout=ESPERA, check=True).stdout)


def _sigue(uno):
    """Si hay algo que parar. Al que espera una respuesta sin proceso también se le para."""
    return "pid" in uno or uno.get("state") in ("working", "blocked")


def en_pie(claude, identificador):
    """Si ese agente sigue en pie; None si no se puede saber."""
    try:
        return any(_sigue(uno) for uno in _lista(claude) if uno.get("id") == identificador)
    except Exception:
        return None


def _es_el_lanzado(uno, worktree, nombre):
    """Las dos cosas: en su worktree la persona puede haber abierto otra sesión, y el nombre lleva la tarea recortada."""
    carpeta = os.path.realpath(str(uno.get("cwd") or "/"))
    return (
        uno.get("kind") == "background" and uno.get("name") == nombre and bool(_ID.fullmatch(str(uno.get("id"))))
        and os.path.commonpath([carpeta, worktree]) == worktree
    )


def _tiene_el_suyo(identificador):
    try:
        return subprocess.run(["systemctl", "--user", "is-active", "--quiet", f"{unidad(identificador)}.timer"], timeout=ESPERA, check=False).returncode == 0
    except Exception:
        return False


def provisional(claude, worktree, nombre, marcas):
    """Para al agente que se lanzó así y se quedó sin su tope. Que no esté, o que ya no siga, no es un fallo."""
    worktree = os.path.realpath(worktree)
    for intento in range(INTENTOS):
        if intento:
            time.sleep(PAUSA)
        try:
            suyos = [uno["id"] for uno in _lista(claude) if _es_el_lanzado(uno, worktree, nombre) and _sigue(uno)]
            if not any([main(claude, suyo, os.path.join(marcas, f"{suyo}.tope")) for suyo in suyos if not _tiene_el_suyo(suyo)]):
                return 0
        except Exception:  # la lista no contesta
            continue
    return 1


def main(claude, identificador, marca):
    seguia = en_pie(claude, identificador)
    codigo = subprocess.run([claude, "stop", identificador], check=False).returncode
    with contextlib.suppress(OSError):
        if seguia is None:
            os.unlink(marca)  # no consta: el informe lo deduce, como cuando no había marca
        elif seguia and codigo == 0:
            with open(marca, "w", encoding="utf-8") as fichero:
                fichero.write("salto\n")
    return codigo


if __name__ == "__main__":
    sys.exit(provisional(*sys.argv[2:]) if sys.argv[1] == "--provisional" else main(*sys.argv[1:]))
