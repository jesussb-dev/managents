"""Para probar que dos cambios a la vez en un mismo fichero se quedan los dos."""

import contextlib
import threading
from pathlib import Path
from unittest import mock


def a_la_vez(caso, *acciones):
    """En hilos. Tras leer, cada una espera un poco a que lea la otra: sin turno, parten de lo mismo."""
    de_verdad, juntas, errores = Path.read_text, threading.Barrier(len(acciones)), []

    def leer_y_esperar(suya, *argumentos, **opciones):
        try:
            return de_verdad(suya, *argumentos, **opciones)
        finally:
            with contextlib.suppress(threading.BrokenBarrierError):  # la otra espera su turno
                juntas.wait(0.3)

    def lanzar(accion):
        try:
            accion()
        except Exception as error:  # noqa: BLE001
            errores.append(error)

    with mock.patch.object(Path, "read_text", leer_y_esperar):
        hilos = [threading.Thread(target=lanzar, args=(accion,), daemon=True) for accion in acciones]
        for hilo in hilos:
            hilo.start()
        for hilo in hilos:
            hilo.join(5)
    caso.assertEqual(errores, [])
    caso.assertFalse(any(hilo.is_alive() for hilo in hilos), "alguna sigue esperando su turno")
