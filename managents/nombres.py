"""Los nombres que la persona pone a sus sesiones y agentes, por conversación, en `<datos>/nombres.json`.

Mandan sobre el título que pone la herramienta (o la tarea del agente) y no tocan sus registros. Son de la
conversación y no de la pestaña: siguen ahí al cerrarla y reanudar.
"""

import json
import os
import sys
import unicodedata
import uuid
from pathlib import Path

from managents import boveda
from managents.idioma import t

LARGO = 80  # caracteres


def limpiar(texto):
    """En una línea, sin espacios de más ni caracteres de control."""
    seguido = " ".join(texto.split())
    return "".join(letra for letra in seguido if unicodedata.category(letra) != "Cc").strip()


class Nombres:
    def __init__(self, ruta):
        self.ruta = Path(ruta)

    def todos(self):
        """`{sesión: nombre}`, para enseñarlos. Un fichero que no se puede leer es como si no hubiera ninguno."""
        try:
            return self._leer()
        except (OSError, ValueError):
            return {}

    def _leer(self):
        """Los que hay. Solo si no hay fichero son ninguno: si no se puede leer da `OSError`, y si está roto, `ValueError`."""
        try:
            leido = json.loads(self.ruta.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(leido, dict):
            raise ValueError("no es un objeto")
        return {sesion: nombre for sesion, nombre in leido.items() if isinstance(nombre, str) and nombre}

    def de(self, sesion):
        return self.todos().get(sesion, "") if sesion else ""

    def poner(self, sesion, nombre):
        """Con el nombre vacío, se lo quita. Los demás se quedan como estén en el disco, también los que acabe de poner otro
        ManAgents. Si no se pueden leer da `OSError` y no escribe: lo haría encima de todos."""
        self.ruta.parent.mkdir(parents=True, exist_ok=True)  # antes de pedir el turno, que sin carpeta no lo hay
        with boveda.en_exclusiva(self.ruta.parent):
            roto = False
            try:
                todos = self._leer()
            except ValueError:
                todos, roto = {}, True
            if todos.get(sesion, "") == nombre:
                return
            if roto:
                self._apartar()
            if nombre:
                todos[sesion] = nombre
            else:
                del todos[sesion]
            boveda._escribir(self.ruta, json.dumps(todos, ensure_ascii=False, indent=1) + "\n")

    def _apartar(self):
        """El fichero roto, a un lado y entero: quizá se pueda recuperar algo a mano."""
        apartado = self.ruta.with_name(f"{self.ruta.name}.{uuid.uuid4().hex}.roto")
        os.replace(self.ruta, apartado)
        print(t("managents: los nombres de las sesiones no se entienden; se apartan en {ruta}", ruta=apartado), file=sys.stderr)
