import contextlib
import json
import os
import subprocess
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from managents import agentes, boveda, config, idioma, reglas, servicios, tope, vivo
from tests.test_servicios import Maquina, al_saltar

ID = "cb35fa6e"
SESION = "cb35fa6e-b9c1-41ed-8796-435e161d3794"
LANZADO = f"""Starting background service…
backgrounded · {ID} · auto · Demo · Añadir prueba de la cola
  claude agents             list sessions
  claude attach {ID}    open in this terminal
"""
FICHA = "---\nproyecto: Demo\nresumen: De qué va\nruta: {ruta}\n---\n\n# Demo\n\nUna cosa de prueba.\n"
TEXTO = "Añadir prueba de la cola #auto → `tests/test_cola.py`"
PONER_SU_TOPE = ["systemd-run", "--user", "--quiet", "--collect", f"--unit=managents-tope-{ID}"]  # el provisional no se llama así
CUANDO_ARRANCO = ["systemctl", "--user", "show"]


def sesion(**cambios):
    datos = {
        "pid": 20831,
        "id": ID,
        "cwd": "/repo/.claude/worktrees/auto-anadir-prueba-de-la-cola-85f9c9",
        "kind": "background",
        "startedAt": 1794520737284,
        "sessionId": SESION,
        "name": "auto · Demo · Añadir prueba de la cola",
        "status": "busy",
        "state": "working",
    }
    datos.update(cambios)
    return {clave: valor for clave, valor in datos.items() if valor is not None}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        raiz = Path(tmp.name)
        self.repo = raiz / "Projects" / "Demo"
        self.repo.mkdir(parents=True)
        self.notas = raiz / "Boveda" / "Proyectos" / "Demo"
        self.notas.mkdir(parents=True)
        (raiz / "Boveda" / "Agente").mkdir()
        (raiz / "Boveda" / "Agente" / "Reglas.md").write_text("Busca primero en la bóveda.\n", encoding="utf-8")
        (self.notas / "Ficha.md").write_text(FICHA.format(ruta=self.repo), encoding="utf-8")
        (self.notas / "Tareas.md").write_text(f"# Tareas\n\n- [ ] {TEXTO}\n", encoding="utf-8")
        self.configuracion = config.Configuracion(
            boveda=raiz / "Boveda", proyectos=raiz / "Projects", sesiones=raiz / "sesiones", cache=raiz / "cache",
            datos=raiz / "datos",
        )
        sesion = mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(raiz)})
        sesion.start()
        self.addCleanup(sesion.stop)
        self.proyecto = config.Proyecto("Demo", self.repo, self.notas, {}, True)
        (self.tarea,) = boveda.leer_tareas(boveda.leer(self.notas / "Tareas.md"))
        self.maquina = Maquina()
        self.esperas = []
        self.maquina.responder(["claude", "--bg"], servicios.Resultado(0, LANZADO, ""))
        self.agentes = agentes.Agentes(
            ejecutar=self.maquina.ejecutar, claude="claude", camino="/usr/bin", ahora=lambda: datetime(2026, 12, 20, 9, 5),
            dormir=self.esperas.append, buscar=self.maquina.buscar, reloj=lambda: 107.2,
        )
        self.marca = raiz / "datos" / "agentes" / f"{ID}.tope"
        informes = self.notas / "Informes"
        # Las afirmaciones, fuera de la bóveda; el informe llegará a ella cuando se conserve.
        self.rutas = {
            "afirmaciones": str(raiz / "datos" / "agentes" / "Demo-2026-12-20-0905-auto-anadir-prueba-de-la-cola-85f9c9.afirmaciones.json"),
            "informe": str(informes / "2026-12-20-0905-auto-anadir-prueba-de-la-cola-85f9c9.md"),
        }


class SiEsta(Base):
    def test_el_que_ha_cambiado_de_sitio_sigue_estando(self):
        for hay, esta in ({"/antes/claude"}, True), ({"claude"}, True), (set(), False):
            with self.subTest(hay):
                suyo = agentes.Agentes(claude="/antes/claude", camino="", buscar=lambda programa: programa if programa in hay else None)
                self.assertEqual(suyo.instalada(), esta)


class UnaListaParaTodos(Base):
    """`claude agents` da las de todos los proyectos: una consulta vale para todos los que preguntan a la vez, o casi."""

    def setUp(self):
        super().setUp()
        self.hora = 100.0
        self.agentes = agentes.Agentes(
            ejecutar=self.maquina.ejecutar, claude="claude", camino="/usr/bin", dormir=self.esperas.append, buscar=self.maquina.buscar,
            reloj=lambda: self.hora)
        self.hay(state="working")

    def hay(self, **cambios):
        self.maquina.responder(["claude", "agents"], servicios.Resultado(0, json.dumps([sesion(cwd=str(self.repo), **cambios)]), ""))

    def consultas(self):
        return len(self.maquina.lanzadas(["claude", "agents"]))

    def estado(self, **mas):
        (agente,) = self.agentes.listar(self.proyecto, **mas)
        return agente["estado"]

    def a_medias(self, respuesta):
        """Hace que la siguiente consulta se quede esperando. Devuelve lo que dice que ya ha empezado y lo que la deja seguir."""
        empezada, sigue, de_verdad = threading.Event(), threading.Event(), self.maquina.ejecutar

        def ejecutar(orden, **mas):
            if orden[1] != "agents" or empezada.is_set():
                return de_verdad(orden, **mas)
            self.maquina.ordenes.append({"orden": list(orden)})
            empezada.set()
            self.assertTrue(sigue.wait(5))
            if isinstance(respuesta, Exception):
                raise respuesta
            return respuesta

        self.agentes.ejecutar = ejecutar
        return empezada, sigue

    def en_hilos(self, *acciones):
        """Una lista con lo que da, o lanza, cada una, cuando acaben (`esperar`)."""
        salen, hilos = [None] * len(acciones), []

        def hacer(lugar, accion):
            try:
                salen[lugar] = accion()
            except Exception as error:  # noqa: BLE001
                salen[lugar] = error

        for lugar, accion in enumerate(acciones):
            hilos.append(threading.Thread(target=hacer, args=(lugar, accion), daemon=True))
            hilos[-1].start()

        def esperar():
            for hilo in hilos:
                hilo.join(5)
            self.assertFalse(any(hilo.is_alive() for hilo in hilos), "alguna sigue esperando")
            return salen

        return esperar

    def todas_a_una(self, respuesta):
        """Cinco preguntan mientras la primera consulta está a medias."""
        empezada, sigue = self.a_medias(respuesta)
        esperar_a, esperando = agentes.Future.result, []

        def unirse(consulta):
            esperando.append(consulta)
            if len(esperando) == 4:  # la primera no espera a nadie: está preguntando
                sigue.set()
            return esperar_a(consulta)

        with mock.patch.object(agentes.Future, "result", unirse):
            primera = self.en_hilos(lambda: self.agentes.listar(self.proyecto))
            self.assertTrue(empezada.wait(5))
            demas = self.en_hilos(*[lambda: self.agentes.listar(self.proyecto)] * 4)
            return demas() + primera()

    def test_a_la_vez_se_pregunta_una_sola_vez_y_cada_uno_tiene_su_lista(self):
        salen = self.todas_a_una(servicios.Resultado(0, json.dumps([sesion(cwd=str(self.repo))]), ""))
        self.assertEqual(self.consultas(), 1)
        for (agente,) in salen:
            agente["estado"] = "otro"
        self.assertEqual(len({id(agente) for (agente,) in salen}), 5)
        self.assertEqual((self.estado(reciente=True), self.consultas()), ("trabajando", 1))

    def test_si_falla_falla_para_todos_y_no_se_guarda(self):
        for respuesta, error, dice in (
            (servicios.Resultado(None, "", ""), agentes.SinRespuesta, "no ha contestado a tiempo"),
            (servicios.Resultado(1, "", "sin sesión iniciada"), agentes.Fallo, "sin sesión iniciada"),
            (RuntimeError("inesperado"), RuntimeError, "inesperado"),
        ):
            with self.subTest(dice):
                self.maquina.ordenes.clear()
                for salida in self.todas_a_una(respuesta):
                    self.assertIsInstance(salida, error)
                    self.assertIn(dice, str(salida))
                self.assertEqual(self.consultas(), 1)
                self.assertEqual((self.estado(reciente=True), self.consultas()), ("trabajando", 2))
                self.agentes.ejecutar = self.maquina.ejecutar
                self.hora += 60

    def test_un_fallo_tampoco_deja_la_de_antes(self):
        self.estado()
        self.maquina.responder(["claude", "agents"], servicios.Resultado(1, "", "sin sesión iniciada"))
        for _ in range(2):
            with self.assertRaises(agentes.Fallo):
                self.estado()
            with self.assertRaises(agentes.Fallo):
                self.estado(reciente=True)

    def test_la_que_empezo_antes_de_una_orden_no_vale_para_despues(self):
        empezada, sigue = self.a_medias(servicios.Resultado(0, json.dumps([sesion(cwd=str(self.repo))]), ""))
        de_antes = self.en_hilos(self.estado)
        self.assertTrue(empezada.wait(5))
        self.agentes.parar(self.proyecto, ID)
        self.hay(state="stopped", pid=None)
        self.assertEqual(self.estado(), "parado")
        sigue.set()
        self.assertEqual(de_antes(), ["trabajando"])
        # Y aunque acabe después, no es la última.
        self.assertEqual((self.estado(reciente=True), self.consultas()), ("parado", 2))

    def test_tras_cada_orden_se_vuelve_a_preguntar_aunque_falle_o_se_corte(self):
        ordenes = {
            "lanzar": lambda: self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea),
            "parar": lambda: self.agentes.parar(self.proyecto, ID),
            "borrar": lambda: self.agentes.borrar(self.proyecto, ID, None),
        }
        for nombre, orden in ordenes.items():
            for codigo in (0, 1, None):
                with self.subTest(orden=nombre, codigo=codigo):
                    self.maquina.responder(["claude", {"lanzar": "--bg", "parar": "stop", "borrar": "rm"}[nombre]], servicios.Resultado(codigo, LANZADO, ""))
                    self.hay(state="working")
                    self.estado()
                    self.hay(state="done")
                    self.assertEqual(self.estado(reciente=True), "trabajando")
                    with contextlib.suppress(agentes.Fallo):
                        orden()
                    self.assertEqual(self.estado(reciente=True), "terminado")
                    self.hora += 60

    def test_la_ultima_vale_un_momento_y_solo_para_quien_dice_que_le_vale(self):
        otro = config.Proyecto("Otro", self.repo.parent / "Otro", None, {}, True)
        self.assertEqual((self.estado(reciente=True), self.agentes.listar(otro, reciente=True), self.consultas()), ("trabajando", [], 1))
        self.hora += agentes.LISTA_RECIENTE - 0.1
        self.assertEqual((self.estado(reciente=True), self.consultas()), ("trabajando", 1))
        self.assertEqual((self.estado(), self.consultas()), ("trabajando", 2))
        self.hora += agentes.LISTA_RECIENTE
        self.assertEqual((self.estado(reciente=True), self.consultas()), ("trabajando", 3))


class Nombres(unittest.TestCase):
    def test_el_titulo_es_la_tarea_sin_etiquetas_ni_puntero(self):
        self.assertEqual(agentes.titulo(TEXTO), "Añadir prueba de la cola")

    def test_un_titulo_largo_se_recorta(self):
        largo = agentes.titulo("Revisar una por una todas las pantallas del panel de ajustes y sus pestañas #auto")
        self.assertLessEqual(len(largo), 60)
        self.assertTrue(largo.endswith("…"))

    def test_el_worktree_sale_del_titulo_sin_acentos_ni_espacios_y_de_su_huella(self):
        self.assertEqual(agentes.worktree(TEXTO), "auto-anadir-prueba-de-la-cola-85f9c9")

    def test_dos_tareas_distintas_no_comparten_worktree(self):
        for una, otra in (
            ("Arreglar la pantalla de facturas del cliente nuevo: importes", "Arreglar la pantalla de facturas del cliente nuevo: fechas"),
            (f"{'Muy larga ' * 9}una", f"{'Muy larga ' * 9}otra"),  # iguales hasta en el título, que se recorta
            ("Починить очередь", "Починить счёт"),
            ("Mirar si el precio es < 3", "Mirar si el precio es > 3"),
            ("Pasar de A → B", "Pasar de A → C"),
        ):
            with self.subTest(una):
                self.assertNotEqual(agentes.worktree(f"{una} #auto"), agentes.worktree(f"{otra} #auto"))
                self.assertLessEqual(len(agentes.worktree(una)), 64)

    def test_lo_que_cambia_con_el_agente_ya_lanzado_no_cambia_su_worktree(self):
        suyo = agentes.worktree("Añadir prueba de la cola #auto")
        for ahora in ("Añadir prueba de la cola #revisar", "#revisar Añadir  prueba de la cola", TEXTO, "An\u0303adir prueba de la cola"):
            with self.subTest(ahora):
                self.assertEqual(agentes.worktree(ahora), suyo)

    def test_de_que_tarea_es_una_rama(self):
        larga = "Arreglar la pantalla de facturas del cliente nuevo cuando no hay "
        importes, fechas, otra = f"{larga}importes #auto", f"{larga}fechas #revisar", "Otra #auto"
        suya, de_antes, nombre = agentes.rama_de_tarea(importes), agentes.rama_de_antes(importes), agentes.titulo(importes)
        for que, rama, lineas, posibles in (
            ("con huella, la suya", suya, [importes, fechas], {suya}),
            ("con huella y sin ella en la nota, ninguna", suya, [fechas, otra], set()),
            ("de antes, la que se titula igual", de_antes, [importes, otra], {suya}),
            ("de antes, sin elegir entre dos", de_antes, [importes, fechas], {suya, agentes.rama_de_tarea(fechas)}),
            ("sin apuntar la rama, por el título", None, [importes, otra], {suya}),
        ):
            with self.subTest(que):
                self.assertEqual(agentes.tareas_posibles(rama, nombre, lineas), posibles)
        # Compartían rama, pero el título del agente dice de cuál es.
        cortas = ["Arreglar la pantalla de facturas del cliente: importes", "Arreglar la pantalla de facturas del cliente: fechas"]
        self.assertEqual(
            agentes.tareas_posibles(agentes.rama_de_antes(cortas[0]), agentes.titulo(cortas[1]), cortas), {agentes.rama_de_tarea(cortas[1])})

    def test_un_titulo_sin_letras_tambien_da_un_worktree(self):
        self.assertRegex(agentes.worktree("¿¡…!? #auto"), r"^auto-[a-z0-9-]+$")

    def test_la_sesion_se_llama_como_el_proyecto_y_la_tarea(self):
        self.assertEqual(agentes.nombre_de_sesion("Demo", TEXTO), "auto · Demo · Añadir prueba de la cola")

    def test_la_rama_la_dice_su_carpeta_y_si_no_se_deduce_la_de_antes(self):
        nombre = agentes.nombre_de_sesion("Demo", TEXTO)
        suya = "/repo/.claude/worktrees/auto-anadir-prueba-de-la-cola-85f9c9"
        self.assertEqual(agentes.rama_de(nombre, "Demo", suya), "worktree-auto-anadir-prueba-de-la-cola-85f9c9")
        for sin_worktree in (None, "/repo", "/repo/.claude/worktrees/a-mano"):  # antes de que Claude Code la dijera
            self.assertEqual(agentes.rama_de(nombre, "Demo", sin_worktree), "worktree-auto-anadir-prueba-de-la-cola")
        self.assertIsNone(agentes.rama_de("Errores backend en revision-codigo-main.md", "Demo"))


class Orden(Base):
    def orden(self, **opciones):
        return agentes.orden_de_lanzamiento(self.proyecto, self.configuracion, self.tarea, Path("/c/reglas.md"), **opciones)

    def test_lanza_en_segundo_plano_con_worktree_modo_automatico_boveda_e_instrucciones(self):
        orden = self.orden()
        self.assertEqual(
            orden[:-1],
            [
                "claude",
                "--bg",
                "-w",
                "auto-anadir-prueba-de-la-cola-85f9c9",
                "-n",
                "auto · Demo · Añadir prueba de la cola",
                "--permission-mode",
                "auto",
                "--add-dir",
                str(self.configuracion.boveda),
                "--append-system-prompt-file",
                "/c/reglas.md",
            ],
        )

    def test_el_encargo_es_la_tarea_tal_como_esta_en_la_boveda(self):
        encargo = self.orden()[-1]
        self.assertIn(TEXTO, encargo)
        self.assertFalse(encargo.startswith("-"))

    def test_lo_que_la_tarea_lleva_debajo_le_llega_en_las_instrucciones(self):
        self.assertNotIn("La tarea sigue", self.orden()[-1])
        self.assertNotIn("Lo que lleva debajo", agentes.instrucciones(self.proyecto, self.configuracion, self.tarea))
        (self.tarea,) = boveda.leer_tareas("- [ ] Arreglar la cola\n  de avisos #auto\n  - No tocar `${HOME}`\n")
        encargo = self.orden()[-1]
        self.assertIn("«Arreglar la cola de avisos #auto»", encargo)
        self.assertIn("«Lo que lleva debajo tu tarea»", encargo)
        self.assertNotIn("${HOME}", encargo)
        texto = agentes.instrucciones(self.proyecto, self.configuracion, self.tarea)
        self.assertTrue(texto.endswith("\n\n## Lo que lleva debajo tu tarea\n\n- No tocar `${HOME}`\n"), texto[-200:])

    def test_anadir_un_detalle_debajo_no_cambia_ni_su_nombre_ni_su_rama(self):
        (self.tarea,) = boveda.leer_tareas("- [ ] Arreglar la cola #auto\n")
        antes = self.orden()
        (self.tarea,) = boveda.leer_tareas("- [ ] Arreglar la cola #auto\n  Falla solo a veces.\n  - nota\n")
        self.assertEqual(self.orden()[:-1], antes[:-1])
        texto = agentes.instrucciones(self.proyecto, self.configuracion, self.tarea)
        self.assertIn("en la rama `worktree-auto-arreglar-la-cola-925ea3`", texto)
        self.assertIn("-auto-arreglar-la-cola-925ea3.afirmaciones.json", texto)

    def test_el_modelo_solo_se_pasa_si_la_configuracion_lo_pide(self):
        self.assertNotIn("--model", self.orden())
        self.configuracion.modelo_agente = "sonnet"
        orden = self.orden()
        self.assertEqual(orden[orden.index("--model") + 1], "sonnet")
        self.assertIn(TEXTO, orden[-1])

    def test_el_modelo_elegido_al_lanzar_manda_sobre_el_de_la_configuracion(self):
        self.configuracion.modelo_agente = "sonnet"
        orden = self.orden(modelo="haiku")
        self.assertEqual(orden[orden.index("--model") + 1], "haiku")
        self.assertEqual(orden.count("--model"), 1)
        self.assertIn(TEXTO, orden[-1])

    def test_se_puede_dar_la_ruta_de_claude(self):
        self.assertEqual(self.orden(claude="/opt/claude")[0], "/opt/claude")


class Modelos(Base):
    def opciones(self):
        return agentes.opciones_de_modelo(self.configuracion)

    def test_se_elige_entre_los_cuatro_modelos_que_claude_conoce_por_su_nombre_corto(self):
        self.assertEqual(list(agentes.MODELOS), ["fable", "opus", "sonnet", "haiku"])

    def test_sin_modelo_en_la_configuracion_hay_que_elegir_uno_por_su_nombre(self):
        opciones = self.opciones()
        self.assertEqual([opcion["id"] for opcion in opciones], ["fable", "opus", "sonnet", "haiku"])
        self.assertEqual([opcion["nombre"] for opcion in opciones], ["Fable", "Opus", "Sonnet", "Haiku"])
        self.assertFalse(any(opcion["defecto"] for opcion in opciones))
        self.assertTrue(all(opcion["nota"] for opcion in opciones))

    def test_el_modelo_de_la_configuracion_sale_marcado(self):
        self.configuracion.modelo_agente = "sonnet"
        opciones = self.opciones()
        self.assertEqual([opcion["id"] for opcion in opciones], ["fable", "opus", "sonnet", "haiku"])
        self.assertEqual([opcion["nombre"] for opcion in opciones if opcion["defecto"]], ["Sonnet"])

    def test_un_modelo_de_la_configuracion_que_no_es_de_la_lista_va_el_primero_con_su_nombre(self):
        self.configuracion.modelo_agente = "claude-sonnet-5-5"
        primera, *resto = self.opciones()
        self.assertEqual((primera["id"], primera["nombre"], primera["defecto"]), (None, "claude-sonnet-5-5", True))
        self.assertEqual(len(resto), 4)


class Instrucciones(Base):
    def test_llevan_el_resumen_del_proyecto_y_las_reglas_del_agente(self):
        texto = agentes.instrucciones(self.proyecto, self.configuracion, self.tarea)
        self.assertIn("Una cosa de prueba.", texto)
        self.assertIn("Busca primero en la bóveda.", texto)
        for regla in ("git push", "worktree-auto-anadir-prueba-de-la-cola-85f9c9", "#revisar", "no preguntes"):
            self.assertIn(regla, texto.replace("No preguntes", "no preguntes"))
        self.assertIn(str(self.notas / "Bitacora.md"), texto)
        self.assertIn(str(self.notas / "Tareas.md"), texto)

    def test_en_los_dos_idiomas_prohiben_firmar_los_commits(self):
        self.addCleanup(idioma.poner, idioma.actual())
        for codigo, regla in (("es", "No firmes tus commits: ni `Co-Authored-By`"), ("en", "Do not sign your commits: no `Co-Authored-By`")):
            with self.subTest(codigo):
                idioma.poner(codigo)
                self.assertIn(regla, agentes.instrucciones(self.proyecto, self.configuracion, self.tarea))

    def test_piden_las_afirmaciones_con_su_prueba_donde_las_buscara_managents(self):
        rutas = (self.notas / "Informes" / "a.afirmaciones.json", self.notas / "Informes" / "a.md")
        texto = agentes.instrucciones(self.proyecto, self.configuracion, self.tarea, rutas=rutas)
        self.assertIn(f"escribe en `{rutas[0]}` lo que has conseguido", texto)
        self.assertIn('{"afirmaciones": [{"afirmacion": "…", "orden": "…"}', texto)
        self.assertIn("«sin prueba»", texto)
        self.assertIn("ejecútala sola, en su propia llamada", texto)
        self.assertIn('"hecho": "…", "pregunta": "…"}', texto)

    def test_la_bitacora_la_escribe_managents_y_no_el_agente(self):
        self.addCleanup(idioma.poner, idioma.actual())
        for codigo, regla in (("es", "No escribas en `{}`"), ("en", "Do not write to `{}`")):
            with self.subTest(codigo):
                idioma.poner(codigo)
                texto = agentes.instrucciones(self.proyecto, self.configuracion, self.tarea)
                self.assertIn(regla.format(self.notas / "Bitacora.md"), texto)

    def test_en_ingles_solo_los_nombres_de_las_claves_van_en_espanol(self):
        self.addCleanup(idioma.poner, idioma.actual())
        idioma.poner("en")
        texto = " ".join(agentes.instrucciones(self.proyecto, self.configuracion, self.tarea).split())
        self.assertIn("Only those key names are in Spanish", texto)
        self.assertIn("write the text of every claim and pending item, and of `hecho` and `pregunta`, in English", texto)

    def test_piden_cargar_la_skill_de_escribir_y_verificar_antes_de_programar_y_antes_del_commit(self):
        texto = agentes.instrucciones(self.proyecto, self.configuracion, self.tarea)
        self.assertIn(
            "Antes de escribir código, carga la skill `escribir-y-verificar-codigo` con la herramienta Skill,"
            " y vuelve a cargarla antes de hacer el commit",
            " ".join(texto.split()),
        )

    def test_al_lanzar_las_rutas_llevan_la_fecha_y_la_hora_del_lanzamiento(self):
        self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea)
        (lanzada,) = self.maquina.lanzadas(["claude", "--bg"])
        fichero = Path(lanzada["orden"][lanzada["orden"].index("--append-system-prompt-file") + 1])
        self.assertIn(self.rutas["afirmaciones"], fichero.read_text(encoding="utf-8"))
        # La carpeta ya existe: el agente solo tiene que escribir su fichero.
        self.assertTrue(Path(self.rutas["afirmaciones"]).parent.is_dir())


class Borrar(Base):
    RAMA = "worktree-auto-anadir-prueba-de-la-cola-85f9c9"
    # Lo que contesta `claude rm` (2.1.353) cuando la rama no está en ningún remoto, aunque esté mezclada.
    SE_NIEGA = (
        f"kept {ID} — its worktree is still at “/repo/.claude/worktrees/auto-anadir-prueba-de-la-cola-85f9c9”\n"
        "  2 unpushed commits on “worktree-auto-anadir-prueba-de-la-cola-85f9c9”: 6777a55 “b” and 1 more. They exist on no remote,"
        " so deleting the worktree would lose them.\n"
        f"  push them and run 'claude rm {ID}' again, or discard the worktree and its commits: claude rm {ID}"
        " --discard-unpushed 6777a5538d1675b38a2bc6172d01d83320ba484a@1064f4f2d3211e2426aab9e1d9ea8c3c\n"
    )
    VALOR = "6777a5538d1675b38a2bc6172d01d83320ba484a@1064f4f2d3211e2426aab9e1d9ea8c3c"

    def setUp(self):
        super().setUp()
        (self.repo / ".claude" / "worktrees" / "auto-anadir-prueba-de-la-cola-85f9c9").mkdir(parents=True)

    def contiene(self, *ramas):
        refs = "".join(f"refs/heads/{rama}\n" for rama in ramas)
        self.maquina.responder(["git", "-C", str(self.repo), "for-each-ref"], servicios.Resultado(0, refs, ""))

    def test_si_claude_rm_puede_lo_borra_sin_descartar_nada(self):
        self.maquina.responder(["claude", "rm"], servicios.Resultado(0, f"removed {ID}\n", ""))
        self.agentes.borrar(self.proyecto, ID, self.RAMA)
        self.assertEqual([paso["orden"] for paso in self.maquina.lanzadas(["claude", "rm"])], [["claude", "rm", ID]])
        self.assertEqual(self.maquina.lanzadas(["git"]), [])

    def test_sin_remoto_descarta_sus_commits_solo_si_ya_estan_en_otra_rama(self):
        self.maquina.responder(["claude", "rm"], servicios.Resultado(1, self.SE_NIEGA, ""))
        self.maquina.responder(["claude", "rm", ID, "--discard-unpushed"], servicios.Resultado(0, f"removed {ID}\n", ""))
        self.contiene("main", self.RAMA)
        self.agentes.borrar(self.proyecto, ID, self.RAMA)
        self.assertEqual(
            [paso["orden"] for paso in self.maquina.lanzadas(["claude", "rm"])],
            [["claude", "rm", ID], ["claude", "rm", ID, "--discard-unpushed", self.VALOR]],
        )
        (estado,) = self.maquina.lanzadas(["git", "-C", str(self.repo / ".claude" / "worktrees" / "auto-anadir-prueba-de-la-cola-85f9c9")])
        self.assertEqual(estado["orden"][-3:], ["status", "--porcelain", "--untracked-files=all"])

    def test_si_su_rama_tiene_commits_que_no_estan_en_otra_no_se_borra(self):
        self.maquina.responder(["claude", "rm"], servicios.Resultado(1, self.SE_NIEGA, ""))
        self.contiene(self.RAMA)
        with self.assertRaises(agentes.Fallo) as fallo:
            self.agentes.borrar(self.proyecto, ID, self.RAMA)
        self.assertIn("commits que no están en ninguna otra rama", str(fallo.exception))
        self.assertEqual(len(self.maquina.lanzadas(["claude", "rm"])), 1)

    def test_si_su_worktree_tiene_cambios_sin_commit_no_se_borra(self):
        self.maquina.responder(["claude", "rm"], servicios.Resultado(1, self.SE_NIEGA, ""))
        self.contiene("main", self.RAMA)
        worktree = str(self.repo / ".claude" / "worktrees" / "auto-anadir-prueba-de-la-cola-85f9c9")
        self.maquina.responder(["git", "-C", worktree, "status"], servicios.Resultado(0, "?? notas.txt\n", ""))
        with self.assertRaises(agentes.Fallo) as fallo:
            self.agentes.borrar(self.proyecto, ID, self.RAMA)
        self.assertIn("cambios sin commit", str(fallo.exception))
        self.assertEqual(len(self.maquina.lanzadas(["claude", "rm"])), 1)

    def test_si_claude_se_niega_por_otra_cosa_se_cuenta_su_motivo(self):
        self.maquina.responder(["claude", "rm"], servicios.Resultado(1, "", "No background session with that id\n"))
        with self.assertRaises(agentes.Fallo) as fallo:
            self.agentes.borrar(self.proyecto, ID, self.RAMA)
        self.assertIn("No background session", str(fallo.exception))
        self.assertEqual(len(self.maquina.lanzadas(["claude", "rm"])), 1)

    def test_sin_rama_no_se_descarta_nada(self):
        self.maquina.responder(["claude", "rm"], servicios.Resultado(1, self.SE_NIEGA, ""))
        self.contiene("main")  # aunque git dijera que hay otra rama: sin saber cuál es la suya no se mira
        with self.assertRaises(agentes.Fallo) as fallo:
            self.agentes.borrar(self.proyecto, ID, None)
        self.assertIn("unpushed commits", str(fallo.exception))
        self.assertEqual(self.maquina.lanzadas(["git"]), [])
        self.assertEqual(len(self.maquina.lanzadas(["claude", "rm"])), 1)

    # Lo que contesta `claude rm` (2.1.353) con su servicio de fondo parado, a una sesión que se pasó a
    # segundo plano desde una conversación interactiva y se quedó esperando sin proceso (2026-12-21).
    SIN_SERVICIO = f"couldn't remove {ID} — the background service may be restarting. Try again in a moment.\n"
    PARADO = servicios.Resultado(1, "not running\n", "")
    EN_MARCHA = servicios.Resultado(0, "pid:     19516\nversion: 2.1.353\n", "")

    def claude_lanzadas(self):
        return [paso["orden"] for paso in self.maquina.ordenes if paso["orden"][0] in ("claude", "systemd-run")]

    def test_si_su_servicio_de_fondo_esta_parado_lo_arranca_la_para_y_la_quita(self):
        self.maquina.responder(["claude", "rm"], [servicios.Resultado(1, "", self.SIN_SERVICIO), servicios.Resultado(0, f"removed {ID}\n", "")])
        self.maquina.responder(["claude", "daemon", "status"], [self.PARADO, self.PARADO, self.EN_MARCHA])
        self.agentes.borrar(self.proyecto, ID, self.RAMA)
        ordenes = self.claude_lanzadas()
        servicio = agentes.orden_del_servicio("claude", "/usr/bin")
        self.assertEqual(ordenes, [
            ["claude", "rm", ID], ["claude", "daemon", "status"], servicio,
            ["claude", "daemon", "status"], ["claude", "daemon", "status"],
            ["claude", "stop", ID], ["claude", "rm", ID],
        ])
        self.assertEqual(len(self.esperas), 2)

    def test_si_su_servicio_de_fondo_no_arranca_lo_dice_y_no_la_toca(self):
        self.maquina.responder(["claude", "rm"], servicios.Resultado(1, "", self.SIN_SERVICIO))
        self.maquina.responder(["claude", "daemon", "status"], self.PARADO)
        with self.assertRaises(agentes.Fallo) as fallo:
            self.agentes.borrar(self.proyecto, ID, self.RAMA)
        self.assertIn("su servicio de fondo no arrancó", str(fallo.exception))
        self.assertEqual(len(self.maquina.lanzadas(["systemd-run"])), 1)
        self.assertEqual(self.maquina.lanzadas(["claude", "stop"]), [])
        self.assertEqual(len(self.maquina.lanzadas(["claude", "rm"])), 1)
        self.assertLessEqual(sum(self.esperas), agentes.ESPERA_DEL_SERVICIO)

    def test_si_su_servicio_ya_esta_en_marcha_no_lanza_otro(self):
        self.maquina.responder(["claude", "rm"], [servicios.Resultado(1, "", self.SIN_SERVICIO), servicios.Resultado(0, f"removed {ID}\n", "")])
        self.maquina.responder(["claude", "daemon", "status"], self.EN_MARCHA)
        self.agentes.borrar(self.proyecto, ID, self.RAMA)
        self.assertEqual(self.maquina.lanzadas(["systemd-run"]), [])
        self.assertEqual(len(self.maquina.lanzadas(["claude", "rm"])), 2)

    def test_si_no_se_puede_parar_tampoco_se_quita(self):
        self.maquina.responder(["claude", "rm"], servicios.Resultado(1, "", self.SIN_SERVICIO))
        self.maquina.responder(["claude", "daemon", "status"], self.EN_MARCHA)
        self.maquina.responder(["claude", "stop"], servicios.Resultado(1, "", "No session matching it\n"))
        with self.assertRaises(agentes.Fallo) as fallo:
            self.agentes.borrar(self.proyecto, ID, self.RAMA)
        self.assertIn("No session matching it", str(fallo.exception))
        self.assertEqual(len(self.maquina.lanzadas(["claude", "rm"])), 1)

    def test_solo_borra_identificadores_de_sesion_en_segundo_plano(self):
        for malo in ("--all", "zzzz", "", None):
            with self.subTest(malo=malo), self.assertRaises(agentes.Fallo):
                self.agentes.borrar(self.proyecto, malo, self.RAMA)
        self.assertEqual(self.maquina.lanzadas(["claude", "rm"]), [])


class ServicioDeFondo(unittest.TestCase):
    def test_se_arranca_como_lo_arranca_claude_y_en_su_propia_unidad(self):
        orden = agentes.orden_del_servicio("/bin/claude", "/usr/bin")
        corte = orden.index("--")
        self.assertEqual(orden[:2], ["systemd-run", "--user"])
        self.assertIn("--unit=managents-servicio-de-claude", orden[:corte])
        self.assertIn("--collect", orden[:corte])
        self.assertIn("--setenv=PATH=/usr/bin", orden[:corte])
        # Como `claude --bg`: se va solo cuando no le queda ninguna sesión ni cliente.
        self.assertEqual(orden[corte + 1 :], ["/bin/claude", "daemon", "run", "--origin", "transient"])


class IdLanzado(unittest.TestCase):
    def test_sale_de_lo_que_imprime_claude_al_lanzar(self):
        self.assertEqual(agentes.id_lanzado(LANZADO), ID)

    def test_si_claude_no_lo_dice_no_se_inventa(self):
        self.assertIsNone(agentes.id_lanzado("Workspace not trusted. Run `claude` in /repo once.\n"))


class Tope(unittest.TestCase):
    def test_es_un_temporizador_de_systemd_que_para_al_agente(self):
        orden = agentes.orden_de_tope(ID, 1901, "/bin/claude", "/usr/bin", "/datos/con $dolar.tope")
        corte = orden.index("--")
        self.assertEqual(orden[:2], ["systemd-run", "--user"])
        self.assertIn(f"--unit=managents-tope-{ID}", orden[:corte])
        self.assertIn("--on-startup=1901", orden[:corte])
        self.assertIn("--setenv=PATH=/usr/bin", orden[:corte])
        self.assertEqual(orden[corte + 1 : corte + 3], ["/bin/sh", "-c"])
        _, entorno = al_saltar(orden)
        self.assertEqual([entorno[clave] for clave in ("TOPE_CLAUDE", "TOPE_AGENTE", "TOPE_MARCA")], ["/bin/claude", ID, "/datos/con $dolar.tope"])

    def test_lo_que_ejecuta_no_lleva_ningun_dolar(self):
        """Al recargar systemd sus unidades dobla los `$$`, y el shell leía su PID en vez de la orden: no paraba al agente."""
        for orden in (
            agentes.orden_de_tope(ID, 1901, "/con $/claude", "/usr/bin", "/datos/con $dolar.tope"),
            agentes.orden_de_tope_provisional("auto-x-1234", 1901, "/con $/claude", "/usr/bin", "/con $", "Quitar $1", "/con $"),
        ):
            self.assertNotIn("$", " ".join(al_saltar(orden)[0]))

    def test_si_tope_py_no_puede_ni_arrancar_lo_para_igual_y_sin_marca(self):
        with tempfile.TemporaryDirectory(prefix='con "$1" y espacios ') as carpeta:
            claude, marca = Path(carpeta) / "claude", Path(carpeta) / "suya.tope"
            claude.write_text('#!/bin/sh\necho "$@" > "$(dirname "$0")/paradas"\n', encoding="utf-8")
            claude.chmod(0o755)
            marca.write_text("puesto\n", encoding="utf-8")
            with mock.patch.object(agentes, "TOPE", Path(carpeta) / "ya-no-esta.py"):
                orden, entorno = al_saltar(agentes.orden_de_tope(ID, 1, str(claude), os.environ["PATH"], marca))
            self.assertEqual(subprocess.run(orden, env=entorno, timeout=20, check=False, capture_output=True).returncode, 0)
            self.assertEqual((Path(carpeta) / "paradas").read_text(encoding="utf-8"), f"stop {ID}\n")
            self.assertFalse(marca.exists())


class Provisional(unittest.TestCase):
    """Lo que hace el provisional al saltar, con un `claude` y un `systemctl` de mentira."""

    NOMBRE = "auto · Demo · Añadir prueba de la cola"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.raiz = Path(tmp.name)
        self.worktree = self.raiz / "repo" / ".claude" / "worktrees" / "auto-x"
        self.guion("claude", '[ "$1" = agents ] && exec cat lista\necho "$@" >> paradas')
        self.guion("systemctl", 'grep -qxF "$4" con_tope')  # is-active --quiet <unidad>
        (self.raiz / "con_tope").touch()
        entorno = mock.patch.dict(os.environ, {"PATH": f"{self.raiz}:{os.environ['PATH']}"})
        entorno.start()
        self.addCleanup(entorno.stop)
        self.esperas = []
        dormir = mock.patch.object(tope, "time", mock.Mock(sleep=self.esperas.append))  # no el de `subprocess`
        dormir.start()
        self.addCleanup(dormir.stop)

    def guion(self, nombre, cuerpo):
        (self.raiz / nombre).write_text(f'#!/bin/sh\ncd "{self.raiz}" || exit 9\n{cuerpo}\n', encoding="utf-8")
        (self.raiz / nombre).chmod(0o755)

    def salta(self, *sesiones):
        (self.raiz / "lista").write_text(json.dumps(sesiones), encoding="utf-8")
        return tope.provisional(str(self.raiz / "claude"), str(self.worktree), self.NOMBRE, str(self.raiz))

    def paradas(self):
        fichero = self.raiz / "paradas"
        return fichero.read_text(encoding="utf-8").splitlines() if fichero.exists() else []

    def suya(self, **cambios):
        return sesion(**{"cwd": str(self.worktree), "name": self.NOMBRE, **cambios})

    def test_para_al_que_se_quedo_sin_tope_y_lo_deja_dicho(self):
        self.assertEqual(self.salta(self.suya()), 0)
        self.assertEqual(self.paradas(), [f"stop {ID}"])
        self.assertEqual((self.raiz / f"{ID}.tope").read_text(encoding="utf-8"), "salto\n")

    def test_no_toca_a_nadie_mas(self):
        otro = str(self.worktree.with_name("auto-x2"))
        for que, ajena in {
            "abierta a mano en su worktree": self.suya(name="Mirar qué hizo"),
            "otra tarea que empieza igual": self.suya(cwd=otro),
            "en la carpeta del repo": self.suya(cwd=str(self.raiz / "repo")),
            "sin carpeta": self.suya(cwd=None),
            "con alguien delante": self.suya(kind="interactive"),
            "ya parado": self.suya(state="stopped", pid=None),
            "ya terminado": self.suya(state="done", pid=None),
        }.items():
            with self.subTest(que):
                self.assertEqual(self.salta(ajena), 0)
                self.assertEqual(self.paradas(), [])
        self.assertEqual(self.salta(), 0)
        self.assertEqual(self.esperas, [])  # y no insiste: no hay nada que parar

    def test_si_ya_tiene_el_suyo_manda_ese(self):
        (self.raiz / "con_tope").write_text(f"managents-tope-{ID}*.timer\n", encoding="utf-8")  # también el renovado
        self.assertEqual(self.salta(self.suya(), self.suya(id="aaaaaaaa")), 0)
        self.assertEqual(self.paradas(), ["stop aaaaaaaa"])

    def test_si_la_lista_no_contesta_o_no_se_deja_parar_insiste(self):
        for guion in ('[ -e ya ] || exit 1\n[ "$1" = agents ] && exec cat lista\necho "$@" >> paradas',
                      '[ "$1" = agents ] && exec cat lista\n[ -e ya ] || exit 1\necho "$@" >> paradas'):
            with self.subTest(guion):
                self.guion("claude", guion)
                (self.raiz / "ya").unlink(missing_ok=True)
                (self.raiz / "paradas").unlink(missing_ok=True)
                with mock.patch.object(tope.time, "sleep", lambda _: (self.raiz / "ya").touch()):
                    self.assertEqual(self.salta(self.suya()), 0)
                self.assertEqual(self.paradas(), [f"stop {ID}"])

    def test_si_se_le_ha_caido_el_proceso_espera_a_que_claude_lo_levante(self):
        # Mientras tanto sale sin proceso y con la carpeta del repo, como cualquier otra tarea que empiece igual.
        for estado in ("working", "blocked"):
            with self.subTest(estado):
                (self.raiz / "paradas").unlink(missing_ok=True)
                caido = self.suya(cwd=str(self.raiz / "repo"), state=estado, pid=None)
                levantado = json.dumps([self.suya(state=estado)])
                with mock.patch.object(tope.time, "sleep", lambda _: (self.raiz / "lista").write_text(levantado, encoding="utf-8")):
                    self.assertEqual(self.salta(caido), 0)
                self.assertEqual(self.paradas(), [f"stop {ID}"])

    def test_si_el_caido_era_otra_tarea_no_la_para(self):
        caida = self.suya(cwd=str(self.raiz / "repo"), pid=None)
        levantada = json.dumps([self.suya(cwd=str(self.worktree.with_name("auto-x2")))])
        with mock.patch.object(tope.time, "sleep", lambda _: (self.raiz / "lista").write_text(levantada, encoding="utf-8")):
            self.assertEqual(self.salta(caida), 0)
        self.assertEqual(self.paradas(), [])

    def test_no_insiste_para_siempre(self):
        self.guion("claude", "exit 1")
        self.assertEqual(self.salta(self.suya()), 1)
        self.assertEqual(len(self.esperas), tope.INTENTOS - 1)

    def test_la_orden_del_temporizador_llega_entera_aunque_la_tarea_lleve_signos(self):
        nombre = 'auto · Demo · Quitar ${HOME} y "50 %" de $1'
        orden = agentes.orden_de_tope_provisional(
            "auto-x-1234", 1901, str(self.raiz / "claude"), os.environ["PATH"], self.worktree, nombre, self.raiz)
        self.assertIn("--unit=managents-tope-auto-x-1234", orden[: orden.index("--")])
        (self.raiz / "lista").write_text(json.dumps([self.suya(name=nombre)]), encoding="utf-8")
        orden, entorno = al_saltar(orden)
        self.assertEqual(subprocess.run(orden, env=entorno, timeout=20, check=False).returncode, 0)
        self.assertEqual(self.paradas(), [f"stop {ID}"])


class RenovarElTope(Base):
    SUYO = f"managents-tope-{ID}.timer"

    def setUp(self):
        super().setUp()
        self.maquina.temporizadores = {self.SUYO: 500, "managents-tope-aaaaaaaa.timer": 600}

    def suyos(self):
        return {unidad: vence for unidad, vence in self.maquina.temporizadores.items() if unidad != "managents-tope-aaaaaaaa.timer"}

    def hacer(self, que):
        que(ID, 30, self.configuracion.datos)

    def test_se_cuenta_desde_que_arranco_systemd_para_que_recargarlo_no_lo_empiece_de_nuevo(self):
        """Con `--on-active`, cada `systemctl --user daemon-reload` volvía a dar el tope entero."""
        self.hacer(self.agentes.poner_tope)
        (tope,) = self.maquina.lanzadas(["systemd-run"])
        self.assertIn("--on-startup=1901", tope["orden"])  # lleva 100,2 segundos en marcha: 30 minutos más, sin quedarse corto
        self.assertFalse([parte for parte in tope["orden"] if parte.startswith("--on-active")])

    def test_al_que_ya_lo_tiene_se_le_pone_otro_antes_de_quitarle_el_suyo(self):
        for que in (self.agentes.poner_tope, self.agentes.renovar_tope):
            with self.subTest(que.__name__):
                self.maquina.ordenes.clear()
                antes = list(self.suyos())
                self.hacer(que)
                self.assertEqual(list(self.suyos().values()), [1901])
                self.assertNotEqual(list(self.suyos()), antes)
                puesto, quitado = [paso["orden"] for paso in self.maquina.ordenes if paso["orden"][2] not in ("show", "list-units")]
                self.assertEqual((puesto[0], quitado), ("systemd-run", ["systemctl", "--user", "stop", *antes]))

    def test_si_no_se_puede_poner_el_nuevo_se_queda_el_de_antes(self):
        for roto in (["systemd-run"], CUANDO_ARRANCO):
            for que in (self.agentes.poner_tope, self.agentes.renovar_tope):
                with self.subTest(roto=roto, que=que.__name__):
                    self.maquina.respuestas.clear()
                    self.maquina.responder(roto, servicios.Resultado(1, "", "sin bus\n"))
                    with self.assertRaisesRegex(agentes.Fallo, "sin bus"):
                        self.hacer(que)
                    self.assertEqual(self.suyos(), {self.SUYO: 500})

    def test_dos_que_lo_renuevan_a_la_vez_no_lo_dejan_sin_tope(self):
        """Los dos han visto el mismo temporizador; la siguiente renovación deja uno."""
        de_antes = list(self.suyos())
        with mock.patch.object(self.agentes, "_temporizadores", return_value=de_antes):
            self.hacer(self.agentes.renovar_tope)
            self.hacer(self.agentes.renovar_tope)
        self.assertEqual(list(self.suyos().values()), [1901, 1901])
        self.hacer(self.agentes.renovar_tope)
        self.assertEqual(list(self.suyos().values()), [1901])

    def test_a_quien_ya_no_lo_tiene_se_le_pone_uno(self):
        del self.maquina.temporizadores[self.SUYO]
        self.agentes.poner_tope(ID, 5, self.configuracion.datos)
        self.assertEqual(self.suyos(), {self.SUYO: 401})
        self.assertEqual(self.maquina.ordenes[-1]["orden"], agentes.orden_de_tope(ID, 401, "claude", "/usr/bin", self.marca))

    def test_si_no_se_puede_poner_se_dice_por_que(self):
        del self.maquina.temporizadores[self.SUYO]
        for roto, respuesta, motivo in (
            (["systemd-run"], servicios.Resultado(1, "", "Failed to connect to bus\n"), "Failed to connect to bus"),
            (["systemctl", "--user", "list-units"], servicios.Resultado(1, "", "sin systemd\n"), "sin systemd"),
            (CUANDO_ARRANCO, servicios.Resultado(0, "\n", ""), "systemd no ha dicho cuándo arrancó"),
        ):
            with self.subTest(roto):
                self.maquina.respuestas.clear()
                self.maquina.responder(roto, respuesta)
                with self.assertRaises(agentes.Fallo) as error:
                    self.hacer(self.agentes.poner_tope)
                self.assertIn(f"no se pudo poner el tope de tiempo ({motivo}", str(error.exception))

    def test_renovar_no_crea_el_que_ya_no_existe(self):
        del self.maquina.temporizadores[self.SUYO]
        self.hacer(self.agentes.renovar_tope)
        self.assertEqual(self.suyos(), {})

    def test_pararlo_quita_tambien_el_renovado(self):
        self.hacer(self.agentes.renovar_tope)
        self.agentes.parar(self.proyecto, ID)
        self.assertEqual(self.maquina.temporizadores, {"managents-tope-aaaaaaaa.timer": 600})

    def test_un_identificador_que_no_lo_parece_no_llega_a_systemd(self):
        for que in (self.agentes.poner_tope, self.agentes.renovar_tope):
            with self.assertRaises(agentes.Fallo):
                que("--all", 30, self.configuracion.datos)
        self.assertEqual(self.maquina.ordenes, [])


class Lista(Base):
    def listar(self, *sesiones):
        # Las carpetas de ejemplo («/repo/…») pasan a ser las del repo de la prueba.
        sesiones = [{**s, "cwd": s["cwd"].replace("/repo", str(self.repo), 1)} if "cwd" in s else s for s in sesiones]
        self.maquina.responder(["claude", "agents"], servicios.Resultado(0, json.dumps(sesiones), ""))
        return self.agentes.listar(self.proyecto)

    def test_pregunta_por_todas_las_sesiones_tambien_las_terminadas(self):
        self.listar()
        (paso,) = self.maquina.lanzadas(["claude", "agents"])
        self.assertEqual(paso["orden"], ["claude", "agents", "--json", "--all"])

    def test_son_del_proyecto_las_de_su_carpeta_y_las_de_los_worktrees_de_sus_agentes(self):
        # Claude Code 2.1.353 da a un agente lanzado con `-w` la carpeta de su worktree.
        del_repo = sesion(id="aaaaaaaa", cwd="/repo")
        del_worktree = sesion(id="bbbbbbbb", cwd="/repo/.claude/worktrees/auto-x")
        de_otro = sesion(id="cccccccc", cwd="/otro/.claude/worktrees/auto-x")
        de_una_subcarpeta = sesion(id="dddddddd", cwd="/repo/backend")
        parecido = sesion(id="eeeeeeee", cwd="/repo/.claude/worktrees-viejos/auto-x")
        sin_carpeta = sesion(id="ffffffff", cwd=None)
        listados = self.listar(del_repo, del_worktree, de_otro, de_una_subcarpeta, parecido, sin_carpeta)
        self.assertEqual(sorted(agente["id"] for agente in listados), ["aaaaaaaa", "bbbbbbbb"])

    def test_solo_cuenta_las_sesiones_en_segundo_plano(self):
        interactiva = sesion(id=None, kind="interactive", name="projects-e0", state=None)
        self.assertEqual([agente["id"] for agente in self.listar(sesion(), interactiva)], [ID])

    def test_cuenta_que_hace_cada_una_y_cuales_lanzo_managents(self):
        ajena = sesion(id="b67bcced", name="Errores backend", state="blocked", status=None, pid=None)
        propia, otra = self.listar(sesion(), ajena)
        self.assertEqual(
            propia,
            {
                "id": ID,
                "nombre": "auto · Demo · Añadir prueba de la cola",
                "tarea": "Añadir prueba de la cola",
                "auto": True,
                "estado": "trabajando",
                "fallido": False,
                "vivo": True,
                "desde": "2026-11-12T21:58:57.284Z",
                "rama": "worktree-auto-anadir-prueba-de-la-cola-85f9c9",
                "sesion": SESION,
                "quieto": False,
            },
        )
        self.assertEqual(
            (otra["tarea"], otra["auto"], otra["estado"], otra["vivo"], otra["rama"]),
            ("Errores backend", False, "esperando", False, None),
        )

    def test_una_sesion_terminada_o_parada_lo_dice(self):
        (terminada,) = self.listar(sesion(state="done", status="idle"))
        self.assertEqual((terminada["estado"], terminada["vivo"]), ("terminado", True))
        (parada,) = self.listar(sesion(state="done", status=None, pid=None, cwd="/repo"))
        self.assertEqual((parada["estado"], parada["vivo"]), ("terminado", False))

    def test_una_sesion_que_se_paro_sin_acabar_no_pasa_por_terminada(self):
        # Lo que devuelve claude tras `claude stop` (a mano o por el tope) si aún no había acabado.
        (cortada,) = self.listar(sesion(state="stopped", status=None, pid=None, cwd="/repo"))
        self.assertEqual((cortada["estado"], cortada["vivo"]), ("parado", False))

    def test_una_sesion_recien_lanzada_ya_cuenta_como_viva(self):
        # Durante el primer segundo claude la da por «working» sin haber apuntado aún su proceso.
        (nueva,) = self.listar(sesion(state="working", status=None, pid=None))
        self.assertEqual((nueva["estado"], nueva["vivo"]), ("trabajando", True))

    def test_dice_si_esta_quieta_aunque_claude_la_de_por_trabajando(self):
        (despertada,) = self.listar(sesion(state="working", status="idle"))
        self.assertEqual((despertada["estado"], despertada["quieto"]), ("trabajando", True))

    def test_las_mas_recientes_van_primero(self):
        vieja = sesion(id="aaaaaaaa", startedAt=1794000000000)
        self.assertEqual([agente["id"] for agente in self.listar(vieja, sesion())], [ID, "aaaaaaaa"])

    def test_si_claude_no_contesta_con_una_lista_es_un_fallo(self):
        self.maquina.responder(["claude", "agents"], servicios.Resultado(0, "no es json", ""))
        with self.assertRaises(agentes.Fallo):
            self.agentes.listar(self.proyecto)

    def test_si_falta_claude_se_dice(self):
        self.maquina.responder(["claude"], FileNotFoundError(2, "No such file or directory", "claude"))
        with self.assertRaises(agentes.Fallo) as error:
            self.agentes.listar(self.proyecto)
        self.assertIn("claude", str(error.exception))


class Lanzar(Base):
    def test_escribe_las_instrucciones_lanza_en_la_carpeta_del_proyecto_y_pone_el_tope(self):
        resultado = self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea)
        self.assertEqual(resultado, {"id": ID, "tope": 30, "modelo": None, **self.rutas})

        (lanzada,) = self.maquina.lanzadas(["claude", "--bg"])
        self.assertEqual(Path(lanzada["directorio"]), self.repo)
        fichero = Path(lanzada["orden"][lanzada["orden"].index("--append-system-prompt-file") + 1])
        self.assertTrue(fichero.is_relative_to(self.configuracion.cache))
        self.assertIn("git push", fichero.read_text(encoding="utf-8"))

        (tope,) = self.maquina.lanzadas(PONER_SU_TOPE)
        self.assertEqual(tope["orden"], agentes.orden_de_tope(ID, 1901, "claude", "/usr/bin", self.marca))
        # Sin un momento sin tope: el provisional va antes de lanzarlo y se quita cuando ya tiene el suyo.
        (provisional,) = self.provisionales()
        self.assertEqual(
            [paso["orden"] for paso in self.maquina.ordenes if paso["orden"][:3] != CUANDO_ARRANCO][-4:],
            [provisional, lanzada["orden"], tope["orden"], self.quitar(provisional)])
        self.assertEqual(self.maquina.temporizadores, {f"managents-tope-{ID}.timer": 1901})

    def provisionales(self):
        return [paso["orden"] for paso in self.maquina.lanzadas(["systemd-run"]) if paso["orden"][: len(PONER_SU_TOPE)] != PONER_SU_TOPE]

    @staticmethod
    def quitar(orden):
        return ["systemctl", "--user", "stop", orden[4].removeprefix("--unit=") + "*.timer"]

    def test_si_managents_se_cierra_antes_de_ponerle_su_tope_se_queda_el_provisional(self):
        class SeCae(BaseException):
            """No se ejecuta nada de lo que iba detrás."""

        with mock.patch.object(self.agentes, "_crear_tope", side_effect=SeCae), self.assertRaises(SeCae):
            self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea)
        (provisional,) = self.provisionales()
        self.assertEqual(len(self.maquina.lanzadas(["claude", "--bg"])), 1)
        self.assertEqual(self.maquina.lanzadas(["systemctl", "--user", "stop"]), [])
        self.assertIn("--on-startup=1901", provisional)
        _, entorno = al_saltar(provisional)
        self.assertEqual(
            [entorno[f"TOPE_{clave}"] for clave in ("CLAUDE", "WORKTREE", "NOMBRE", "MARCAS")],
            ["claude", str(self.repo / ".claude" / "worktrees" / "auto-anadir-prueba-de-la-cola-85f9c9"),
             "auto · Demo · Añadir prueba de la cola", str(self.configuracion.datos / "agentes")])

    def test_el_provisional_se_quita_solo_si_consta_que_no_queda_ninguno_sin_tope(self):
        sin_confianza = servicios.Resultado(0, "Added folder not trusted: /x. Leave out its --add-dir\n", "")
        for respuesta, se_quita in (
            (servicios.Resultado(1, "", "no\n"), True),
            (FileNotFoundError(2, "No existe"), True),
            (sin_confianza, True),
            (servicios.Resultado(None, "", ""), False),  # cortada: puede salir después
            (servicios.Resultado(0, "algo inesperado\n", ""), False),
        ):
            with self.subTest(respuesta):
                self.maquina.ordenes.clear()
                self.maquina.responder(["claude", "--bg"], respuesta)
                with self.assertRaises(agentes.Fallo):
                    self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea)
                (provisional,) = self.provisionales()
                quitados = [paso["orden"] for paso in self.maquina.lanzadas(["systemctl", "--user", "stop"])]
                self.assertEqual(quitados, [self.quitar(provisional)] if se_quita else [])

    def test_sin_el_provisional_no_se_lanza(self):
        for respuesta in (servicios.Resultado(1, "", "sin bus\n"), FileNotFoundError(2, "No existe"), servicios.Resultado(None, "", "")):
            with self.subTest(respuesta):
                self.maquina.responder(["systemd-run"], respuesta)
                with self.assertRaisesRegex(agentes.Fallo, "así que no se ha lanzado el agente") as error:
                    self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea)
                self.assertNotIsInstance(error.exception, agentes.SinRespuesta)  # se sabe que no hay agente
        self.assertEqual(self.maquina.lanzadas(["claude", "--bg"]), [])

    def test_cada_lanzamiento_tiene_su_provisional(self):
        """Dos ManAgents a la vez con la misma tarea: el que falla no le quita el suyo al otro."""
        for _ in range(2):
            self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea)
        una, otra = self.provisionales()
        self.assertNotEqual(una[4], otra[4])

    def test_la_demostracion_no_pone_ninguno(self):
        self.agentes.claude = "/demo/" + agentes.CLAUDE_DE_MENTIRA
        self.maquina.responder([self.agentes.claude], servicios.Resultado(1, "", "aquí no hay agentes\n"))
        with self.assertRaisesRegex(agentes.Fallo, "aquí no hay agentes"):
            self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea)
        self.assertEqual(self.maquina.lanzadas(["systemd-run"]), [])

    def ajustes(self):
        self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea)
        orden = self.maquina.lanzadas(["claude", "--bg"])[-1]["orden"]
        return Path(orden[orden.index("--settings") + 1])

    def test_lleva_como_ponerse_nombre_en_un_fichero_solo_suyo(self):
        fichero = self.ajustes()
        self.assertTrue(fichero.is_relative_to(self.configuracion.cache))
        self.assertIn("auto-anadir-prueba-de-la-cola-85f9c9", fichero.name)
        ajustes = json.loads(fichero.read_text(encoding="utf-8"))
        nombre = str(vivo.fichero_de_nombre(self.rutas["afirmaciones"]))
        self.assertEqual(ajustes["env"], {"MANAGENTS_NOMBRE": nombre})
        self.assertEqual(ajustes["permissions"]["allow"], [f"Bash({vivo.orden_de_nombrar()} *)"])
        self.assertEqual(set(ajustes["hooks"]), {"SessionStart", "UserPromptSubmit"})
        (grupo,) = ajustes["hooks"]["UserPromptSubmit"]
        self.assertIn("recordar.py", grupo["hooks"][0]["command"])
        self.assertIn(nombre, grupo["hooks"][0]["command"])

    def test_y_ademas_los_controles_de_las_reglas_si_el_proyecto_los_tiene(self):
        controles = reglas.ganchos(self.configuracion, "agente")
        with mock.patch.object(agentes.reglas, "ganchos_del_agente", return_value=controles):
            ganchos = json.loads(self.ajustes().read_text(encoding="utf-8"))["hooks"]
        self.assertEqual(ganchos["PreToolUse"], controles["PreToolUse"])
        self.assertEqual(ganchos["SessionStart"][:1], controles["SessionStart"])
        self.assertEqual([len(ganchos[suceso]) for suceso in ("SessionStart", "UserPromptSubmit")], [3, 1])

    def test_maven_puede_bajar_dependencias_sin_que_se_enteren_los_ganchos_de_la_persona(self):
        ajustes = json.loads(self.ajustes().read_text(encoding="utf-8"))
        self.assertTrue([grupo for grupo in ajustes["hooks"]["SessionStart"] if "maven-aislado.xml" in grupo["hooks"][0]["command"]])
        self.assertNotIn("MAVEN_ARGS", ajustes["env"])

    def test_sus_ordenes_van_aisladas_tenga_reglas_el_proyecto_o_no(self):
        for controles in (None, reglas.ganchos(self.configuracion, "agente")):
            with self.subTest(controles), mock.patch.object(agentes.reglas, "ganchos_del_agente", return_value=controles):
                ajustes = json.loads(self.ajustes().read_text(encoding="utf-8"))
                self.assertIs(ajustes["sandbox"]["enabled"], True)
                self.assertIn(str(Path(self.rutas["afirmaciones"]).parent), ajustes["sandbox"]["filesystem"]["allowWrite"])
                self.assertIn(f"Edit(/{self.configuracion.boveda / 'Agente'}/**)", ajustes["permissions"]["deny"])
        orden = self.maquina.lanzadas(["claude", "--bg"])[-1]["orden"]
        instrucciones = Path(orden[orden.index("--append-system-prompt-file") + 1]).read_text(encoding="utf-8")
        self.assertIn("## Tus órdenes van aisladas", instrucciones)
        self.assertIn(str(self.configuracion.boveda / "Agente"), instrucciones)

    def test_si_no_se_puede_aislar_no_se_lanza(self):
        self.maquina.responder(["bwrap"], FileNotFoundError(2, "No existe"))
        with self.assertRaisesRegex(agentes.Fallo, "falta «bwrap»: instala el paquete bubblewrap"):
            self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea)
        self.assertEqual(self.maquina.lanzadas(["claude", "--bg"]), [])

    def test_el_tope_es_el_de_la_configuracion(self):
        self.configuracion.tope_agente = 5
        self.assertEqual(self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea)["tope"], 5)
        topes = self.maquina.lanzadas(["systemd-run"])
        self.assertEqual(["--on-startup=401" in tope["orden"] for tope in topes], [True, True])

    def test_se_puede_elegir_el_modelo_al_lanzar(self):
        self.configuracion.modelo_agente = "sonnet"
        resultado = self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea, modelo="haiku")
        self.assertEqual(resultado, {"id": ID, "tope": 30, "modelo": "haiku", **self.rutas})
        (lanzada,) = self.maquina.lanzadas(["claude", "--bg"])
        self.assertEqual(lanzada["orden"][lanzada["orden"].index("--model") + 1], "haiku")

    def test_sin_elegir_modelo_se_usa_el_de_la_configuracion(self):
        self.configuracion.modelo_agente = "sonnet"
        self.assertEqual(self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea)["modelo"], "sonnet")

    def test_un_modelo_que_no_esta_en_la_lista_no_llega_a_la_orden(self):
        for malo in ("otro-modelo", "--dangerously-skip-permissions", "", 5, ["haiku"]):
            with self.subTest(malo):
                with self.assertRaises(agentes.Fallo):
                    self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea, modelo=malo)
        self.assertEqual(self.maquina.ordenes, [])

    def test_si_claude_se_niega_se_cuenta_su_motivo_y_no_se_pone_tope(self):
        motivo = "Workspace not trusted. Run `claude` in /repo once and accept the trust prompt, then retry.\n"
        self.maquina.responder(["claude", "--bg"], servicios.Resultado(1, motivo, ""))
        with self.assertRaises(agentes.Fallo) as error:
            self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea)
        self.assertIn("Workspace not trusted", str(error.exception))
        self.assertEqual(self.maquina.lanzadas(PONER_SU_TOPE), [])

    def test_una_carpeta_sin_confianza_se_explica_en_espanol_con_el_arreglo(self):
        # Claude Code 2.1.x se niega con código 0 y sin id de sesión.
        motivo = "Added folder not trusted: /home/usuario/Boveda. Leave out its --add-dir or, if you trust it, start `claude` there once.\n"
        for resultado in (servicios.Resultado(0, motivo, ""), servicios.Resultado(1, "", motivo)):
            with self.subTest(codigo=resultado.codigo):
                self.maquina.responder(["claude", "--bg"], resultado)
                with self.assertRaises(agentes.Fallo) as error:
                    self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea)
                self.assertIn("no se fía", str(error.exception))
                self.assertIn("cd /home/usuario/Boveda && claude", str(error.exception))
                self.assertNotIn("Added folder", str(error.exception))
        self.assertEqual(self.maquina.lanzadas(PONER_SU_TOPE), [])

    def test_no_se_lanzan_dos_agentes_sobre_la_misma_tarea(self):
        (self.repo / ".claude" / "worktrees" / "auto-anadir-prueba-de-la-cola-85f9c9").mkdir(parents=True)
        with self.assertRaises(agentes.Fallo) as error:
            self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea)
        self.assertIn("auto-anadir-prueba-de-la-cola-85f9c9", str(error.exception))
        self.assertEqual(self.maquina.ordenes, [])

    def test_solo_toma_tareas_abiertas_marcadas_para_el_agente(self):
        for texto in ("- [ ] Sin etiqueta", "- [x] Ya hecha #auto", "- [ ] Esperando revisión #revisar"):
            with self.subTest(texto):
                (tarea,) = boveda.leer_tareas(texto + "\n")
                with self.assertRaises(agentes.Fallo):
                    self.agentes.lanzar(self.proyecto, self.configuracion, tarea)
        self.assertEqual(self.maquina.ordenes, [])

    def test_si_no_se_puede_poner_el_tope_el_agente_se_para(self):
        self.maquina.responder(PONER_SU_TOPE, servicios.Resultado(1, "", "Failed to start transient timer unit\n"))
        with self.assertRaises(agentes.Fallo) as error:
            self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea)
        self.assertIn("tope", str(error.exception))
        self.assertEqual([paso["orden"] for paso in self.maquina.lanzadas(["claude", "stop"])], [["claude", "stop", ID]])
        (provisional,) = self.provisionales()
        self.assertEqual(self.maquina.ordenes[-1]["orden"], self.quitar(provisional))

    def test_tampoco_sigue_si_systemd_falta_o_no_contesta(self):
        for respuesta in (FileNotFoundError(2, "No existe"), servicios.Resultado(None, "", "")):
            with self.subTest(respuesta):
                self.maquina.ordenes.clear()
                self.maquina.responder(PONER_SU_TOPE, respuesta)
                with self.assertRaisesRegex(agentes.Fallo, "así que el agente se ha parado"):
                    self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea)
                self.assertEqual(len(self.maquina.lanzadas(["claude", "stop", ID])), 1)

    def test_si_tampoco_se_deja_parar_se_insiste_y_se_dice_que_sigue(self):
        self.maquina.responder(PONER_SU_TOPE, servicios.Resultado(1, "", "no\n"))
        self.maquina.responder(["claude", "stop"], [servicios.Resultado(1, "", "ocupado\n"), servicios.Resultado(0, "", "")])
        with self.assertRaisesRegex(agentes.Fallo, "así que el agente se ha parado"):
            self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea)
        self.maquina.responder(["claude", "stop"], servicios.Resultado(1, "", "ocupado\n"))
        with self.assertRaisesRegex(agentes.Fallo, f"SIGUE TRABAJANDO sin tope.*claude stop {ID}"):
            self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea)
        self.assertNotIn(self.quitar(self.provisionales()[-1]), [paso["orden"] for paso in self.maquina.ordenes])  # le queda ese

    def test_si_la_orden_de_pararlo_se_corta_manda_como_esta_el_agente(self):
        """Que `claude stop` no conteste a tiempo no dice que siga: decirlo mandaba a parar a uno ya parado."""
        self.maquina.responder(PONER_SU_TOPE, servicios.Resultado(1, "", "no\n"))
        self.maquina.responder(["claude", "stop"], servicios.Resultado(None, "", ""))
        carpeta = str(self.repo / ".claude" / "worktrees" / "auto-x")
        for como_esta, dice in (
            ([sesion(cwd=carpeta, state="stopped", pid=None, status=None)], "así que el agente se ha parado"),
            ([sesion(cwd=carpeta)], "SIGUE TRABAJANDO"),
            ([sesion(cwd=carpeta, state="blocked", pid=None, status=None)], "SIGUE TRABAJANDO"),
            ([], "SIGUE TRABAJANDO"),  # no sale: no se sabe
        ):
            with self.subTest(como_esta):
                self.maquina.responder(["claude", "agents"], servicios.Resultado(0, json.dumps(como_esta), ""))
                with self.assertRaisesRegex(agentes.Fallo, dice):
                    self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea)

    def test_nadie_le_apaga_los_controles_desde_los_ajustes_del_proyecto(self):
        self.assertNotIn("disableAllHooks", json.loads(self.ajustes().read_text(encoding="utf-8")))
        with mock.patch.object(agentes.reglas, "ganchos_del_agente", return_value=reglas.ganchos(self.configuracion, "agente")):
            self.assertIs(json.loads(self.ajustes().read_text(encoding="utf-8"))["disableAllHooks"], False)

    def test_si_claude_no_dice_que_sesion_abrio_es_un_fallo(self):
        self.maquina.responder(["claude", "--bg"], servicios.Resultado(0, "algo inesperado\n", ""))
        with self.assertRaises(agentes.Fallo):
            self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea)
        self.assertEqual(self.maquina.lanzadas(PONER_SU_TOPE), [])


class Parar(Base):
    def test_para_la_sesion_y_cancela_su_tope(self):
        self.agentes.parar(self.proyecto, ID)
        self.assertEqual(
            [paso["orden"] for paso in self.maquina.ordenes],
            [["claude", "stop", ID], ["systemctl", "--user", "stop", f"managents-tope-{ID}*.timer"]],
        )

    def test_que_el_tope_ya_no_exista_no_es_un_error(self):
        self.maquina.responder(["systemctl"], servicios.Resultado(5, "", "Unit not loaded.\n"))
        self.agentes.parar(self.proyecto, ID)

    def test_si_claude_no_la_conoce_se_cuenta(self):
        self.maquina.responder(["claude", "stop"], servicios.Resultado(1, "", "No job matching 'cb35fa6e'.\n"))
        with self.assertRaises(agentes.Fallo) as error:
            self.agentes.parar(self.proyecto, ID)
        self.assertIn("No job matching", str(error.exception))

    def test_un_identificador_que_no_lo_parece_no_llega_a_la_orden(self):
        for malo in ("--all", "cb35fa6e; rm -rf /", "CB35FA6E", ""):
            with self.subTest(malo):
                with self.assertRaises(agentes.Fallo):
                    self.agentes.parar(self.proyecto, malo)
        self.assertEqual(self.maquina.ordenes, [])


class Adjuntar(unittest.TestCase):
    def test_la_orden_abre_la_sesion_por_su_identificador(self):
        self.assertEqual(agentes.orden_de_adjuntar(ID, claude="/opt/claude"), ["/opt/claude", "attach", ID])

    def test_no_se_adjunta_algo_que_no_sea_un_identificador(self):
        with self.assertRaises(agentes.Fallo):
            agentes.orden_de_adjuntar("--help")


class Registro(Base):
    def transcripcion(self, *entradas):
        carpeta = self.configuracion.sesiones / "-repo--claude-worktrees-auto-x"
        carpeta.mkdir(parents=True, exist_ok=True)
        ruta = carpeta / f"{SESION}.jsonl"
        ruta.write_text("".join(json.dumps(entrada) + "\n" for entrada in entradas), encoding="utf-8")
        return ruta

    def del_agente(self, *bloques):
        return {"type": "assistant", "timestamp": "2026-11-12T21:59:06.931Z", "message": {"content": list(bloques)}}

    def test_cuenta_el_encargo_lo_que_dijo_y_lo_que_hizo(self):
        self.transcripcion(
            {"type": "user", "timestamp": "2026-11-12T21:58:57.512Z", "message": {"content": "Tarea: crea hola.txt"}},
            self.del_agente({"type": "thinking", "thinking": "pienso en secreto"}),
            self.del_agente({"type": "tool_use", "name": "Write", "input": {"file_path": "/w/hola.txt", "content": "hola"}}),
            self.del_agente({"type": "tool_use", "name": "Bash", "input": {"command": "git add hola.txt && git commit"}}),
            {"type": "user", "message": {"content": [{"type": "tool_result", "content": "75e3543 Añade hola.txt"}]}},
            self.del_agente({"type": "text", "text": "Hecho: hola.txt creado y confirmado."}),
        )
        lineas = self.agentes.registro(self.configuracion, SESION).splitlines()
        self.assertEqual(len(lineas), 4)
        self.assertRegex(lineas[0], r"^\[\d\d:\d\d:\d\d\] Encargo: Tarea: crea hola\.txt$")
        self.assertTrue(lineas[1].endswith("▸ Write: /w/hola.txt"))
        self.assertTrue(lineas[2].endswith("▸ Bash: git add hola.txt && git commit"))
        self.assertTrue(lineas[3].endswith("Hecho: hola.txt creado y confirmado."))

    def test_un_error_de_una_herramienta_tambien_se_ve(self):
        self.transcripcion(
            {
                "type": "user",
                "timestamp": "2026-11-12T21:59:08.459Z",
                "message": {"content": [{"type": "tool_result", "is_error": True, "content": "Permission denied"}]},
            }
        )
        self.assertIn("✗ Permission denied", self.agentes.registro(self.configuracion, SESION))

    def test_lo_de_los_subagentes_no_cuenta(self):
        entrada = self.del_agente({"type": "text", "text": "soy un subagente"})
        entrada["isSidechain"] = True
        self.transcripcion(entrada)
        self.assertEqual(self.agentes.registro(self.configuracion, SESION), "")

    def test_sin_transcripcion_no_hay_registro(self):
        self.assertEqual(self.agentes.registro(self.configuracion, SESION), "")

    def test_de_un_registro_largo_se_queda_el_final(self):
        self.transcripcion(*[self.del_agente({"type": "text", "text": f"paso {numero} " + "x" * 400}) for numero in range(400)])
        texto = self.agentes.registro(self.configuracion, SESION)
        self.assertLessEqual(len(texto), servicios.TOPE_DE_REGISTRO)
        self.assertIn("paso 399 ", texto)
        self.assertNotIn("paso 0 ", texto)

    def test_no_se_lee_nada_que_no_sea_una_sesion(self):
        with self.assertRaises(agentes.Fallo):
            self.agentes.registro(self.configuracion, "../../etc/passwd")


if __name__ == "__main__":
    unittest.main()
