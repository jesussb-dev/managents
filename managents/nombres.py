"""Los nombres que la persona pone a sus sesiones y agentes, por conversación, en `<datos>/nombres.json`.

Mandan sobre el título que pone la herramienta (o la tarea del agente) y no tocan sus registros. Son de la
conversación y no de la pestaña: siguen ahí al cerrarla y reanudar.
"""

import json
import os
import threading
import unicodedata
from pathlib import Path

LARGO = 80  # caracteres


def limpiar(texto):
    """En una línea, sin espacios de más ni caracteres de control."""
    seguido = " ".join(texto.split())
    return "".join(letra for letra in seguido if unicodedata.category(letra) != "Cc").strip()


class Nombres:
    def __init__(self, ruta):
        self.ruta = Path(ruta)
        self._cierre = threading.Lock()

    def todos(self):
        """`{sesión: nombre}`. Un fichero que no se puede leer es como si no hubiera ninguno."""
        try:
            leido = json.loads(self.ruta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(leido, dict):
            return {}
        return {sesion: nombre for sesion, nombre in leido.items() if isinstance(nombre, str) and nombre}

    def de(self, sesion):
        return self.todos().get(sesion, "") if sesion else ""

    def poner(self, sesion, nombre):
        """Con el nombre vacío, se lo quita."""
        with self._cierre:
            todos = self.todos()
            if todos.get(sesion, "") == nombre:
                return
            if nombre:
                todos[sesion] = nombre
            else:
                del todos[sesion]
            self.ruta.parent.mkdir(parents=True, exist_ok=True)
            provisional = self.ruta.with_name(f"{self.ruta.name}.{os.getpid()}.tmp")
            provisional.write_text(json.dumps(todos, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
            os.replace(provisional, self.ruta)
