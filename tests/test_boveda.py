import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
from pathlib import Path

from managents import alta, baja, boveda

FICHA = """---
proyecto: Demo
resumen: Un proyecto: con dos puntos
ruta: /tmp/demo
estado: activo
---

# Demo

## Qué es

Una cosa de prueba.
"""

TAREAS = """# Tareas — Demo

<!-- Solo tareas abiertas, una línea por tarea:
     - [ ] ejemplo que no es una tarea -->

## Desarrollo

- [ ] Primera
- [x] Segunda, ya hecha
- [ ] Tercera #auto

## Producción

- [ ] Cuarta
"""

BITACORA = """# Bitácora — Demo

<!-- Una entrada por sesión, la más reciente arriba. -->

## 2026-11-12 · Segunda sesión

- Hecho: lo segundo
- Seguir por: `fichero.py`

## 2026-11-10 · Primera sesión

- Hecho: lo primero
"""

REGLAS = "# Reglas de uso de la bóveda\n\nBusca primero en la bóveda.\n"


class CarpetaTemporal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.carpeta = Path(tmp.name)

    def escribir(self, nombre, texto):
        ruta = self.carpeta / nombre
        ruta.write_text(texto, encoding="utf-8")
        return ruta


class LeerCabecera(unittest.TestCase):
    def test_separa_los_campos_del_cuerpo(self):
        cabecera, cuerpo = boveda.leer_cabecera(FICHA)
        self.assertEqual(
            cabecera,
            {
                "proyecto": "Demo",
                "resumen": "Un proyecto: con dos puntos",
                "ruta": "/tmp/demo",
                "estado": "activo",
            },
        )
        self.assertTrue(cuerpo.startswith("# Demo\n"))
        self.assertNotIn("ruta:", cuerpo)

    def test_sin_cabecera_devuelve_el_texto_entero(self):
        cabecera, cuerpo = boveda.leer_cabecera("# Solo título\n")
        self.assertEqual(cabecera, {})
        self.assertEqual(cuerpo, "# Solo título\n")


class LeerTareas(unittest.TestCase):
    def test_lee_ambito_estado_y_linea_de_cada_tarea(self):
        tareas = boveda.leer_tareas(TAREAS)
        self.assertEqual(
            [(t.linea, t.ambito, t.texto, t.hecha, t.auto) for t in tareas],
            [
                (7, "Desarrollo", "Primera", False, False),
                (8, "Desarrollo", "Segunda, ya hecha", True, False),
                (9, "Desarrollo", "Tercera #auto", False, True),
                (13, "Producción", "Cuarta", False, False),
            ],
        )

    def test_una_tarea_que_el_agente_dejo_para_revisar_lo_dice_y_ya_no_es_para_el(self):
        (tarea,) = boveda.leer_tareas("- [ ] Tercera #revisar → rama `worktree-auto-tercera`\n")
        self.assertEqual((tarea.revisar, tarea.auto), (True, False))
        (otra,) = boveda.leer_tareas("- [ ] Revisar los #revisarlos pendientes #auto\n")
        self.assertEqual((otra.revisar, otra.auto), (False, True))

    def test_la_casilla_de_ejemplo_del_comentario_no_es_una_tarea(self):
        textos = [t.texto for t in boveda.leer_tareas(TAREAS)]
        self.assertNotIn("ejemplo que no es una tarea -->", textos)
        self.assertEqual(len(textos), 4)


class MarcarTarea(CarpetaTemporal):
    def test_marca_solo_la_linea_indicada(self):
        ruta = self.escribir("Tareas.md", TAREAS)
        boveda.marcar_tarea(ruta, 7, "Primera", True)
        self.assertEqual(
            ruta.read_text(encoding="utf-8"),
            TAREAS.replace("- [ ] Primera", "- [x] Primera"),
        )

    def test_desmarca_una_tarea_hecha(self):
        ruta = self.escribir("Tareas.md", TAREAS)
        boveda.marcar_tarea(ruta, 8, "Segunda, ya hecha", False)
        self.assertIn("- [ ] Segunda, ya hecha\n", ruta.read_text(encoding="utf-8"))

    def test_encuentra_la_tarea_por_su_texto_si_la_linea_se_ha_movido(self):
        movido = TAREAS.replace("## Desarrollo\n", "## Desarrollo\n\n- [ ] Nueva arriba\n")
        ruta = self.escribir("Tareas.md", movido)
        boveda.marcar_tarea(ruta, 7, "Primera", True)
        texto = ruta.read_text(encoding="utf-8")
        self.assertIn("- [x] Primera\n", texto)
        self.assertIn("- [ ] Nueva arriba\n", texto)

    def test_no_escribe_nada_si_la_tarea_ya_no_existe(self):
        ruta = self.escribir("Tareas.md", TAREAS)
        with self.assertRaises(boveda.TareaNoEncontrada):
            boveda.marcar_tarea(ruta, 7, "Una que borraron", True)
        self.assertEqual(ruta.read_text(encoding="utf-8"), TAREAS)


class ArchivarHechas(CarpetaTemporal):
    def test_mueve_las_hechas_al_principio_de_tareas_hechas_con_la_fecha(self):
        self.escribir("Tareas.md", TAREAS)
        hechas = self.escribir(
            "Tareas-hechas.md",
            "# Tareas hechas — Demo\n\n<!-- La más reciente arriba. -->\n\n- 2026-11-01 · Una antigua\n",
        )
        movidas = boveda.archivar_hechas(self.carpeta, "2026-11-12")
        self.assertEqual(movidas, 1)
        self.assertNotIn("Segunda, ya hecha", (self.carpeta / "Tareas.md").read_text(encoding="utf-8"))
        self.assertEqual(
            hechas.read_text(encoding="utf-8"),
            "# Tareas hechas — Demo\n\n<!-- La más reciente arriba. -->\n\n"
            "- 2026-11-12 · Segunda, ya hecha\n- 2026-11-01 · Una antigua\n",
        )

    def test_deja_intactas_las_tareas_abiertas(self):
        self.escribir("Tareas.md", TAREAS)
        boveda.archivar_hechas(self.carpeta, "2026-11-12")
        self.assertEqual(
            (self.carpeta / "Tareas.md").read_text(encoding="utf-8"),
            TAREAS.replace("- [x] Segunda, ya hecha\n", ""),
        )

    def test_sin_tareas_hechas_no_toca_ningun_fichero(self):
        abiertas = TAREAS.replace("- [x]", "- [ ]")
        self.escribir("Tareas.md", abiertas)
        self.assertEqual(boveda.archivar_hechas(self.carpeta, "2026-11-12"), 0)
        self.assertFalse((self.carpeta / "Tareas-hechas.md").exists())

    def archivar(self, tareas):
        """Lo que queda en `Tareas.md` y lo que llega a `Tareas-hechas.md`, sin su título."""
        ruta = self.escribir("Tareas.md", tareas)
        self.escribir("Tareas-hechas.md", "# Hechas\n\n")
        boveda.archivar_hechas(self.carpeta, "2026-11-12")
        hechas = (self.carpeta / "Tareas-hechas.md").read_text(encoding="utf-8")
        return ruta.read_text(encoding="utf-8"), hechas.removeprefix("# Hechas\n\n")

    def test_cada_tarea_se_va_con_las_lineas_que_lleva_debajo(self):
        self.assertEqual(
            self.archivar(
                "- [ ] Arriba\n  de arriba\n- [x] Una\n  detalle\n  - nota\n    - más adentro\n- [ ] Medio\n  de medio\n- [x] Otra\n\tcon tabulador\n"
            ),
            (
                "- [ ] Arriba\n  de arriba\n- [ ] Medio\n  de medio\n",
                "- 2026-11-12 · Una\n  detalle\n  - nota\n    - más adentro\n- 2026-11-12 · Otra\n\tcon tabulador\n",
            ),
        )

    def test_lo_que_lleva_detras_de_una_linea_en_blanco_tambien_es_suyo(self):
        self.assertEqual(
            self.archivar("- [x] Una\n\n  otro párrafo\n\n- [ ] Abajo\n\n## Otros\n"),
            ("\n- [ ] Abajo\n\n## Otros\n", "- 2026-11-12 · Una\n\n  otro párrafo\n"),
        )

    def test_el_texto_que_la_continua_sin_sangrar_tambien_es_suyo(self):
        self.assertEqual(
            self.archivar("- [x] Una que\nsigue aquí\n- [ ] Abajo\n"), ("- [ ] Abajo\n", "- 2026-11-12 · Una que\nsigue aquí\n")
        )

    def test_lo_que_va_pegado_pero_no_es_suyo_se_queda(self):
        for ajena in ("## Otros", "- una nota", "1. un paso", "> una cita", "---", "```", "<!-- un comentario -->", "\nun párrafo"):
            with self.subTest(ajena):
                self.assertEqual(self.archivar(f"- [x] Una\n{ajena}\n"), (f"{ajena}\n", "- 2026-11-12 · Una\n"))

    def test_un_texto_sin_sangrar_solo_la_continua_si_va_pegado_a_un_parrafo_suyo(self):
        for suyo in ("  ```\n  código\n  ```\n", "  <!-- nota -->\n", "  ```\n  sin cerrar\n"):
            with self.subTest(suyo):
                self.assertEqual(self.archivar(f"- [x] Una\n{suyo}de nadie\n"), ("de nadie\n", f"- 2026-11-12 · Una\n{suyo}"))

    def test_una_subtarea_abierta_se_queda_y_sube_al_sitio_de_la_suya(self):
        self.assertEqual(
            self.archivar(
                "- [ ] Arriba\n- [x] Madre\n  - [ ] Hija\n    de la hija\n    - [ ] Nieta\n  - de la madre\n- [ ] Abajo\n"
            ),
            (
                "- [ ] Arriba\n- [ ] Hija\n  de la hija\n  - [ ] Nieta\n- [ ] Abajo\n",
                "- 2026-11-12 · Madre\n  - de la madre\n",
            ),
        )

    def test_una_subtarea_abierta_sube_solo_hasta_la_que_sigue_abierta(self):
        self.assertEqual(
            self.archivar("- [ ] Abuela\n\t- [x] Madre\n\t\t- [ ] Hija\n\t\t\tsuyo\n"),
            ("- [ ] Abuela\n\t- [ ] Hija\n\t\tsuyo\n", "- 2026-11-12 · Madre\n"),
        )
        self.assertEqual(
            self.archivar("- [x] Abuela\n  - [x] Madre\n    - [ ] Hija\n"),
            ("- [ ] Hija\n", "- 2026-11-12 · Abuela\n- 2026-11-12 · Madre\n"),
        )

    def test_una_subtarea_hecha_se_va_con_lo_suyo_y_deja_lo_de_la_abierta(self):
        self.assertEqual(
            self.archivar("- [ ] Madre\n  - [x] Hija\n    de la hija\n  - de la madre\n"),
            ("- [ ] Madre\n  - de la madre\n", "- 2026-11-12 · Hija\n  de la hija\n"),
        )

    def test_un_comentario_suyo_se_va_entero(self):
        self.assertEqual(
            self.archivar("- [x] Una\n  <!-- nota\nlarga -->\n  detalle\n- [ ] Abajo\n"),
            ("- [ ] Abajo\n", "- 2026-11-12 · Una\n  <!-- nota\nlarga -->\n  detalle\n"),
        )

    def test_un_comentario_no_sale_de_su_tarea_y_se_archiva_sin_esconder_nada(self):
        for suyo, archivado in (
            ("  <!-- sin cerrar\n  detalle\n", "  \\<!-- sin cerrar\n  detalle\n"),
            ("  - <!-- sin cerrar\n", "  - \\<!-- sin cerrar\n"),
            ("  usa <!--\n", "  usa <!--\n"),  # a media frase no abre nada: no hace falta tocarlo
        ):
            with self.subTest(suyo):
                abajo = "- [ ] A la vista\n- [ ] Otra -->\n"
                self.assertEqual(self.archivar(f"- [x] Una\n{suyo}{abajo}"), (abajo, f"- 2026-11-12 · Una\n{archivado}"))
                hechas = boveda.leer_hechas(f"- 2026-11-12 · Una\n{archivado}- 2026-11-01 · Antigua -->\n")
                self.assertEqual([hecha.fecha for hecha in hechas], ["2026-11-12", "2026-11-01"])

    def test_si_la_nota_no_acaba_en_salto_lo_suyo_no_se_junta_con_la_siguiente(self):
        self.escribir("Tareas.md", "- [x] Una\n  detalle")
        hechas = self.escribir("Tareas-hechas.md", "- 2026-11-01 · Una antigua\n")
        boveda.archivar_hechas(self.carpeta, "2026-11-12")
        self.assertEqual(hechas.read_text(encoding="utf-8"), "- 2026-11-12 · Una\n  detalle\n- 2026-11-01 · Una antigua\n")


class ALaVez(CarpetaTemporal):
    """Dos escrituras a la vez: la segunda parte de lo que dejó la primera, sea otro hilo u otro ManAgents."""

    def a_la_vez(self, *acciones):
        """Las lanza en hilos. Tras leer, cada una espera un poco a que lea la otra: sin turnos, leen lo mismo."""
        leer, juntas, errores = boveda.leer, threading.Barrier(len(acciones)), []

        def leer_y_esperar(ruta):
            texto = leer(ruta)
            try:
                juntas.wait(0.3)
            except threading.BrokenBarrierError:
                pass  # la otra espera su turno
            return texto

        def lanzar(accion):
            try:
                accion()
            except Exception as error:  # noqa: BLE001
                errores.append(error)

        with mock.patch.object(boveda, "leer", leer_y_esperar):
            hilos = [threading.Thread(target=lanzar, args=(accion,), daemon=True) for accion in acciones]
            for hilo in hilos:
                hilo.start()
            for hilo in hilos:
                hilo.join(5)
        self.assertEqual(errores, [])
        self.assertFalse(any(hilo.is_alive() for hilo in hilos), "alguna sigue esperando su turno")

    def test_dos_marcas_se_quedan_las_dos(self):
        ruta = self.escribir("Tareas.md", TAREAS)
        self.a_la_vez(
            lambda: boveda.marcar_tarea(ruta, 7, "Primera", True),
            lambda: boveda.marcar_tarea(ruta, 13, "Cuarta", True),
        )
        self.assertEqual(
            ruta.read_text(encoding="utf-8"),
            TAREAS.replace("- [ ] Primera", "- [x] Primera").replace("- [ ] Cuarta", "- [x] Cuarta"),
        )

    def test_marcar_mientras_se_archiva_no_pierde_la_marca_ni_devuelve_lo_archivado(self):
        ruta = self.escribir("Tareas.md", TAREAS)
        self.a_la_vez(
            lambda: boveda.archivar_hechas(self.carpeta, "2026-11-12"),
            lambda: boveda.marcar_tarea(ruta, 13, "Cuarta", True),
        )
        quedan = ruta.read_text(encoding="utf-8")
        archivadas = (self.carpeta / "Tareas-hechas.md").read_text(encoding="utf-8")
        self.assertNotIn("Segunda, ya hecha", quedan)
        self.assertEqual(archivadas.count("Segunda, ya hecha"), 1)
        # Según quién vaya antes, la recién marcada queda marcada o ya archivada; nunca abierta.
        self.assertEqual(quedan.count("- [x] Cuarta") + archivadas.count("Cuarta"), 1)
        self.assertNotIn("- [ ] Cuarta", quedan)

    def test_dos_entradas_de_la_bitacora_se_quedan_las_dos(self):
        ruta = self.escribir("Bitacora.md", BITACORA)
        self.a_la_vez(
            lambda: boveda.anadir_a_bitacora(ruta, "## 2026-11-13 · Una"),
            lambda: boveda.anadir_a_bitacora(ruta, "## 2026-11-13 · Otra"),
        )
        self.assertEqual(len(boveda.leer_bitacora(ruta.read_text(encoding="utf-8"))), 4)

    def test_la_misma_entrada_desde_dos_sitios_se_apunta_una_vez(self):
        ruta = self.escribir("Bitacora.md", BITACORA)
        apuntar = lambda: boveda.anadir_a_bitacora(ruta, "## 2026-11-13 · Una\n\n- Informe: `uno.md`", salvo_si="uno.md")  # noqa: E731
        self.a_la_vez(apuntar, apuntar)
        self.assertEqual(ruta.read_text(encoding="utf-8").count("uno.md"), 1)

    def test_crear_dos_proyectos_deja_los_dos_en_inicio(self):
        inicio = self.escribir("Inicio.md", "- [[Proyectos/Demo/Ficha|Demo]] — la de antes\n")
        self.a_la_vez(lambda: alta._enlazar(inicio, "Uno", "el uno"), lambda: alta._enlazar(inicio, "Dos", "el dos"))
        texto = inicio.read_text(encoding="utf-8")
        self.assertEqual([texto.count(f"|{nombre}]]") for nombre in ("Demo", "Uno", "Dos")], [1, 1, 1])

    def test_borrar_dos_proyectos_quita_los_dos_de_inicio(self):
        enlaces = [f"- [[Proyectos/{nombre}/Ficha|{nombre}]] — algo\n" for nombre in ("Demo", "Uno", "Dos")]
        inicio = self.escribir("Inicio.md", "".join(enlaces))
        self.a_la_vez(lambda: baja._desenlazar(inicio, "Uno"), lambda: baja._desenlazar(inicio, "Dos"))
        self.assertEqual(inicio.read_text(encoding="utf-8"), enlaces[0])

    def test_dos_procesos_tampoco_se_pisan(self):
        ruta = self.escribir("Tareas.md", TAREAS)
        guion = (
            "import sys, time\n"
            "from managents import boveda\n"
            "leer = boveda.leer\n"
            "def despacio(ruta):\n"
            "    texto = leer(ruta)\n"
            "    time.sleep(0.5)\n"
            "    return texto\n"
            "boveda.leer = despacio\n"
            "print('listo', flush=True)\n"
            "sys.stdin.readline()\n"
            "boveda.marcar_tarea(sys.argv[1], int(sys.argv[2]), sys.argv[3], True)\n"
        )
        procesos = [
            subprocess.Popen(
                [sys.executable, "-c", guion, str(ruta), linea, texto],
                cwd=Path(__file__).parent.parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            for linea, texto in (("7", "Primera"), ("13", "Cuarta"))
        ]
        for proceso in procesos:
            self.assertEqual(proceso.stdout.readline(), "listo\n")
        for proceso in procesos:
            proceso.stdin.write("\n")
            proceso.stdin.flush()
        for proceso in procesos:
            self.assertEqual((proceso.communicate(timeout=20)[1], proceso.returncode), ("", 0))
        hechas = [tarea.texto for tarea in boveda.leer_tareas(ruta.read_text(encoding="utf-8")) if tarea.hecha]
        self.assertEqual(hechas, ["Primera", "Segunda, ya hecha", "Cuarta"])

    def test_si_falla_no_deja_el_turno_cogido(self):
        ruta = self.escribir("Tareas.md", TAREAS)
        with self.assertRaises(boveda.TareaNoEncontrada):
            boveda.marcar_tarea(ruta, 7, "Una que borraron", True)
        hilo = threading.Thread(target=boveda.marcar_tarea, args=(ruta, 7, "Primera", True), daemon=True)
        hilo.start()
        hilo.join(5)
        self.assertFalse(hilo.is_alive())

    def test_sin_la_carpeta_la_tarea_no_esta(self):
        with self.assertRaises(boveda.TareaNoEncontrada):
            boveda.marcar_tarea(self.carpeta / "borrado" / "Tareas.md", 7, "Primera", True)
        self.assertEqual(boveda.archivar_hechas(self.carpeta / "borrado", "2026-11-12"), 0)


class Escribir(CarpetaTemporal):
    def test_dos_escrituras_del_mismo_fichero_no_comparten_el_temporal(self):
        ruta, replace, veces = self.carpeta / "nota.md", boveda.os.replace, []

        def otra_en_medio(origen, destino):
            veces.append(origen)
            if len(veces) == 1:
                boveda._escribir(ruta, "la otra")
            replace(origen, destino)

        with mock.patch.object(boveda.os, "replace", otra_en_medio):
            boveda._escribir(ruta, "esta")
        self.assertEqual(ruta.read_text(encoding="utf-8"), "esta")
        self.assertEqual([hijo.name for hijo in self.carpeta.iterdir()], ["nota.md"])

    def test_si_falla_no_deja_el_temporal(self):
        ruta = self.escribir("nota.md", "antes")
        with mock.patch.object(boveda.os, "replace", side_effect=PermissionError("nota.md")):
            with self.assertRaises(PermissionError):
                boveda._escribir(ruta, "después")
        self.assertEqual([hijo.name for hijo in self.carpeta.iterdir()], ["nota.md"])
        self.assertEqual(ruta.read_text(encoding="utf-8"), "antes")


class LoQueLlevaDebajo(CarpetaTemporal):
    """Una tarea es lo que Markdown pinta en ella, no la línea de su casilla."""

    def una(self, nota):
        return [(tarea.texto, tarea.debajo) for tarea in boveda.leer_tareas(nota)]

    def test_un_texto_partido_en_varias_lineas_es_uno(self):
        for sigue in ("  sigue aquí → `a.py`", "sigue aquí → `a.py`", "\tsigue aquí → `a.py`"):
            with self.subTest(sigue):
                self.assertEqual(self.una(f"- [ ] Una que\n{sigue}\n- [ ] Otra\n"), [("Una que sigue aquí → `a.py`", ""), ("Otra", "")])

    def test_las_etiquetas_valen_en_cualquier_linea_de_su_texto_y_no_en_lo_de_debajo(self):
        auto, revisar, ninguna = boveda.leer_tareas(
            "- [ ] Una que\n  sigue #auto\n- [ ] Otra que\n  sigue #revisar\n- [ ] Ninguna\n  - ponerle #auto y #revisar\n"
        )
        self.assertEqual((auto.auto, auto.revisar), (True, False))
        self.assertEqual((revisar.auto, revisar.revisar), (False, True))
        self.assertEqual((ninguna.auto, ninguna.revisar), (False, False))

    def test_lo_de_debajo_va_aparte_sin_su_sangria(self):
        for sangria in ("  ", "    ", "\t"):
            with self.subTest(sangria):
                nota = f"- [ ] Una\n{sangria}- nota\n{sangria}  - más adentro\n\n{sangria}párrafo\n\n- [ ] Otra\n"
                self.assertEqual(self.una(nota), [("Una", "- nota\n  - más adentro\n\npárrafo"), ("Otra", "")])

    def test_su_texto_acaba_donde_empieza_otra_cosa(self):
        for otra in ("- nota", "1. paso", "> cita", "```\ncódigo\n```", "| a | b |", "\npárrafo"):
            with self.subTest(otra):
                sangrada = "".join(f"  {linea}\n" if linea else "\n" for linea in otra.split("\n"))
                self.assertEqual(self.una(f"- [ ] Una\n{sangrada}"), [("Una", otra.strip())])

    def test_una_subtarea_lleva_lo_suyo_y_no_lo_de_la_que_la_contiene(self):
        self.assertEqual(
            self.una("- [ ] Madre\n  - de la madre\n  - [ ] Hija\n    de la hija\n  - también de la madre\n"),
            [("Madre", "- de la madre\n\n- también de la madre"), ("Hija de la hija", "")],
        )

    def test_los_comentarios_no_salen(self):
        self.assertEqual(self.una("- [ ] Una\n  <!-- nota\n  larga -->\n  - a la vista <!-- no -->\n"), [("Una", "- a la vista")])

    def test_se_marca_por_su_texto_entero_sin_tocar_sus_lineas(self):
        nota = "- [ ] Una que\n  sigue\n  - nota\n"
        ruta = self.escribir("Tareas.md", nota)
        (tarea,) = boveda.leer_tareas(nota)
        boveda.marcar_tarea(ruta, tarea.linea, tarea.texto, True)
        self.assertEqual(ruta.read_text(encoding="utf-8"), nota.replace("[ ]", "[x]"))
        boveda.marcar_tarea(ruta, 7, tarea.texto, False)  # cambió de línea: se busca por el texto
        self.assertEqual(ruta.read_text(encoding="utf-8"), nota)

    def test_dos_que_empiezan_igual_se_distinguen_por_lo_que_sigue(self):
        ruta = self.escribir("Tareas.md", "- [ ] Una que\n  sigue\n- [ ] Una que\n  acaba\n")
        boveda.marcar_tarea(ruta, 9, "Una que acaba", True)
        self.assertEqual(ruta.read_text(encoding="utf-8"), "- [ ] Una que\n  sigue\n- [x] Una que\n  acaba\n")


class Comentarios(CarpetaTemporal):
    """Un `<!--` solo esconde lo que esconde en Markdown."""

    def textos(self, nota):
        return [(tarea.texto, tarea.debajo) for tarea in boveda.leer_tareas(nota)]

    def test_nombrarlo_en_una_tarea_no_esconde_ni_esa_ni_las_de_debajo(self):
        for texto in (
            "Un `<!--` la esconde",
            "Un <!-- a media frase",
            "Un ``a ` <!--`` con dos comillas",
            r"Un \<!-- escapado --> y cerrado",
            "`<!--` y `-->`",
            "Un `<!--` y luego -->",
        ):
            with self.subTest(texto):
                self.assertEqual(self.textos(f"- [ ] {texto}\n- [ ] Abajo -->\n"), [(texto, ""), ("Abajo -->", "")])

    def test_uno_cerrado_se_quita_y_la_tarea_se_queda(self):
        for nota in (
            "- [ ] Una <!-- nota #auto --> tarea\n",
            "- [ ] <!-- nota --> Una tarea\n",
            "- [ ] Una tarea <!-- nota -->\n",
            "- [ ] Una <!-- nota\n  larga\n  y más --> tarea\n",
            "- [ ] Una <!--> tarea\n",
        ):
            with self.subTest(nota):
                self.assertEqual(self.textos(nota), [("Una tarea", "")])
                self.assertFalse(boveda.leer_tareas(nota)[0].auto)

    def test_una_comilla_sin_pareja_no_convierte_en_codigo_un_comentario(self):
        self.assertEqual(self.textos("- [ ] Una ` suelta <!-- nota -->\n- [ ] Otra `\n"), [("Una ` suelta", ""), ("Otra `", "")])
        self.assertEqual(self.textos("- [ ] Una `` y ``` más <!-- nota --> `\n"), [("Una `` y ``` más `", "")])  # ninguna es pareja de otra

    def test_uno_sin_cerrar_no_esconde_nada_este_donde_este(self):
        self.assertEqual(self.textos("<!-- olvidado\n\n- [ ] Una\n"), [("Una", "")])
        self.assertEqual(
            self.textos("- [ ] Una\n  <!-- olvidado\n  - detalle\n- [ ] Otra\n\n<!-- cerrado -->\n"),
            [("Una", "<!-- olvidado\n- detalle"), ("Otra", "")],
        )

    def test_en_un_bloque_de_codigo_no_es_un_comentario_ni_una_casilla_es_una_tarea(self):
        for valla in ("```", "~~~~"):
            with self.subTest(valla):
                codigo = f"{valla}html\n<!-- así\n- [ ] de ejemplo\n## Tampoco\n{valla}"
                sangrado = "".join(f"  {linea}\n" for linea in codigo.split("\n"))
                self.assertEqual(self.textos(f"- [ ] Una\n{sangrado}- [ ] Otra\n"), [("Una", codigo), ("Otra", "")])
                (tarea,) = boveda.leer_tareas(f"## Ámbito\n\n{codigo}\n\n- [ ] Una\n")
                self.assertEqual(tarea.ambito, "Ámbito")

    def test_una_valla_sin_cerrar_acaba_con_su_tarea(self):
        self.assertEqual(self.textos("- [ ] Una\n  ```\n  x\n- [ ] Otra <!-- nota -->\n"), [("Una", "```\nx"), ("Otra", "")])

    def test_una_valla_dentro_de_un_comentario_no_abre_codigo(self):
        self.assertEqual(self.textos("<!--\n```\n-->\n- [ ] Una <!-- nota -->\n"), [("Una", "")])

    def test_lo_que_sigue_a_un_comentario_en_su_linea_se_ve_pero_no_es_una_tarea(self):
        self.assertEqual(self.textos("<!-- nota --> - [ ] No\n- [ ] Una\n"), [("Una", "")])
        self.assertEqual(boveda.sin_comentarios("<!-- a --> uno <!-- b -->\ndos\n"), " uno\ndos")
        self.assertEqual(boveda.sin_comentarios("<!-- a\nb\nc --> uno\ndos\n"), "\n uno\ndos")

    def test_se_marca_y_se_archiva_con_su_comentario(self):
        nota = "- [ ] Una <!-- nota --> con `<!--`\n- [ ] Otra\n"
        ruta = self.escribir("Tareas.md", nota)
        (una, _) = boveda.leer_tareas(nota)
        boveda.marcar_tarea(ruta, una.linea, una.texto, True)
        self.assertEqual(ruta.read_text(encoding="utf-8"), nota.replace("[ ]", "[x]", 1))
        boveda.archivar_hechas(self.carpeta, "2026-11-12")
        self.assertEqual(ruta.read_text(encoding="utf-8"), "- [ ] Otra\n")
        hechas = boveda.leer(self.carpeta / "Tareas-hechas.md")
        self.assertIn("- 2026-11-12 · Una <!-- nota --> con `<!--`\n", hechas)
        self.assertEqual(boveda.leer_hechas(hechas), [boveda.Hecha("2026-11-12", "Una con `<!--`")])

    def test_en_la_bitacora_no_esconde_ni_su_linea_ni_las_entradas_de_debajo(self):
        nota = "# Bitácora\n\n## Dos\n\n- Hecho: x <!-- no -->\n- Seguir por: un `<!--` suelto\n\n## Una\n\n```\n## no\n```\n"
        entradas = boveda.leer_bitacora(nota)
        self.assertEqual([entrada.titulo for entrada in entradas], ["Dos", "Una"])
        self.assertEqual(entradas[0].cuerpo, "- Hecho: x\n- Seguir por: un `<!--` suelto")
        self.assertEqual(boveda.seguir_por(entradas[0].cuerpo), ("un `<!--` suelto", ""))
        self.assertEqual(entradas[1].cuerpo, "```\n## no\n```")

    def test_en_un_titulo_no_pasa_de_su_linea(self):
        self.assertEqual(boveda.leer_bitacora("## Una <!-- a\nb -->\n"), [boveda.Entrada("Una <!-- a", "b -->")])

    def test_una_entrada_nueva_va_arriba_aunque_la_ultima_lo_nombre(self):
        ruta = self.escribir("Bitacora.md", "# Bitácora\n\nCon `<!--`.\n\n## Una\n")
        boveda.anadir_a_bitacora(ruta, "## Dos")
        self.assertEqual([entrada.titulo for entrada in boveda.leer_bitacora(boveda.leer(ruta))], ["Dos", "Una"])


class LeerHechas(CarpetaTemporal):
    def test_da_la_fecha_y_el_texto_en_el_orden_del_fichero(self):
        self.assertEqual(
            boveda.leer_hechas(
                "# Tareas hechas — Demo\n\n<!-- Así:\n- 2026-01-01 · de ejemplo -->\n\n"
                "- 2026-11-12 · Una · con punto → `a.py`\n- 2026-11-01 · Otra\n- Sin fecha, a mano\n"
            ),
            [
                boveda.Hecha("2026-11-12", "Una · con punto → `a.py`"),
                boveda.Hecha("2026-11-01", "Otra"),
                boveda.Hecha("", "Sin fecha, a mano"),
            ],
        )

    def test_cada_una_trae_lo_que_lleva_debajo(self):
        self.assertEqual(
            boveda.leer_hechas(
                "- 2026-11-12 · Una que\n  sigue → `a.py`\n  - nota\n    - más adentro\n\n  párrafo\n"
                "- 2026-11-01 · Otra que\nsigue sin sangrar\n\n## Aparte\n\nde nadie\n"
            ),
            [
                boveda.Hecha("2026-11-12", "Una que sigue → `a.py`", "- nota\n  - más adentro\n\npárrafo"),
                boveda.Hecha("2026-11-01", "Otra que sigue sin sangrar"),
            ],
        )

    def test_al_archivar_no_se_pierde_ni_se_repite_nada(self):
        nota = "- [x] Una que\n  sigue #auto\n\n  - nota\n\n    ```\n    x = 1\n    ```\n- [ ] Abajo\n"
        (antes, _) = boveda.leer_tareas(nota)
        self.escribir("Tareas.md", nota)
        boveda.archivar_hechas(self.carpeta, "2026-11-12")
        (hecha,) = boveda.leer_hechas(boveda.leer(self.carpeta / "Tareas-hechas.md"))
        self.assertEqual((hecha.texto, hecha.debajo), ("Una que sigue #auto", "- nota\n\n  ```\n  x = 1\n  ```"))
        self.assertEqual((antes.texto, antes.debajo), (hecha.texto, hecha.debajo))

    def test_lee_lo_que_escribe_archivar(self):
        self.escribir("Tareas.md", "- [x] Una\n- [x] Dos #auto\n- [ ] Tres\n")
        boveda.archivar_hechas(self.carpeta, "2026-11-12")
        self.assertEqual(
            boveda.leer_hechas(boveda.leer(self.carpeta / "Tareas-hechas.md")),
            [boveda.Hecha("2026-11-12", "Una"), boveda.Hecha("2026-11-12", "Dos #auto")],
        )


class LeerBitacora(unittest.TestCase):
    def test_devuelve_las_entradas_en_el_orden_del_fichero(self):
        entradas = boveda.leer_bitacora(BITACORA)
        self.assertEqual(
            [(e.titulo, e.cuerpo) for e in entradas],
            [
                ("2026-11-12 · Segunda sesión", "- Hecho: lo segundo\n- Seguir por: `fichero.py`"),
                ("2026-11-10 · Primera sesión", "- Hecho: lo primero"),
            ],
        )

    def test_limita_el_numero_de_entradas(self):
        entradas = boveda.leer_bitacora(BITACORA, 1)
        self.assertEqual([e.titulo for e in entradas], ["2026-11-12 · Segunda sesión"])


class AnadirABitacora(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ruta = Path(tmp.name) / "Bitacora.md"

    def titulos(self):
        return [e.titulo for e in boveda.leer_bitacora(self.ruta.read_text(encoding="utf-8"))]

    def test_va_encima_de_la_mas_reciente_y_lo_demas_no_cambia(self):
        self.ruta.write_text(BITACORA, encoding="utf-8")
        boveda.anadir_a_bitacora(self.ruta, "## 2026-11-13 · Tercera\n\n- Hecho: lo tercero")
        self.assertEqual(self.titulos(), ["2026-11-13 · Tercera", "2026-11-12 · Segunda sesión", "2026-11-10 · Primera sesión"])
        self.assertEqual(self.ruta.read_text(encoding="utf-8").replace("## 2026-11-13 · Tercera\n\n- Hecho: lo tercero\n\n", ""), BITACORA)

    def test_una_entrada_de_ejemplo_dentro_de_un_comentario_no_cuenta(self):
        self.ruta.write_text("# Bitácora\n\n<!--\n## AAAA-MM-DD · Ejemplo\n-->\n\n## 2026-11-10 · Una\n", encoding="utf-8")
        boveda.anadir_a_bitacora(self.ruta, "## 2026-11-13 · Otra")
        self.assertEqual(self.titulos(), ["2026-11-13 · Otra", "2026-11-10 · Una"])

    def test_sin_entradas_o_sin_fichero_tambien(self):
        for antes in (None, "", "# Bitácora — Demo", "# Bitácora — Demo\n"):
            with self.subTest(antes=antes):
                self.ruta.unlink(missing_ok=True)
                if antes is not None:
                    self.ruta.write_text(antes, encoding="utf-8")
                boveda.anadir_a_bitacora(self.ruta, "## 2026-11-13 · Primera")
                self.assertTrue(self.ruta.read_text(encoding="utf-8").startswith("# Bitácora — "))
                self.assertIn("\n\n## 2026-11-13 · Primera\n", self.ruta.read_text(encoding="utf-8"))


class SeguirPor(unittest.TestCase):
    def test_saca_el_paso_siguiente_de_la_entrada(self):
        entrada = boveda.leer_bitacora(BITACORA, 1)[0]
        self.assertEqual(boveda.seguir_por(entrada.cuerpo), ("`fichero.py`", ""))

    def test_une_las_lineas_de_continuacion(self):
        cuerpo = "- Hecho: algo\n- Seguir por: fase 3, empezando por\n  `managents/servicios.py` y sus pruebas.\n- Rama y commit: `main`"
        self.assertEqual(
            boveda.seguir_por(cuerpo), ("fase 3, empezando por `managents/servicios.py` y sus pruebas.", "")
        )

    def test_lo_encuentra_escrito_en_cualquiera_de_los_idiomas(self):
        for ahora in ("es", "en"):  # unas notas de antes de cambiar de idioma siguen valiendo
            with self.subTest(ahora), mock.patch("managents.idioma._actual", ahora):
                self.assertEqual(boveda.seguir_por("- Done: algo\n- Next step: `a.py`\n- Pending: b"), ("`a.py`", ""))
                self.assertEqual(boveda.seguir_por("- Hecho: algo\n- Seguir por: `a.py`"), ("`a.py`", ""))

    def test_una_entrada_sin_paso_siguiente_no_da_nada(self):
        for cuerpo in ("- Hecho: lo primero", "- Seguir por:\n- Rama y commit: `main`", ""):
            with self.subTest(cuerpo):
                self.assertEqual(boveda.seguir_por(cuerpo), ("", ""))

    def test_sale_entero_lo_que_lleva_dentro_y_nada_del_punto_siguiente(self):
        casos = {
            "lista": ("esto\n  - uno\n    - más adentro\n  - dos", "esto", "- uno\n  - más adentro\n- dos"),
            "solo una lista": ("\n  - uno\n  - dos", "", "- uno\n- dos"),
            "numerada": ("esto\n  1. uno\n  2. dos", "esto", "1. uno\n2. dos"),
            "otro párrafo": ("esto\n\n  y lo\n  otro", "esto", "y lo\notro"),
            "código": ("esto\n\n  ```\n  - Rama y commit: no\n  ```", "esto", "```\n- Rama y commit: no\n```"),
        }
        for cual, (nota, texto, debajo) in casos.items():
            for detras in ("\n- Rama y commit: `main`", "\n\n- Rama y commit: `main`", "\n\nSuelto", "\n### Otra cosa", ""):
                with self.subTest(cual, detras=detras):
                    self.assertEqual(boveda.seguir_por(f"- Hecho: algo\n- Seguir por: {nota}{detras}"), (texto, debajo))

    def test_el_que_se_nombra_en_un_bloque_de_codigo_no_es_el_suyo(self):
        self.assertEqual(boveda.seguir_por("- Hecho: esto\n  ```\n  - Seguir por: no\n  ```\n- Seguir por: sí"), ("sí", ""))


class ConstruirResumen(CarpetaTemporal):
    def preparar(self, ficha=FICHA, tareas=TAREAS):
        self.escribir("Ficha.md", ficha)
        self.escribir("Tareas.md", tareas)
        self.escribir("Bitacora.md", BITACORA)

    def test_reune_ficha_tareas_abiertas_ultima_entrada_y_reglas(self):
        self.preparar()
        resumen = boveda.construir_resumen("Demo", self.carpeta, REGLAS)
        self.assertIn("Una cosa de prueba.", resumen)
        self.assertIn("- [ ] Primera", resumen)
        self.assertIn("lo segundo", resumen)
        self.assertIn("Busca primero en la bóveda.", resumen)

    def test_deja_fuera_las_tareas_hechas_y_las_entradas_antiguas(self):
        self.preparar()
        resumen = boveda.construir_resumen("Demo", self.carpeta, REGLAS)
        self.assertNotIn("Segunda, ya hecha", resumen)
        self.assertNotIn("lo primero", resumen)
        self.assertNotIn("ruta: /tmp/demo", resumen)

    def test_solo_entran_las_cinco_primeras_tareas_abiertas(self):
        muchas = "# Tareas\n\n## Desarrollo\n\n" + "".join(f"- [ ] Tarea {n}\n" for n in range(1, 8))
        self.preparar(tareas=muchas)
        resumen = boveda.construir_resumen("Demo", self.carpeta, REGLAS)
        self.assertIn("- [ ] Tarea 5\n", resumen)
        self.assertNotIn("Tarea 6", resumen)
        self.assertIn("5 de 7", resumen)

    def test_una_ficha_enorme_se_recorta_sin_pasar_del_tope(self):
        enorme = FICHA + "\n".join(f"Relleno número {n} de la ficha." for n in range(2000))
        self.preparar(ficha=enorme)
        resumen = boveda.construir_resumen("Demo", self.carpeta, REGLAS, tope=3000)
        self.assertLessEqual(len(resumen), 3000)
        self.assertIn("- [ ] Primera", resumen)
        self.assertIn("Busca primero en la bóveda.", resumen)
        self.assertIn(str(self.carpeta / "Ficha.md"), resumen)

    def resumen_con(self, ficha=FICHA, tareas=TAREAS, bitacora=BITACORA, reglas=REGLAS, tope=3000):
        self.preparar(ficha=ficha, tareas=tareas)
        self.escribir("Bitacora.md", bitacora)
        return boveda.construir_resumen("Demo", self.carpeta, reglas, tope=tope)

    def test_las_reglas_van_enteras_sea_cual_sea_la_nota_larga(self):
        reglas = REGLAS + "".join(f"- Regla {n}.\n" for n in range(30)) + "- La última regla.\n"
        largo = "palabra " * 1500
        largas = {
            "ficha": {"ficha": FICHA + largo},
            "tareas": {"tareas": "".join(f"- [ ] Tarea {n} {largo}\n" for n in range(1, 6))},
            "entrada": {"bitacora": f"## 2026-11-12 · Larga\n\n- Hecho: {largo}\n"},
            "título de la entrada": {"bitacora": f"## 2026-11-12 · {largo}\n\n- Hecho: algo\n"},
        }
        largas["todas"] = {**largas["ficha"], **largas["tareas"], **largas["entrada"]}
        for cual, notas in largas.items():
            with self.subTest(cual):
                resumen = self.resumen_con(reglas=reglas, **notas)
                self.assertTrue(resumen.endswith(reglas.strip("\n") + "\n"))
                self.assertLessEqual(len(resumen), 3000)

    def test_unas_reglas_mayores_que_el_tope_tampoco_se_cortan(self):
        reglas = "".join(f"- Regla {n}.\n" for n in range(400))
        self.assertTrue(self.resumen_con(reglas=reglas).endswith(reglas))

    def test_una_entrada_enorme_no_echa_ni_la_ficha_ni_las_tareas_y_conserva_por_donde_seguir(self):
        enorme = "## 2026-11-12 · Larga\n\n- Hecho: " + "palabra " * 1500 + "\n- Seguir por: `fichero.py`\n- Rama: main\n"
        resumen = self.resumen_con(bitacora=enorme)
        self.assertIn("Una cosa de prueba.", resumen)
        self.assertIn("- [ ] Cuarta\n", resumen)
        self.assertIn("2026-11-12 · Larga", resumen)
        self.assertIn("- Seguir por: `fichero.py`\n", resumen)
        self.assertIn(str(self.carpeta / "Bitacora.md"), resumen)

    def test_por_donde_seguir_se_conserva_con_lo_que_lleva_debajo(self):
        hecho = "## 2026-11-12 · Larga\n\n- Hecho: " + "palabra " * 1500 + "\n- Seguir por:"
        for paso in (" esto\n  - `fichero.py`\n    - más adentro\n", "\n  - `fichero.py`\n  - otro\n"):
            with self.subTest(paso):
                self.assertIn(f"\n- Seguir por:{paso}\n", self.resumen_con(bitacora=f"{hecho}{paso}- Rama: main\n"))

    def test_si_lo_de_debajo_no_cabe_se_acorta_pero_el_paso_sigue_estando(self):
        paso = "- Seguir por: `fichero.py`\n  - primero esto\n" + "  - detalle\n" * 400
        hecho = "- Hecho: " + "palabra " * 1500 + "\n"
        detras = self.resumen_con(bitacora=f"## 2026-11-12 · Larga\n\n{hecho}{paso}")
        self.assertIn("\n- Seguir por: `fichero.py`\n  - primero esto\n  - detalle\n", detras)
        self.assertLessEqual(len(detras), 3000)
        delante = self.resumen_con(bitacora=f"## 2026-11-12 · Larga\n\n{paso}{hecho}")
        self.assertEqual(delante.count("fichero.py"), 1)  # ya se ve más de lo que se repetiría

    def test_por_donde_seguir_no_se_repite_si_ya_se_ve(self):
        enorme = "## 2026-11-12 · Larga\n\n- Seguir por: `fichero.py`\n- Hecho: " + "palabra " * 1500 + "\n"
        self.assertEqual(self.resumen_con(bitacora=enorme).count("fichero.py"), 1)

    def test_las_tareas_largas_se_acortan_pero_estan_todas(self):
        """El panel dice que las cinco primeras entran en el resumen."""
        largas = "".join(f"- [ ] Tarea {n} {'palabra ' * 200}\n" for n in (1, 2, 4, 5))
        resumen = self.resumen_con(tareas="- [ ] Tarea 3, corta\n" + largas)
        for n in range(1, 6):
            self.assertIn(f"- [ ] Tarea {n}", resumen)
        self.assertIn("- [ ] Tarea 3, corta\n", resumen)
        self.assertIn(str(self.carpeta / "Tareas.md"), resumen)
        self.assertIn("Una cosa de prueba.", resumen)

    def test_las_tareas_van_con_lo_que_llevan_debajo(self):
        resumen = self.resumen_con(tareas="- [ ] Una que\n  sigue\n\n  - nota\n    - más adentro\n- [x] Hecha\n  - de la hecha\n- [ ] Otra\n")
        self.assertIn("- [ ] Una que sigue\n  - nota\n    - más adentro\n- [ ] Otra\n", resumen)
        self.assertNotIn("de la hecha", resumen)

    def test_si_no_cabe_lo_de_debajo_se_acorta_antes_que_el_texto_de_ninguna(self):
        textos = [f"Tarea {n} {'palabra ' * 20}".strip() for n in range(1, 6)]
        nota = "".join(f"- [ ] {texto}\n" + (f"  - {'detalle ' * 400}\n" if n == 2 else "") for n, texto in enumerate(textos))
        resumen = self.resumen_con(tareas=nota, tope=3000)
        self.assertLessEqual(len(resumen), 3000)
        for texto in textos:
            self.assertIn(f"- [ ] {texto}\n", resumen)
        self.assertIn("  - detalle detalle", resumen)
        self.assertIn(str(self.carpeta / "Tareas.md"), resumen)

    def test_lo_que_cabe_no_se_toca(self):
        resumen = self.resumen_con()
        self.assertNotIn("recortad", resumen)
        self.assertNotIn("…", resumen)

    def test_lo_que_no_gastan_las_demas_es_para_la_ficha(self):
        resumen = self.resumen_con(ficha=FICHA + "palabra " * 1500)
        self.assertGreater(len(resumen), 2980)

    def test_un_proyecto_sin_tareas_ni_bitacora_tambien_tiene_resumen(self):
        self.escribir("Ficha.md", FICHA)
        resumen = boveda.construir_resumen("Demo", self.carpeta, REGLAS)
        self.assertIn("Una cosa de prueba.", resumen)
        self.assertIn("Busca primero en la bóveda.", resumen)


if __name__ == "__main__":
    unittest.main()


class Lecciones(CarpetaTemporal):
    def preparar(self, proceso=None):
        self.raiz = self.carpeta / "raiz"
        (self.raiz / "Agente" / "Lecciones").mkdir(parents=True, exist_ok=True)
        if proceso is not None:
            (self.raiz / "Agente" / "Lecciones" / "Proceso.md").write_text(proceso, encoding="utf-8")

    def test_viaja_la_regla_de_cada_leccion_y_el_porque_se_queda_en_el_fichero(self):
        self.preparar("# Proceso\n<!-- - comentario -->\n- 2026-01-01 · Hacer X — porque Y (en Demo, caso).\n- Otra.\n")
        texto = boveda.lecciones_de(self.raiz)
        self.assertIn("Hacer X", texto)
        self.assertIn("Otra.", texto)
        self.assertNotIn("porque Y", texto)
        self.assertNotIn("comentario", texto)

    def test_una_leccion_partida_en_varias_lineas_viaja_entera(self):
        self.preparar("- 2026-01-01 · Hacer X\n  antes de Y — porque\n  Z.\n- Otra.\n  - un caso\n")
        self.assertTrue(boveda.lecciones_de(self.raiz).endswith("\n\n- 2026-01-01 · Hacer X antes de Y\n- Otra.\n"))

    def test_sin_fichero_de_proceso_no_hay_nada(self):
        self.preparar()
        self.assertEqual(boveda.lecciones_de(self.raiz), "")

    def test_si_no_caben_se_recortan_por_lineas_y_se_dice(self):
        self.preparar("".join(f"- Regla {n} " + "a" * 50 + "\n" for n in range(20)))
        texto = boveda.lecciones_de(self.raiz, tope=300)
        self.assertLess(len(texto), 450)
        self.assertIn("Proceso.md", texto)
        self.assertNotIn("Regla 19", texto)

    def test_el_resumen_lleva_las_lecciones_detras_sin_restar_sitio_a_la_ficha(self):
        self.preparar("- Una.\n")
        self.escribir("Ficha.md", FICHA)
        self.escribir("Tareas.md", TAREAS)
        self.escribir("Bitacora.md", BITACORA)
        lecciones = boveda.lecciones_de(self.raiz)
        sin = boveda.construir_resumen("Demo", self.carpeta, REGLAS, tope=3000)
        con = boveda.construir_resumen("Demo", self.carpeta, REGLAS, tope=3000, lecciones=lecciones)
        self.assertTrue(con.startswith(sin.rstrip("\n")))
        self.assertTrue(con.endswith(lecciones))


class LoQueNoEsUtf8(CarpetaTemporal):
    """Las notas las escriben también otros programas: se leen vengan como vengan, y nunca se toman por vacías."""

    TEXTO = "# Tareas\n\n- [ ] Añadir la señal «ñ» — 5 €\n- [ ] Otra\n"

    def nota(self, crudo):
        ruta = self.carpeta / "Suelta.md"
        ruta.write_bytes(crudo)
        return ruta

    def test_se_lee_lo_mismo_en_cada_codificacion(self):
        for codificacion in ("utf-8", "utf-8-sig", "cp1252", "utf-16"):
            with self.subTest(codificacion):
                self.assertEqual(boveda.leer(self.nota(self.TEXTO.encode(codificacion))), self.TEXTO)

    def test_una_linea_suelta_en_latin_1_no_estropea_las_que_estan_bien(self):
        crudo = "- [ ] Señal\n".encode() + "- [ ] Niño\n".encode("latin-1")
        self.assertEqual(boveda.leer(self.nota(crudo)), "- [ ] Señal\n- [ ] Niño\n")

    def test_no_se_pierde_ningun_byte(self):
        """Al reescribirla se queda así: dos bytes distintos no pueden acabar en la misma letra."""
        leido = boveda.leer(self.nota(b"".join(bytes([byte, 10]) for byte in range(0x80, 0x100)))).splitlines()
        letras = "".join(leido)
        self.assertEqual((len(letras), len(set(letras))), (128, 128))
        self.assertNotIn("\ufffd", letras)

    def test_un_utf_16_roto_se_lee_igual(self):
        self.assertIn("A", boveda.leer(self.nota("A".encode("utf-16") + b"x")))

    def test_los_saltos_de_linea_de_windows_se_leen_como_los_demas(self):
        self.assertEqual(boveda.leer(self.nota(b"una\r\ndos\rtres\n")), "una\ndos\ntres\n")

    def test_marcar_una_tarea_la_deja_en_utf_8_y_sin_tocar_lo_demas(self):
        for codificacion in ("cp1252", "utf-16", "utf-8-sig"):
            with self.subTest(codificacion):
                ruta = self.nota(self.TEXTO.encode(codificacion))
                boveda.marcar_tarea(ruta, 2, "Añadir la señal «ñ» — 5 €", True)
                self.assertEqual(ruta.read_bytes(), self.TEXTO.replace("[ ] Añ", "[x] Añ").encode())

    def test_dice_cuales_no_son_utf_8(self):
        for crudo, otra in (
            (b"", False), ("ñ".encode(), False), ("ñ".encode("utf-8-sig"), False),
            ("ñ".encode("latin-1"), True), ("ñ".encode("utf-16"), True),
        ):
            with self.subTest(crudo):
                self.assertIs(boveda.en_otra_codificacion(self.nota(crudo)), otra)
        self.assertFalse(boveda.en_otra_codificacion(self.carpeta / "No-esta.md"))

    def test_una_que_no_se_puede_leer_lo_dice_y_no_pasa_por_vacia(self):
        ruta = self.carpeta / "Suelta.md"
        ruta.mkdir()
        with self.assertRaises(boveda.NotaIlegible) as caso:
            boveda.leer(ruta)
        self.assertIn(str(ruta), str(caso.exception))
        self.assertIsInstance(caso.exception, OSError)  # quien ya contaba con un fallo del disco lo sigue recogiendo
