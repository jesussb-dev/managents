"""Las pestañas con un agente dentro: su tope se renueva mientras sigan abiertas."""

import contextlib
import io
import threading
import unittest

from managents.adjuntados import Adjuntados


class Renovar(unittest.TestCase):
    def setUp(self):
        self.vivas, self.renovados = {"t1", "t2"}, []
        self.adjuntados = Adjuntados(lambda terminal: terminal in self.vivas, cada=None)
        self.addCleanup(self.adjuntados.parar)

    def seguir(self, terminal):
        self.adjuntados.seguir(terminal, lambda: self.renovados.append(terminal))

    def test_cada_vuelta_renueva_los_que_siguen_abiertos(self):
        self.seguir("t1")
        self.seguir("t2")
        self.adjuntados.paso()
        self.adjuntados.paso()
        self.assertEqual(self.renovados, ["t1", "t2"] * 2)

    def test_al_que_sale_por_su_cuenta_se_le_renueva_una_ultima_vez(self):
        self.seguir("t1")
        self.vivas.clear()  # Ctrl+Z: la pestaña sigue ahí, terminada
        self.adjuntados.paso()
        self.adjuntados.paso()
        self.assertEqual(self.renovados, ["t1"])

    def test_soltarlo_lo_renueva_una_ultima_vez_y_ya_no_mas(self):
        self.seguir("t1")
        self.adjuntados.soltar("t1")
        self.adjuntados.paso()
        self.adjuntados.soltar("t1")
        self.adjuntados.soltar("no-es-de-un-agente")
        self.assertEqual(self.renovados, ["t1"])

    def test_que_uno_falle_no_deja_sin_renovar_a_los_demas(self):
        def falla():
            raise RuntimeError("no contesta")

        self.adjuntados.seguir("t1", falla)
        self.seguir("t2")
        with contextlib.redirect_stderr(io.StringIO()) as dicho:
            self.adjuntados.paso()
            self.adjuntados.soltar("t1")
        self.assertEqual(self.renovados, ["t2"])
        self.assertEqual(dicho.getvalue().count("RuntimeError: no contesta"), 2)

    def test_el_hilo_da_las_vueltas_solo_y_se_para(self):
        dos = threading.Semaphore(0)
        adjuntados = Adjuntados(lambda terminal: True, cada=0.01)
        adjuntados.seguir("t1", dos.release)
        self.assertTrue(dos.acquire(timeout=5) and dos.acquire(timeout=5))
        adjuntados.parar()
        self.assertFalse(adjuntados.en_marcha)


if __name__ == "__main__":
    unittest.main()
