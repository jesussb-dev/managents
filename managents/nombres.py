"""Los nombres que la persona pone a sus sesiones y agentes, por conversación, en `<datos>/nombres.json`.

Mandan sobre el título que pone la herramienta (o la tarea del agente) y no tocan sus registros. Son de la
conversación y no de la pestaña: siguen ahí al cerrarla y reanudar.
"""

import unicodedata
from pathlib import Path

from managents import boveda

LARGO = 80  # caracteres


def limpiar(texto):
    """En una línea, sin espacios de más ni caracteres de control."""
    seguido = " ".join(texto.split())
    return "".join(letra for letra in seguido if unicodedata.category(letra) != "Cc").strip()


def _nombres(leido):
    return {sesion: nombre for sesion, nombre in leido.items() if isinstance(nombre, str) and nombre}


class Nombres:
    def __init__(self, ruta):
        self.ruta = Path(ruta)

    def todos(self):
        """`{sesión: nombre}`, para enseñarlos. Un fichero que no se puede leer es como si no hubiera ninguno."""
        try:
            return _nombres(boveda.leer_json(self.ruta))
        except (OSError, ValueError):
            return {}

    def de(self, sesion):
        return self.todos().get(sesion, "") if sesion else ""

    def poner(self, sesion, nombre):
        """Con el nombre vacío, se lo quita. Los demás no se tocan; si no se pueden leer, da `OSError` y no escribe."""

        def cambio(leido):
            todos = _nombres(leido)
            if todos.get(sesion, "") == nombre:
                return None
            if nombre:
                todos[sesion] = nombre
            else:
                del todos[sesion]
            return todos

        boveda.cambiar_json(self.ruta, cambio)
