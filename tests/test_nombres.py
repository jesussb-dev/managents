"""Ponerle nombre a una sesión: dónde se guarda, dónde se ve y qué pasa cuando la conversación es otra."""

import contextlib
import errno
import io
import json
import multiprocessing
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from managents import boveda, nombres
from tests.test_servidor import ID, OTRO_ID, ConServidor, al_dia


class ElFichero(unittest.TestCase):
    def setUp(self):
        carpeta = tempfile.TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        self.ruta = Path(carpeta.name) / "datos" / "nombres.json"
        self.nombres = nombres.Nombres(self.ruta)

    def test_se_recuerda_se_cambia_y_se_quita(self):
        self.nombres.poner("a", "Portada")
        self.nombres.poner("b", "Pagos")
        self.nombres.poner("a", "Portada nueva")
        self.assertEqual(nombres.Nombres(self.ruta).todos(), {"a": "Portada nueva", "b": "Pagos"})
        self.nombres.poner("a", "")
        self.assertEqual((self.nombres.de("a"), self.nombres.de("b"), self.nombres.de(None)), ("", "Pagos", ""))
        self.assertEqual([uno.name for uno in self.ruta.parent.iterdir()], ["nombres.json"])

    def test_quitar_el_que_no_hay_no_escribe_nada(self):
        self.nombres.poner("a", "")
        self.assertFalse(self.ruta.exists())

    def test_un_fichero_roto_es_como_si_no_hubiera_ninguno(self):
        self.ruta.parent.mkdir()
        for roto in (b"{", b"[]", b"\xff", b'{"a": 3, "b": ""}'):
            with self.subTest(roto=roto):
                self.ruta.write_bytes(roto)
                self.assertEqual(self.nombres.todos(), {})

    def test_si_no_se_puede_leer_no_se_escribe_encima(self):
        self.nombres.poner("a", "Portada")
        antes = self.ruta.read_bytes()
        with mock.patch.object(nombres.Path, "read_text", side_effect=OSError(errno.EMFILE, "demasiados ficheros abiertos")):
            for nombre in ("Pagos", ""):
                with self.subTest(nombre=nombre), self.assertRaises(OSError) as error:
                    self.nombres.poner("a", nombre)
                self.assertEqual(error.exception.errno, errno.EMFILE)
            self.assertEqual(self.nombres.todos(), {})  # para enseñarlos, como si no hubiera
        self.assertEqual(self.ruta.read_bytes(), antes)

    def test_uno_roto_se_aparta_entero_y_se_dice(self):
        self.ruta.parent.mkdir()
        rotos = (b'{"a": "Portada", "b": "Pag', b"[]", b'{"a": "Portada"}\xff')
        for roto in rotos:
            with self.subTest(roto=roto), contextlib.redirect_stderr(io.StringIO()) as dicho:
                self.ruta.write_bytes(roto)
                self.nombres.poner("a", "")  # nada que quitar: no se toca
                self.assertEqual((self.ruta.read_bytes(), dicho.getvalue()), (roto, ""))
                self.nombres.poner("c", "Cola")
                self.assertEqual(self.nombres.todos(), {"c": "Cola"})
                (apartado,) = [uno for uno in self.ruta.parent.glob("*.roto") if uno.read_bytes() == roto]
                self.assertIn(str(apartado), dicho.getvalue())
        self.assertEqual(len(list(self.ruta.parent.glob("*.roto"))), len(rotos))  # ninguno pisa a otro

    def test_el_texto_queda_en_una_linea_y_sin_caracteres_de_control(self):
        self.assertEqual(nombres.limpiar("  La\n portada\t \x1b[31mroja\x07 "), "La portada [31mroja")
        self.assertEqual(nombres.limpiar(" \n "), "")


def _poner_varios(ruta, quien, cuantos, juntos):
    suyos = nombres.Nombres(ruta)
    juntos.wait(10)
    for numero in range(cuantos):
        suyos.poner(f"{quien}-{numero}", "x")


class ALaVez(unittest.TestCase):
    """La web y la aplicación pueden ser dos ManAgents con los mismos datos: ningún nombre se pierde."""

    def setUp(self):
        carpeta = tempfile.TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        self.ruta = Path(carpeta.name) / "datos" / "nombres.json"  # la carpeta no existe: es la primera vez

    def a_la_vez(self, *acciones):
        """En hilos. Tras leer, cada una espera un poco a que lea la otra: sin turno, parten de lo mismo."""
        de_verdad, juntas, errores = nombres.Path.read_text, threading.Barrier(len(acciones)), []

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

        with mock.patch.object(nombres.Path, "read_text", leer_y_esperar):
            hilos = [threading.Thread(target=lanzar, args=(accion,), daemon=True) for accion in acciones]
            for hilo in hilos:
                hilo.start()
            for hilo in hilos:
                hilo.join(5)
        self.assertEqual(errores, [])
        self.assertFalse(any(hilo.is_alive() for hilo in hilos), "alguna sigue esperando su turno")

    def test_los_dos_primeros_se_quedan_aunque_no_haya_carpeta(self):
        uno, otro = nombres.Nombres(self.ruta), nombres.Nombres(self.ruta)
        self.a_la_vez(lambda: uno.poner("a", "Portada"), lambda: otro.poner("b", "Pagos"))
        self.assertEqual(uno.todos(), {"a": "Portada", "b": "Pagos"})

    def test_quitar_uno_no_se_pierde_al_poner_otro(self):
        uno, otro = nombres.Nombres(self.ruta), nombres.Nombres(self.ruta)
        uno.poner("a", "Portada")
        self.a_la_vez(lambda: uno.poner("a", ""), lambda: otro.poner("b", "Pagos"))
        self.assertEqual(uno.todos(), {"b": "Pagos"})

    def test_dos_procesos(self):
        contexto = multiprocessing.get_context("spawn")
        juntos = contexto.Barrier(2)
        procesos = [contexto.Process(target=_poner_varios, args=(self.ruta, quien, 50, juntos), daemon=True) for quien in "ab"]
        for proceso in procesos:
            proceso.start()
        for proceso in procesos:
            proceso.join(30)
        self.assertEqual([proceso.exitcode for proceso in procesos], [0, 0])
        self.assertEqual(len(nombres.Nombres(self.ruta).todos()), 100)

    def test_si_falla_ni_deja_el_temporal_ni_el_turno_cogido(self):
        suyos = nombres.Nombres(self.ruta)
        suyos.poner("a", "Portada")
        with mock.patch.object(boveda.os, "replace", side_effect=PermissionError("x")), self.assertRaises(PermissionError):
            suyos.poner("b", "Pagos")
        self.assertEqual([uno.name for uno in self.ruta.parent.iterdir()], ["nombres.json"])
        self.a_la_vez(lambda: suyos.poner("c", "Cola"))
        self.assertEqual(suyos.todos(), {"a": "Portada", "c": "Cola"})


class ConNombres(ConServidor):
    def abrir(self, **cuerpo):
        estado, datos = self.pedir("POST", "/api/sesion", {"proyecto": "Demo", **cuerpo})
        self.assertEqual(estado, 200)
        return datos["terminal"]

    def nombrar(self, terminal, nombre):
        return self.pedir("POST", "/api/terminal", {"id": terminal["id"], "accion": "nombre", "nombre": nombre})

    def en_la_lista(self):
        _, datos = self.pedir("GET", "/api/proyecto?nombre=Demo")
        return datos["sesiones"][0]["titulo"], datos["planetas"][0]["titulo"]

    def titulo(self):
        return self.abiertas.lista()[-1]["titulo"]


class Sesiones(ConNombres):
    def test_se_ve_en_la_pestana_y_en_la_lista_y_sigue_al_volver_a_abrirla(self):
        automatico = self.en_la_lista()
        terminal = self.abrir(reanudar=ID)
        self.assertEqual((terminal["titulo"], terminal["titulo"]), automatico)
        respuesta = self.flujo()
        self.hasta(respuesta, al_dia)
        self.assertEqual(self.nombrar(terminal, "  La   portada "), (200, {"titulo": "La portada"}))
        self.hasta(respuesta, lambda s: s == {"t": "titulo", "id": terminal["id"], "titulo": "La portada"})
        self.assertEqual(self.en_la_lista(), ("La portada", "La portada"))
        self.pedir("POST", "/api/terminal", {"id": terminal["id"], "accion": "cerrar"})
        otra_vez = self.abrir(reanudar=ID)
        self.assertEqual(otra_vez["titulo"], "La portada")
        # Y al quitárselo, vuelve el suyo: no el nombre con el que se abrió.
        self.assertEqual(self.nombrar(otra_vez, ""), (200, {"titulo": automatico[0]}))
        self.assertEqual(self.en_la_lista(), automatico)

    def test_uno_demasiado_largo_o_que_no_es_texto_se_rechaza(self):
        terminal = self.abrir()
        estado, datos = self.nombrar(terminal, "x" * 81)
        self.assertEqual((estado, datos["error"]), (400, "El nombre no puede pasar de 80 caracteres."))
        for malo in (None, 7, ["x"]):
            with self.subTest(malo=malo):
                self.assertEqual(self.nombrar(terminal, malo)[0], 400)
        self.assertEqual(self.nombrar(terminal, "x" * 80)[0], 200)

    def test_una_terminal_que_ya_no_esta(self):
        estado, datos = self.nombrar({"id": "nada"}, "x")
        self.assertEqual((estado, datos["error"]), (404, "Esa terminal ya no está abierta."))

    def test_si_no_se_puede_guardar_se_dice_y_la_pestana_lo_lleva(self):
        terminal = self.abrir()
        with mock.patch.object(boveda.os, "replace", side_effect=OSError("disco lleno")), mock.patch("sys.stderr"):
            estado, datos = self.nombrar(terminal, "Portada")
        self.assertEqual((estado, datos["error"]), (500, "El nombre vale para esta pestaña, pero no se pudo guardar."))
        self.assertEqual(self.titulo(), "Portada")

    def test_tras_un_clear_la_pestana_deja_el_titulo_de_la_conversacion_de_antes(self):
        terminal = self.abrir(reanudar=ID)
        antes = terminal["titulo"]
        self.panel._publicar_vivo(terminal["id"], {"sesion": ID})
        self.assertEqual(self.titulo(), antes)
        self.panel._publicar_vivo(terminal["id"], {"sesion": OTRO_ID})
        self.assertEqual(self.titulo(), "Demo · 2026-11-12")
        self.assertNotEqual(self.titulo(), antes)
        self.assertEqual(self.panel.nombres.todos(), {})

    def test_el_nombre_puesto_sigue_tras_un_clear_y_es_tambien_el_de_la_nueva(self):
        terminal = self.abrir(reanudar=ID)
        self.nombrar(terminal, "Portada")
        self.panel._publicar_vivo(terminal["id"], {"sesion": OTRO_ID})
        self.assertEqual(self.titulo(), "Portada")
        self.assertEqual(self.panel.nombres.todos(), {ID: "Portada", OTRO_ID: "Portada"})
        # Quitárselo ya no devuelve el título de la conversación anterior.
        self.assertEqual(self.nombrar(terminal, ""), (200, {"titulo": "Demo · 2026-11-12"}))

    def test_al_borrar_la_conversacion_se_olvida_su_nombre(self):
        self.panel.nombres.poner(ID, "Portada")
        self.panel.nombres.poner(OTRO_ID, "Otra")
        self.assertEqual(self.pedir("POST", "/api/borrar", {"proyecto": "Demo", "sesion": ID})[0], 200)
        self.assertEqual(json.loads(self.panel.nombres.ruta.read_text(encoding="utf-8")), {OTRO_ID: "Otra"})

    def test_con_resume_dentro_de_la_herramienta_no_se_pisa_el_nombre_que_ya_tenia_la_otra(self):
        self.panel.nombres.poner(OTRO_ID, "Pagos")
        terminal = self.abrir(reanudar=ID)
        self.nombrar(terminal, "Portada")
        self.panel._publicar_vivo(terminal["id"], {"sesion": OTRO_ID})
        self.assertEqual(self.titulo(), "Pagos")
        self.assertEqual(self.panel.nombres.todos(), {ID: "Portada", OTRO_ID: "Pagos"})


class ElQueProponeElAgente(ConNombres):
    def cerrar(self, terminal):
        self.pedir("POST", "/api/terminal", {"id": terminal["id"], "accion": "cerrar"})

    def test_sale_en_la_pestana_y_en_la_lista_y_sigue_al_volver_a_abrirla(self):
        terminal = self.abrir(reanudar=ID)
        respuesta = self.flujo()
        self.hasta(respuesta, al_dia)
        self.panel.proponer_nombre(terminal["id"], "Corregir la suma")
        self.hasta(respuesta, lambda s: s == {"t": "titulo", "id": terminal["id"], "titulo": "Corregir la suma"})
        self.assertEqual(self.en_la_lista(), ("Corregir la suma", "Corregir la suma"))
        self.assertEqual(self.panel.nombres.todos(), {})
        self.cerrar(terminal)
        self.assertEqual(self.abrir(reanudar=ID)["titulo"], "Corregir la suma")

    def test_el_de_la_persona_manda_y_al_quitarlo_vuelve_el_propuesto(self):
        terminal = self.abrir(reanudar=ID)
        self.nombrar(terminal, "Pagos")
        self.panel.proponer_nombre(terminal["id"], "Otro")
        self.assertEqual((self.titulo(), self.en_la_lista()), ("Pagos", ("Pagos", "Pagos")))
        self.assertEqual(self.nombrar(terminal, ""), (200, {"titulo": "Otro"}))
        self.assertEqual(self.en_la_lista(), ("Otro", "Otro"))

    def test_se_limpia_se_recorta_y_vacio_no_cambia_nada(self):
        terminal = self.abrir(reanudar=ID)
        self.panel.proponer_nombre(terminal["id"], " a\n b\x07 ")
        self.assertEqual(self.titulo(), "a b")
        self.panel.proponer_nombre(terminal["id"], " \n ")
        self.assertEqual(self.titulo(), "a b")
        self.panel.proponer_nombre(terminal["id"], "x" * 500)
        self.assertEqual(self.titulo(), "x" * 80)

    def test_tras_un_clear_no_se_hereda(self):
        terminal = self.abrir(reanudar=ID)
        self.panel.proponer_nombre(terminal["id"], "Corregir la suma")
        self.panel._publicar_vivo(terminal["id"], {"sesion": OTRO_ID})
        self.assertEqual(self.titulo(), "Demo · 2026-11-12")
        self.assertEqual(self.panel.propuestos.todos(), {ID: "Corregir la suma"})

    def test_al_volver_a_una_conversacion_que_ya_lo_tenia_sale_el_suyo(self):
        self.panel.propuestos.poner(OTRO_ID, "Revisar la cola")
        terminal = self.abrir(reanudar=ID)
        self.panel._publicar_vivo(terminal["id"], {"sesion": OTRO_ID})
        self.assertEqual(self.titulo(), "Revisar la cola")

    def test_al_borrar_la_conversacion_se_olvida(self):
        self.panel.propuestos.poner(ID, "Corregir la suma")
        self.assertEqual(self.pedir("POST", "/api/borrar", {"proyecto": "Demo", "sesion": ID})[0], 200)
        self.assertEqual(self.panel.propuestos.todos(), {})

    def test_un_rename_de_la_persona_le_gana_y_el_titulo_con_el_que_se_abrio_no(self):
        self.panel.propuestos.poner(ID, "Corregir la suma")
        (fichero,) = self.configuracion.sesiones.rglob(f"{ID}.jsonl")
        for titulo, sale in (("Demo · 2026-11-12", "Corregir la suma"), ("A mano", "A mano")):
            with self.subTest(titulo=titulo):
                with open(fichero, "a", encoding="utf-8") as registro:
                    registro.write(json.dumps({"type": "custom-title", "customTitle": titulo}) + "\n")
                self.assertEqual(self.en_la_lista(), (sale, sale))
        self.assertEqual(self.abrir(reanudar=ID)["titulo"], "A mano")

    def test_se_le_pide_a_la_que_no_tiene_ninguno(self):
        def se_le_pide(**cuerpo):
            terminal = self.abrir(**cuerpo)
            pide = not self.panel.vigia._seguidas[terminal["id"]].fichero_de_nombre.exists()
            self.cerrar(terminal)
            return pide

        self.assertTrue(se_le_pide())
        self.assertTrue(se_le_pide(reanudar=ID))
        for donde in (self.panel.nombres, self.panel.propuestos):
            donde.poner(ID, "Pagos")
            self.assertFalse(se_le_pide(reanudar=ID))
            donde.poner(ID, "")
        (fichero,) = self.configuracion.sesiones.rglob(f"{ID}.jsonl")
        with open(fichero, "a", encoding="utf-8") as registro:
            registro.write(json.dumps({"type": "custom-title", "customTitle": "A mano"}) + "\n")
        self.assertFalse(se_le_pide(reanudar=ID))

    def test_a_la_que_redacta_la_ficha_o_define_el_proyecto_no_se_le_pide(self):
        with mock.patch.object(self.panel.herramienta, "preparar_ganchos", wraps=self.panel.herramienta.preparar_ganchos) as preparar:
            for abrir in (lambda: self.panel.crear_ficha("SinFicha"), lambda: self.panel.definir_proyecto("Demo")):
                abrir()
                self.assertEqual(preparar.call_args.kwargs, {"con_nombre": True})
                preparar.reset_mock()

    def test_lo_que_escribe_la_sesion_llega_a_su_pestana(self):
        terminal = self.abrir(reanudar=ID)
        (seguida,) = self.panel.vigia._seguidas.values()
        seguida.fichero_de_nombre.write_text("Corregir la suma", encoding="utf-8")
        self.panel.vigia.paso()
        self.assertEqual((terminal["id"], self.titulo()), (self.abiertas.lista()[-1]["id"], "Corregir la suma"))

    def test_una_terminal_que_ya_no_esta_no_guarda_nada(self):
        self.panel.proponer_nombre("nada", "Corregir la suma")
        self.assertEqual(self.panel.propuestos.todos(), {})


if __name__ == "__main__":
    unittest.main()
