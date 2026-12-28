"""Poner y quitar los controles de un proyecto, con git de verdad y un `claude` que solo dice su versión."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from managents import agentes, boveda, config, guardian, reglas

REGLA = {
    "id": "vetado", "tipo": "contenido", "patron": "PROHIBIDO", "ficheros": ["*.txt"], "motivo": "No.",
    "salta": ["PROHIBIDO"], "no_salta": ["permitido"],
}


class Base(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.raiz = Path(temporal.name).resolve()
        limpio = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        entorno = mock.patch.dict(os.environ, {**limpio, "HOME": str(self.raiz), "GIT_CONFIG_NOSYSTEM": "1"}, clear=True)
        entorno.start()
        self.addCleanup(entorno.stop)
        self.repo = self.raiz / "Projects" / "Demo"
        self.repo.mkdir(parents=True)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "p")
        self.git("config", "user.email", "p@example.invalid")
        self.conf = config.Configuracion(
            boveda=self.raiz / "Boveda", proyectos=self.raiz / "Projects", datos=self.raiz / "datos con espacio", cache=self.raiz / "cache"
        )
        self.skill = reglas.skills(self.conf) / "una"
        self.skill.mkdir(parents=True)
        self.reglas(REGLA)
        self.proyecto = config.Proyecto("Demo", self.repo, self.raiz / "notas", {}, True)
        self.claude = self.raiz / "claude"
        self.version("2.1.357")
        self.controles = reglas.Controles(self.proyecto, self.conf, claude=str(self.claude))
        self.local = self.repo / ".claude" / "settings.local.json"

    def reglas(self, *lista):
        (self.skill / "reglas.json").write_text(json.dumps({"lectura": ["*.sql"], "reglas": list(lista)}))

    def version(self, cual):
        self.claude.write_text(f"#!/bin/sh\necho '{cual} (Claude Code)'\n")
        self.claude.chmod(0o755)

    def git(self, *orden, bien=True):
        hecho = subprocess.run(["git", *orden], cwd=self.repo, capture_output=True, text=True)
        self.assertEqual(hecho.returncode == 0, bien, f"{orden}: {hecho.stderr}")
        return hecho.stdout

    def activar(self):
        self.controles.activar()
        if not self.controles.en_git():
            self.skipTest("este git no admite ganchos en la configuración")

    def confirmar(self, texto, bien=True):
        (self.repo / "a.txt").write_text(texto)
        self.git("add", "a.txt")
        self.git("commit", "-qm", "x", bien=bien)


class Activar(Base):
    def setUp(self):
        super().setUp()
        with contextlib.suppress(reglas.NoSePuede):
            reglas.Controles(self.proyecto, self.conf, claude=str(self.claude)).activar()
        if not self.controles.en_git():
            self.skipTest("este git no admite ganchos en la configuración")
        self.controles.desactivar()

    def test_pone_los_dos_controles_y_git_rechaza_de_verdad(self):
        self.assertEqual((self.controles.en_claude(), self.controles.en_git()), (False, False))
        self.activar()
        self.assertEqual(self.controles.estado(), {"guardian": True, "claude": True, "git": True})
        self.confirmar("PROHIBIDO", bien=False)
        self.confirmar("bien")

    def test_la_orden_del_gancho_de_claude_funciona_tal_como_queda_escrita(self):
        self.activar()
        grupo = json.loads(self.local.read_text())["hooks"]["PreToolUse"][-1]
        self.assertNotIn("matcher", grupo)
        self.assertEqual(grupo["hooks"][0]["onFailure"], "block")
        aviso = {"hook_event_name": "PreToolUse", "session_id": "s", "cwd": str(self.repo), "tool_name": "Write", "tool_input": {"file_path": "a.sql", "content": ""}}
        hecho = subprocess.run(grupo["hooks"][0]["command"], shell=True, input=json.dumps(aviso), capture_output=True, text=True)
        self.assertEqual(json.loads(hecho.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_el_de_los_ajustes_queda_puesto_y_no_deja_aplicar_que_los_quiten(self):
        self.activar()
        bien = self.local.read_text()
        (grupo,) = json.loads(bien)["hooks"]["ConfigChange"]
        self.assertEqual(grupo["hooks"][0]["onFailure"], "block")
        for origen in ("user_settings", "project_settings", "local_settings"):
            self.assertIn(origen, grupo["matcher"].split("|"))
        self.local.write_text("{}")
        aviso = {"hook_event_name": "ConfigChange", "session_id": "s", "cwd": str(self.repo), "source": "local_settings"}
        hecho = subprocess.run(grupo["hooks"][0]["command"], shell=True, cwd=self.repo, input=json.dumps(aviso), capture_output=True, text=True)
        self.assertEqual(json.loads(hecho.stdout)["decision"], "block")
        self.assertEqual(json.loads(self.local.read_text()), json.loads(bien))

    def test_no_se_ve_en_git_y_al_quitarlo_no_queda_nada(self):
        antes = (self.repo / ".git" / "config").read_text(), boveda.leer(self.repo / ".git" / "info" / "exclude")
        self.activar()
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.controles.desactivar()
        self.assertFalse(self.local.exists())
        self.assertEqual(((self.repo / ".git" / "config").read_text(), boveda.leer(self.repo / ".git" / "info" / "exclude")), antes)
        self.confirmar("PROHIBIDO")

    def test_un_nombre_ignorado_que_no_es_utf_8_se_queda_byte_a_byte(self):
        exclude = self.repo / ".git" / "info" / "exclude"
        exclude.parent.mkdir(exist_ok=True)
        antes = b"/a\xf1o.txt\n"
        exclude.write_bytes(antes)
        self.activar()
        self.assertTrue(exclude.read_bytes().startswith(antes))
        self.assertGreater(len(exclude.read_bytes()), len(antes))
        self.controles.desactivar()
        self.assertEqual(exclude.read_bytes(), antes)

    def test_conserva_los_ajustes_y_los_ganchos_que_hubiera(self):
        suyo = {"permissions": {"allow": ["Bash(ls)"]}, "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "mio"}]}]}}
        self.local.parent.mkdir(exist_ok=True)
        self.local.write_text(json.dumps(suyo))
        (self.repo / ".githooks").mkdir()
        self.git("config", "core.hooksPath", ".githooks")
        self.activar()
        self.controles.activar()  # dos veces no lo duplica
        ahora = json.loads(self.local.read_text())
        self.assertEqual(ahora["permissions"], suyo["permissions"])
        self.assertEqual(ahora["hooks"]["PreToolUse"][0], suyo["hooks"]["PreToolUse"][0])
        self.assertEqual(len(ahora["hooks"]["PreToolUse"]), 2)
        self.assertEqual(self.git("config", "core.hooksPath").strip(), ".githooks")
        self.controles.desactivar()
        self.assertEqual(json.loads(self.local.read_text()), suyo)

    def test_reponer_devuelve_lo_que_falte_y_solo_si_estan_activados(self):
        reglas.reponer(self.proyecto, self.conf)
        self.assertFalse(self.local.exists())
        self.activar()
        bien = self.local.read_text()
        for datos in (None, "{}", bien.replace("PreToolUse", "PostToolUse")):
            self.local.unlink() if datos is None else self.local.write_text(datos)
            self.assertFalse(self.controles.en_claude())
            reglas.reponer(self.proyecto, self.conf)
            self.assertTrue(self.controles.en_claude())
        for datos in ('{"disableAllHooks": true}', "{"):  # lo que activar no toca, tampoco
            self.local.write_text(datos)
            reglas.reponer(self.proyecto, self.conf)
            self.assertEqual(self.local.read_text(), datos)

    def test_al_desactivar_el_aviso_de_claude_ya_ve_que_los_quita_la_persona(self):
        self.activar()
        visto = []
        de_verdad = boveda._escribir
        self.local.write_text(json.dumps({**json.loads(self.local.read_text()), "model": "x"}))
        with mock.patch.object(boveda, "_escribir", side_effect=lambda ruta, texto, **mas: (visto.append(self.controles.en_git()), de_verdad(ruta, texto))):
            self.controles.desactivar()
        self.assertEqual(visto[0], False)

    def test_el_estado_ve_que_alguien_los_ha_apagado(self):
        self.activar()
        self.git("config", "hook.managents.enabled", "false")
        self.assertFalse(self.controles.en_git())
        ajustes = json.loads(self.local.read_text())
        self.local.write_text(json.dumps({**ajustes, "disableAllHooks": True}))
        self.assertFalse(self.controles.en_claude())
        del ajustes["hooks"]["PreToolUse"]
        self.local.write_text(json.dumps(ajustes))
        self.assertFalse(self.controles.en_claude())
        (reglas.carpeta(self.conf) / "guardian.py").write_text("")
        self.assertFalse(self.controles.estado()["guardian"])
        reglas.refrescar(self.conf)
        self.assertTrue(self.controles.estado()["guardian"])


class NoActiva(Base):
    def no_puede(self, trozo):
        with self.assertRaisesRegex(reglas.NoSePuede, trozo):
            self.controles.activar()
        self.assertFalse(self.controles.en_git())
        self.assertFalse(self.controles.en_claude())

    def test_con_una_regla_rota(self):
        self.reglas({**REGLA, "salta": ["nada"]})
        self.no_puede("vetado")

    def test_con_un_claude_que_dejaria_pasar_un_fallo(self):
        self.version("2.1.294")
        self.no_puede("2.1.295")

    def test_con_unos_ajustes_que_no_se_entienden_y_no_los_toca(self):
        self.local.parent.mkdir()
        self.local.write_text("{")
        with self.assertRaisesRegex(reglas.NoSePuede, "JSON"):
            self.controles.activar()
        self.assertEqual(self.local.read_text(), "{")

    def test_con_los_ganchos_apagados(self):
        self.local.parent.mkdir()
        self.local.write_text('{"disableAllHooks": true}')
        self.no_puede("disableAllHooks")

    def test_con_los_ajustes_locales_en_el_repo(self):
        self.local.parent.mkdir()
        self.local.write_text("{}")
        self.git("add", ".")
        self.no_puede("está en el repo")

    def test_con_un_git_que_no_los_admite_lo_deshace(self):
        de_verdad = self.controles.ejecutar

        def antiguo(orden, **mas):
            resultado = de_verdad(orden, **mas)
            return type(resultado)(1, "", "") if orden[:3] == ["git", "hook", "list"] else resultado

        self.controles.ejecutar = antiguo
        self.no_puede("git")
        self.assertFalse(self.local.exists())
        self.assertNotIn("managents", self.git("config", "--local", "--list"))


class ElAgente(Base):
    def test_solo_lleva_los_controles_si_el_proyecto_los_tiene(self):
        self.assertIsNone(reglas.ganchos_del_agente(self.proyecto, self.conf))
        reglas.instalar(self.conf)
        self.controles._enganchar_claude({})
        orden = reglas.ganchos_del_agente(self.proyecto, self.conf)["PreToolUse"][0]["hooks"][0]
        self.assertTrue(orden["command"].endswith("guardian.py' agente"), orden["command"])
        self.assertEqual(orden["onFailure"], "block")

    def test_los_lleva_aunque_alguien_los_haya_quitado_del_proyecto(self):
        self.activar()
        self.local.unlink()
        self.assertIn("PreToolUse", reglas.ganchos_del_agente(self.proyecto, self.conf))
        self.controles.desactivar()
        self.assertIsNone(reglas.ganchos_del_agente(self.proyecto, self.conf))

    def test_la_orden_de_lanzamiento_los_pasa(self):
        tarea = boveda.leer_tareas("- [ ] Algo #auto\n")[0]
        orden = agentes.orden_de_lanzamiento(self.proyecto, self.conf, tarea, Path("/r.md"), ajustes=Path("/a.json"))
        self.assertEqual(orden[orden.index("--settings") + 1], "/a.json")
        self.assertIn("Algo", orden[-1])


class ALaVez(Base):
    """El panel y la terminal cambian lo mismo a la vez: se quedan los dos cambios."""

    def setUp(self):
        super().setUp()
        self.carpeta = reglas.carpeta(self.conf)

    def a_la_vez(self, clase, leer, *acciones):
        """En hilos. Tras leer, cada una espera un poco a que lea la otra: sin turno, parten de lo mismo."""
        de_verdad, juntas, errores = getattr(clase, leer), threading.Barrier(len(acciones)), []

        def leer_y_esperar(suyo):
            leido = de_verdad(suyo)
            try:
                juntas.wait(0.3)
            except threading.BrokenBarrierError:
                pass  # la otra espera su turno
            return leido

        def lanzar(accion):
            try:
                accion()
            except Exception as error:  # noqa: BLE001
                errores.append(error)

        with mock.patch.object(clase, leer, leer_y_esperar):
            hilos = [threading.Thread(target=lanzar, args=(accion,), daemon=True) for accion in acciones]
            for hilo in hilos:
                hilo.start()
            for hilo in hilos:
                hilo.join(5)
        self.assertEqual(errores, [])
        self.assertFalse(any(hilo.is_alive() for hilo in hilos), "alguna sigue esperando su turno")

    def test_dos_reglas_apagadas_se_quedan_las_dos(self):
        self.a_la_vez(
            guardian.Apagadas, "leer",
            lambda: self.controles.poner_regla("vetado", False), lambda: self.controles.poner_regla("lectura:una", False),
        )
        self.assertEqual(self.controles.reglas()[1], {"vetado", "lectura:una"})

    def test_encender_una_no_se_pierde_al_apagar_otra(self):
        self.controles.poner_regla("vetado", False)
        self.a_la_vez(
            guardian.Apagadas, "leer",
            lambda: self.controles.poner_regla("vetado", True), lambda: self.controles.poner_regla("lectura:una", False),
        )
        self.assertEqual(self.controles.reglas()[1], {"lectura:una"})

    def test_la_puerta_guarda_lo_suyo_sobre_lo_que_haya_escrito_otro(self):
        self.controles.puerta("yo/demo").guardar(activa=True, principal="main", ci=["CI"], ordenes=[])
        una, otra = self.controles.puerta("yo/demo"), self.controles.puerta("yo/demo")  # las dos, leídas antes
        una.guardar(ci=[], ordenes=["make prueba"])
        otra.guardar(activa=False)
        self.assertEqual(
            self.controles.puerta("yo/demo").datos,
            {"repo": "yo/demo", "activa": False, "principal": "main", "ci": [], "ordenes": ["make prueba"]},
        )
        self.assertEqual(otra.ordenes, ["make prueba"])

    def test_dos_cambios_de_la_puerta_se_quedan_los_dos(self):
        self.controles.puerta("yo/demo").guardar(activa=True, principal="main", ci=["CI"], ordenes=[])
        una, otra = self.controles.puerta("yo/demo"), self.controles.puerta("yo/demo")
        self.a_la_vez(guardian.Puerta, "_leer", lambda: una.guardar(ordenes=["make prueba"]), lambda: otra.guardar(activa=False))
        ahora = self.controles.puerta("yo/demo")
        self.assertEqual((ahora.activa, ahora.ordenes, ahora.ci), (False, ["make prueba"], ["CI"]))

    def test_dos_escrituras_no_comparten_el_temporal(self):
        ruta, replace, veces = self.raiz / "x.json", guardian.os.replace, []

        def otra_en_medio(origen, destino):
            veces.append(origen)
            if len(veces) == 1:
                guardian._escribir(ruta, "la otra")
            replace(origen, destino)

        with mock.patch.object(guardian.os, "replace", otra_en_medio):
            guardian._escribir(ruta, "esta")
        self.assertEqual(ruta.read_text(encoding="utf-8"), "esta")
        self.assertEqual(list(self.raiz.glob(".x.json*")), [])

    def test_si_falla_ni_deja_el_temporal_ni_el_turno_cogido(self):
        self.controles.poner_regla("vetado", False)
        with mock.patch.object(guardian.os, "replace", side_effect=PermissionError("x")), self.assertRaises(PermissionError):
            guardian.Apagadas(self.carpeta, self.repo).poner("vetado", True, {"vetado"})
        self.assertEqual(len(list((self.carpeta / "apagadas").iterdir())), 1)
        hilo = threading.Thread(target=self.controles.poner_regla, args=("lectura:una", False), daemon=True)
        hilo.start()
        hilo.join(5)
        self.assertFalse(hilo.is_alive())
        self.assertEqual(self.controles.reglas()[1], {"vetado", "lectura:una"})


class LaOrden(Base):
    def correr(self, *argumentos):
        with contextlib.redirect_stdout(io.StringIO()) as salida, contextlib.redirect_stderr(io.StringIO()) as error:
            codigo = reglas.main(list(argumentos), self.conf, claude=str(self.claude))
        return codigo, salida.getvalue() + error.getvalue()

    def test_con_la_ficha_ilegible_dice_por_que_y_no_toca_la_carpeta(self):
        ficha = self.conf.boveda / "Proyectos" / "Demo" / "Ficha.md"
        ficha.mkdir(parents=True)
        codigo, dicho = self.correr("activar", "Demo")
        self.assertNotEqual(codigo, 0)
        self.assertIn(str(ficha), dicho)
        self.assertFalse(self.local.exists())

    def test_estado_falla_si_falta_algo(self):
        codigo, dicho = self.correr("estado", "Demo")
        self.assertEqual(codigo, 1)
        self.assertIn("✗ Claude Code", dicho)

    def test_un_proyecto_o_una_regla_que_no_existen(self):
        self.assertIn("«Nada»", self.correr("activar", "Nada")[1])
        codigo, dicho = self.correr("permitir", "otra")
        self.assertEqual(codigo, 1)
        self.assertIn("vetado", dicho)

    def test_apagar_y_encender_una_en_un_proyecto(self):
        codigo, dicho = self.correr("apagar", "vetado", "Demo")
        self.assertEqual((codigo, dicho), (0, "Reglas puestas en Demo: 1 de 2. Apagadas: vetado\n"))
        self.assertIn("1 de 2. Apagadas: vetado", self.correr("estado", "Demo")[1])
        self.assertEqual(self.correr("apagar", "lectura:una", "Demo")[1], "Reglas puestas en Demo: 0 de 2. Apagadas: lectura:una, vetado\n")
        self.correr("encender", "vetado", "Demo")
        self.assertEqual(self.correr("encender", "lectura:una", "Demo")[1], "Reglas puestas en Demo: 2 de 2.\n")

    def test_no_apaga_una_que_no_existe_ni_fuera_de_un_repo(self):
        codigo, dicho = self.correr("apagar", "otra", "Demo")
        self.assertEqual(codigo, 1)
        self.assertIn("lectura:una, vetado", dicho)
        shutil.rmtree(self.repo / ".git")
        self.assertIn("no es un repo de git", self.correr("apagar", "vetado", "Demo")[1])
        self.assertFalse((reglas.carpeta(self.conf) / "apagadas").exists())

    def test_apagar_pone_al_dia_un_guardian_que_no_sabria_mirarlo(self):
        reglas.instalar(self.conf)
        guion = reglas.carpeta(self.conf) / "guardian.py"
        guion.write_text("viejo")
        self.correr("apagar", "vetado", "Demo")
        self.assertEqual(guion.read_text(), reglas.GUION.read_text())

    def test_con_una_regla_rota_el_estado_lo_dice(self):
        self.reglas({**REGLA, "salta": ["nada"]})
        codigo, dicho = self.correr("estado", "Demo")
        self.assertEqual(codigo, 1)
        self.assertIn("✗ Claude Code", dicho)
        self.assertIn("tendría que saltar", dicho)

    def test_cada_comprobacion_tiene_su_explicacion(self):
        self.assertEqual(set(reglas._COMPROBACIONES), set(guardian.COMPROBACIONES))

    def test_permitir_deja_una_excepcion(self):
        self.assertEqual(self.correr("permitir", "vetado")[0], 0)
        self.assertTrue((reglas.carpeta(self.conf) / "permisos" / "vetado.git").exists())


if __name__ == "__main__":
    unittest.main()
