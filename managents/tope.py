"""Lo que ejecuta el temporizador del tope de un agente de Claude Code: `python -I -S tope.py <claude> <id> <marca>`.

Lo para con `claude stop` y deja dicho en `<marca>` que lo ha parado él, para que el informe no tenga que deducirlo de lo que
duró la sesión. Solo si seguía en pie: el temporizador también salta con el agente ya parado. Se ejecuta suelto, sin el
paquete y aunque ManAgents esté cerrado. Pase lo que pase con la marca, la orden de pararlo se da.
"""

import contextlib
import json
import os
import subprocess
import sys

ESPERA = 8  # segundos que se le dan a la lista: hasta que contesta, el agente sigue trabajando


def en_pie(claude, identificador):
    """Si hay algo que parar; None si no se puede saber. Al que espera una respuesta sin proceso también se le para."""
    try:
        lista = subprocess.run([claude, "agents", "--json", "--all"], capture_output=True, timeout=ESPERA, check=True).stdout
        return any("pid" in uno or uno.get("state") in ("working", "blocked") for uno in json.loads(lista) if uno.get("id") == identificador)
    except Exception:
        return None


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
    sys.exit(main(*sys.argv[1:]))
