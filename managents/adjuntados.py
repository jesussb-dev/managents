"""Las pestañas del panel que tienen dentro a un agente lanzado por ManAgents.

El tope de tiempo es para quien trabaja sin nadie delante. Con la persona dentro se renueva a cada vuelta; al cerrar
la pestaña, o al salir de la sesión, una última vez: le queda el tope entero. Aquí solo se renueva, no se quita: si
ManAgents se cierra, el último sigue contando en systemd.
"""

import threading
import traceback

CADA = 30  # segundos entre dos vueltas: por debajo del tope más corto que se puede configurar, un minuto


class Adjuntados:
    """`viva(terminal)` dice si esa pestaña sigue con la sesión dentro. `paso` es una vuelta del hilo; sin `cada`, no hay hilo."""

    def __init__(self, viva, cada=CADA):
        self._viva = viva
        self._cada = cada
        self._cerrojo = threading.Lock()
        self._seguidos = {}  # terminal → cómo se renueva el tope de su agente
        self._fin = threading.Event()
        self._hilo = None

    @property
    def en_marcha(self):
        return self._hilo is not None and self._hilo.is_alive()

    def seguir(self, terminal, renovar):
        with self._cerrojo:
            self._seguidos[terminal] = renovar
            if self._hilo is None and self._cada:
                self._hilo = threading.Thread(target=self._vigilar, name="topes-de-agentes", daemon=True)
                self._hilo.start()

    def paso(self):
        with self._cerrojo:
            seguidos = list(self._seguidos.items())
        for terminal, renovar in seguidos:
            if self._viva(terminal):
                self._renovar(renovar)
            else:
                self.soltar(terminal)

    def soltar(self, terminal):
        """Deja de seguirla y renueva por última vez. No pasa nada si no era la de un agente o ya se soltó."""
        with self._cerrojo:
            renovar = self._seguidos.pop(terminal, None)
        if renovar:
            self._renovar(renovar)

    @staticmethod
    def _renovar(renovar):
        try:
            renovar()
        except Exception:  # el tope de antes sigue contando: se vuelve a intentar en la próxima vuelta
            traceback.print_exc()

    def _vigilar(self):
        while not self._fin.wait(self._cada):
            self.paso()

    def parar(self):
        self._fin.set()
        if self._hilo and self._hilo is not threading.current_thread():
            self._hilo.join(1)
