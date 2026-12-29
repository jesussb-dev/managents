import contextlib
import dataclasses
import errno
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from managents import boveda, informe, servicios
from tests.a_la_vez import a_la_vez

HORA = "2026-12-20T10:00:00.000Z"


def llamada(identificador, nombre, entrada, hora=HORA, lateral=False):
    return {
        "type": "assistant",
        "timestamp": hora,
        "isSidechain": lateral,
        "message": {"content": [{"type": "tool_use", "id": identificador, "name": nombre, "input": entrada}]},
    }


def respuesta(identificador, contenido, crudo=None, error=False, hora=HORA, lateral=False):
    entrada = {
        "type": "user",
        "timestamp": hora,
        "isSidechain": lateral,
        "message": {"content": [{"type": "tool_result", "tool_use_id": identificador, "content": contenido, "is_error": error}]},
    }
    if crudo is not None:
        entrada["toolUseResult"] = crudo
    return entrada


def orden(identificador, texto, salida="", error=False, crudo=None, hora=HORA, **mas):
    if crudo is None and not error:
        crudo = {"stdout": salida, "stderr": "", "interrupted": False}
    return [llamada(identificador, "Bash", {"command": texto, **mas}, hora), respuesta(identificador, salida, crudo, error, hora)]


FIN_DE_TURNO = {"type": "system", "subtype": "turn_duration", "timestamp": "2026-12-20T10:12:00.000Z", "durationMs": 720000}


class LaTranscripcion(unittest.TestCase):
    def test_cada_orden_con_su_resultado_y_el_final_de_su_salida(self):
        t = informe.de_claude_code(
            [
                *orden("a", "python3 -m unittest", salida="Ran 3 tests\n\nOK\n"),
                *orden("b", "npm test", salida="Exit code 1\nFAIL tests/x.test.js", error=True),
                *orden("c", "rm -rf /", salida="The user doesn't want to proceed with this tool use.", error=True),
            ]
        )
        self.assertEqual(
            [(e.orden, e.resultado, e.codigo, e.salida) for e in t.ordenes],
            [
                ("python3 -m unittest", informe.BIEN, 0, "Ran 3 tests\n\nOK"),
                ("npm test", informe.FALLO, 1, "FAIL tests/x.test.js"),
                ("rm -rf /", informe.ERROR, None, "The user doesn't want to proceed with this tool use."),
            ],
        )

    def test_una_orden_cortada_o_lanzada_en_segundo_plano_no_sale_bien(self):
        t = informe.de_claude_code(
            [
                *orden("a", "sleep 999", crudo={"stdout": "", "stderr": "", "interrupted": True}),
                *orden("b", "npm run dev", salida="Command running in background with ID: x", run_in_background=True),
            ]
        )
        self.assertEqual([e.resultado for e in t.ordenes], [informe.ERROR, informe.FONDO])

    def test_un_codigo_1_que_claude_code_no_da_por_error_no_sale_como_0(self):
        # Lo que apunta la 2.1.357 de verdad: sin `is_error`, y el motivo aparte.
        casos = {
            "git grep nada": ("No matches found", ""),
            "diff a b": ("Files differ", "1c1\n< a\n---\n> b"),
            "test 1 = 2": ("Condition is false", ""),
            "find /root": ("Some directories were inaccessible", "/root"),
        }
        entradas = []
        for texto, (motivo, salida) in casos.items():
            crudo = {"stdout": salida, "stderr": "", "interrupted": False, "returnCodeInterpretation": motivo}
            entradas += orden(texto, texto, salida=salida or "(Bash completed with no output)", crudo=crudo)
        t = informe.de_claude_code(entradas)
        self.assertEqual(
            [(e.orden, e.resultado, e.codigo, e.motivo, e.salida) for e in t.ordenes],
            [(texto, informe.FALLO, 1, motivo, salida) for texto, (motivo, salida) in casos.items()],
        )

    def test_sin_motivo_escrito_el_codigo_es_0(self):
        crudo = {"stdout": "x", "stderr": "", "interrupted": False}
        for motivo in ("", None):
            t = informe.de_claude_code(orden("a", "grep x f", crudo={**crudo, "returnCodeInterpretation": motivo}))
            self.assertEqual([(e.resultado, e.codigo) for e in t.ordenes], [(informe.BIEN, 0)])

    def test_una_orden_pedida_y_sin_resultado_sigue_en_curso(self):
        # Lo que deja una sesión parada mientras ejecutaba una orden.
        t = informe.de_claude_code([*orden("a", "cat lento.py"), llamada("b", "Bash", {"command": "python3 lento.py"})])
        self.assertEqual([(e.orden, e.resultado) for e in t.ordenes], [("cat lento.py", informe.BIEN), ("python3 lento.py", informe.EN_CURSO)])
        cotejo = informe.cotejar(informe.Afirmacion("Lo ejecuté", orden="python3 lento.py"), t, informe.Rama(None))
        self.assertEqual(
            (cotejo.marca, cotejo.detalle),
            (informe.SIN_PRUEBA, "La orden no tiene resultado: seguía ejecutándose cuando acabó la transcripción."),
        )

    def test_de_una_salida_larga_se_queda_el_final(self):
        larga = "\n".join(f"línea {n}" for n in range(100))
        (ejecucion,) = informe.de_claude_code(orden("a", "seq 100", salida=larga)).ordenes
        self.assertTrue(ejecucion.salida.startswith("…\n"))
        self.assertTrue(ejecucion.salida.endswith("línea 99"))
        self.assertEqual(len(ejecucion.salida.splitlines()), informe.LINEAS_DE_SALIDA + 1)

    def test_los_ficheros_escritos_sin_repetir_y_sin_los_que_fallaron(self):
        t = informe.de_claude_code(
            [
                llamada("a", "Edit", {"file_path": "/repo/x.py"}),
                respuesta("a", "ok"),
                llamada("b", "Write", {"file_path": "/repo/y.py"}),
                respuesta("b", "File has not been read yet", error=True),
                llamada("c", "Write", {"file_path": "/repo/./x.py"}),
                respuesta("c", "ok"),
                *orden("d", "sed -i s/a/b/ z.py", crudo={"stdout": "", "bashEditDiff": {"files": [{"filePath": "/repo/z.py"}]}}),
            ]
        )
        self.assertEqual(t.escritos, ["/repo/x.py", "/repo/z.py"])

    def test_las_skills_que_cargo(self):
        t = informe.de_claude_code(
            [llamada("a", "Skill", {"skill": "escribir-y-verificar-codigo"}), respuesta("a", "Launching skill")]
        )
        self.assertEqual(t.skills, ["escribir-y-verificar-codigo"])

    def test_lo_de_los_subagentes_no_cuenta(self):
        t = informe.de_claude_code(
            [llamada("a", "Bash", {"command": "make"}, lateral=True), respuesta("a", "ok", {"stdout": "ok"}, lateral=True)]
        )
        self.assertEqual(t.ordenes, [])

    def test_de_donde_salio_su_worktree_cuanto_duro_y_cuanto_costo(self):
        estado = {
            "originalHeadCommit": "44d3187e93e673e2817f93b8e1de8b522d391d31",
            "worktreeBranch": "worktree-auto-x",
            "worktreePath": "/repo/.claude/worktrees/auto-x",
            "originalBranch": "main",
        }
        t = informe.de_claude_code(
            [
                {"type": "worktree-state", "worktreeSession": estado},
                {"type": "cost-state", "totalCostUSD": 2.06, "totalDuration": 1800886},
            ]
        )
        self.assertEqual(
            (t.base, t.rama, t.worktree, t.rama_original, t.coste, t.duracion),
            ("44d3187e93e673e2817f93b8e1de8b522d391d31", "worktree-auto-x", "/repo/.claude/worktrees/auto-x", "main", 2.06, 1800.886),
        )

    def test_sabe_si_lo_ultimo_que_hizo_fue_acabar_su_turno(self):
        acabado = informe.de_claude_code([*orden("a", "ls"), FIN_DE_TURNO])
        self.assertTrue(acabado.turno_acabado)
        self.assertEqual(acabado.fin_de_turno, FIN_DE_TURNO["timestamp"])
        cortado = informe.de_claude_code([*orden("a", "ls"), FIN_DE_TURNO, *orden("b", "pytest")])
        self.assertFalse(cortado.turno_acabado)


# Las partes de la base de OpenCode (tabla `part`), con la forma que dejó la 1.19.6 de verdad:
# (creada, actualizada, data) con las horas en milisegundos.
MS = 1797870600000  # 2026-12-21T16:30:00.000Z


def parte(datos, creada=0, actualizada=None):
    return (MS + creada, MS + (creada if actualizada is None else actualizada), datos)


def herramienta(nombre, entrada, estado="completed", creada=0, actualizada=None, **mas):
    return parte({"type": "tool", "tool": nombre, "callID": f"c{creada}", "state": {"status": estado, "input": entrada, **mas}}, creada, actualizada)


def bash(texto, salida="", codigo=0, creada=0, actualizada=None):
    metadatos = {"output": salida, "exit": codigo, "truncated": False}
    return herramienta("bash", {"command": texto}, metadata=metadatos, creada=creada, actualizada=actualizada)


def paso(razon, coste=0, creada=0):
    return parte({"type": "step-finish", "reason": razon, "cost": coste, "tokens": {"total": 7000}}, creada)


NEGADA = "The user has specified a rule which prevents you from using this specific tool call."


class LaTranscripcionDeOpenCode(unittest.TestCase):
    def test_cada_orden_con_su_resultado_y_el_final_de_su_salida(self):
        t = informe.de_opencode(
            [
                bash("python3 -m unittest", "Ran 3 tests\n\nOK\n", 0, 1000, 2000),
                bash("ls /noexiste", "ls: no se puede acceder a '/noexiste'\n", 2, 3000),
                herramienta("bash", {"command": "git push origin HEAD"}, "error", 4000, error=NEGADA),
            ]
        )
        self.assertEqual(
            [(e.orden, e.resultado, e.codigo, e.salida, e.hora) for e in t.ordenes],
            [
                ("python3 -m unittest", informe.BIEN, 0, "Ran 3 tests\n\nOK", "2026-12-21T16:30:02.000Z"),
                ("ls /noexiste", informe.FALLO, 2, "ls: no se puede acceder a '/noexiste'", "2026-12-21T16:30:03.000Z"),
                ("git push origin HEAD", informe.ERROR, None, NEGADA, "2026-12-21T16:30:04.000Z"),
            ],
        )

    def test_una_orden_acabada_sin_codigo_no_sale_bien(self):
        (ejecucion,) = informe.de_opencode([herramienta("bash", {"command": "make"}, metadata={"output": "…"})]).ordenes
        self.assertEqual((ejecucion.resultado, ejecucion.codigo), (informe.ERROR, None))

    def test_la_orden_que_corto_el_tope_sigue_en_curso(self):
        t = informe.de_opencode([bash("cat lento.py", creada=1000), herramienta("bash", {"command": "sleep 300"}, "running", 2000)])
        self.assertEqual([(e.orden, e.resultado) for e in t.ordenes], [("cat lento.py", informe.BIEN), ("sleep 300", informe.EN_CURSO)])

    def test_los_ficheros_escritos_sin_repetir_y_sin_los_que_fallaron(self):
        t = informe.de_opencode(
            [
                herramienta("write", {"filePath": "/repo/x.py", "content": "a"}),
                herramienta("write", {"filePath": "/fuera/y.py", "content": "b"}, "error", error=NEGADA),
                herramienta("edit", {"filePath": "/repo/./x.py", "oldString": "a", "newString": "b"}),
                herramienta("multiedit", {"filePath": "/repo/z.py", "edits": []}),
            ]
        )
        self.assertEqual(t.escritos, ["/repo/x.py", "/repo/z.py"])

    def test_las_skills_que_cargo(self):
        t = informe.de_opencode(
            [herramienta("skill", {"name": "escribir-y-verificar-codigo"}), herramienta("skill", {"name": "otra"}, "error", error="no")]
        )
        self.assertEqual(t.skills, ["escribir-y-verificar-codigo"])

    def test_cuando_empezo_y_acabo_y_cuanto_costo(self):
        t = informe.de_opencode(
            [
                parte({"type": "text", "text": "Encargo"}, 0),
                bash("ls", creada=1000, actualizada=9000),
                paso("tool-calls", 0.25, 5000),
                paso("stop", 0.5, 7000),
            ]
        )
        self.assertEqual((t.inicio, t.fin, t.coste), ("2026-12-21T16:30:00.000Z", "2026-12-21T16:30:09.000Z", 0.75))

    def test_sabe_si_lo_ultimo_que_hizo_fue_acabar_su_turno(self):
        acabado = informe.de_opencode([bash("ls", creada=1000), paso("tool-calls", creada=2000), paso("stop", creada=3000)])
        self.assertEqual(acabado.fin_de_turno, "2026-12-21T16:30:03.000Z")
        a_medias = informe.de_opencode([bash("ls", creada=1000), paso("tool-calls", creada=2000)])
        self.assertFalse(a_medias.turno_acabado)
        siguio = informe.de_opencode([paso("stop", creada=1000), parte({"type": "step-start"}, 2000), bash("pytest", creada=3000)])
        self.assertFalse(siguio.turno_acabado)

    def test_lo_que_no_se_entiende_no_la_tumba(self):
        t = informe.de_opencode([parte("no es un objeto"), parte({"type": "tool", "tool": "bash", "state": None}), (None, None, {})])
        self.assertEqual((t.ordenes, t.escritos, t.inicio), ([], [], "2026-12-21T16:30:00.000Z"))


class Cotejar(unittest.TestCase):
    def setUp(self):
        self.t = informe.de_claude_code(
            [
                *orden("a", "pytest -q", salida="Exit code 1\n1 failed", error=True),
                *orden("b", "pytest   -q", salida="3 passed"),
                *orden("c", "npm test", salida="Exit code 2\nboom", error=True),
                *orden("d", "npm run dev", salida="en segundo plano", run_in_background=True),
            ]
        )
        self.rama = informe.Rama("worktree-auto-x", existe=True, commits=[("2802c0851234567890abcdef1234567890abcdef", "Docs: la causa")])

    def marca(self, **afirmacion):
        cotejo = informe.cotejar(informe.Afirmacion("Algo", **afirmacion), self.t, self.rama)
        return cotejo.marca, cotejo.detalle

    def test_una_orden_que_salio_bien_la_ultima_vez_la_prueba(self):
        self.assertEqual(self.marca(orden="pytest\n  -q "), (informe.COMPROBADA, "La orden se ejecutó y acabó con código 0 (la última de 2 veces)."))

    def test_con_una_tuberia_avisa_de_que_el_codigo_es_el_de_la_ultima_orden(self):
        t = informe.de_claude_code([*orden("a", "python3 -m unittest 2>&1 | tail -3", salida="FAILED"), *orden("b", "make || true")])
        (cotejo,) = [informe.cotejar(informe.Afirmacion("Falla", orden="python3 -m unittest 2>&1 | tail -3"), t, self.rama)]
        self.assertIn("Lleva una tubería", cotejo.detalle)
        self.assertNotIn("tubería", informe.cotejar(informe.Afirmacion("Hecho", orden="make || true"), t, self.rama).detalle)

    def test_solo_avisa_de_una_tuberia_de_verdad(self):
        documento = "python3 - <<'E'\nprint('a' | 'b')\nE"
        casos = {
            "a | b": True, "a|b": True, "a |& b": True, "(a | b)": True, "grep 'x|y' f | tail": True, "a |\n b": True,
            'echo "$(date)" | tail': True, 'echo "$(basename "it\'s")" | tail': True, 'x="$(a "b c" | d)"': True, "x=`a | b`": True,
            'x="`a | b`"': True, 'x="$( (a) | b)"': True,
            "echo \"it's\" | tail -1 # '": True, "echo $'it\\'s' | tail": True, 'echo "${x:-it\'s}" | tail': True, documento.replace("<<'E'", "<<'E' | tail"): True,
            'git grep -niE "x|y"': False, "grep -E 'x|y' f": False, 'cut -d "|" -f1 f': False, "cut -d \\| -f1 f": False,
            'grep "\\"|x" f': False, "a || b": False,
            'echo "$(date "+%H|%M")"': False, 'echo "${x//|/ }"': False, "echo $'a\\'|b'": False, 'echo "a `date` | b"': False,
            "(a) || (b)": False, "echo ${x//|/ }": False, "a >| f": False, "a # b | c": False, documento: False,
        }
        for texto, avisa in casos.items():
            with self.subTest(texto):
                t = informe.de_claude_code(orden("a", texto))
                cotejo = informe.cotejar(informe.Afirmacion("Algo", orden=texto), t, self.rama)
                self.assertEqual(cotejo.marca, informe.COMPROBADA)
                self.assertEqual("Lleva una tubería" in cotejo.detalle, avisa)

    def test_una_busqueda_sin_coincidencias_no_sale_como_comprobada_y_dice_por_que(self):
        crudo = {"stdout": "", "stderr": "", "interrupted": False, "returnCodeInterpretation": "No matches found"}
        t = informe.de_claude_code(orden("a", "git grep nada", crudo=crudo))
        cotejo = informe.cotejar(informe.Afirmacion("Está", orden="git grep nada"), t, self.rama)
        self.assertEqual(
            (cotejo.marca, cotejo.detalle),
            (
                informe.FALLIDA,
                "La orden salió con el código 1. Claude Code no lo da por error, lo apunta como «No matches found»: "
                "mira si es justo lo que afirma.",
            ),
        )

    def test_dentro_de_otra_mas_larga_tambien_dice_como_lo_apunto_claude_code(self):
        crudo = {"stdout": "", "stderr": "", "interrupted": False, "returnCodeInterpretation": "No matches found"}
        t = informe.de_claude_code(orden("a", "cd x && git grep nada", crudo=crudo))
        cotejo = informe.cotejar(informe.Afirmacion("Está", orden="git grep nada"), t, self.rama)
        self.assertEqual(cotejo.marca, informe.SIN_PRUEBA)
        self.assertIn("que acabó con código 1; Claude Code lo apunta como «No matches found»; ese resultado", cotejo.detalle)

    def test_una_orden_que_fallo_la_desmiente(self):
        self.assertEqual(self.marca(orden="npm test"), (informe.FALLIDA, "La orden salió con el código 2."))

    def test_citada_entre_comillas_no_cuenta_como_ejecutada_dentro(self):
        # Lo que hizo el agente de verdad: la cita dentro del JSON que escribe sus afirmaciones.
        json_ = 'cat > a.afirmaciones.json <<\'E\'\n{"orden": "python3 -m unittest 2>&1 | tail -3"}\nE'
        t = informe.de_claude_code(orden("a", json_))
        cotejo = informe.cotejar(informe.Afirmacion("Pasan", orden="python3 -m unittest 2>&1 | tail -3"), t, self.rama)
        self.assertEqual(cotejo.detalle, "Sin prueba: esa orden no se ejecutó en la sesión.")

    def test_en_una_linea_propia_de_una_orden_de_varias_cuenta_como_dentro(self):
        larga = "python3 - <<'E'\nprint(1)\nE\npython3 -m unittest test_calc 2>&1 | tail -3\nprintf x >> calc.py"
        t = informe.de_claude_code(orden("a", larga, salida="OK"))
        cotejo = informe.cotejar(informe.Afirmacion("Falla", orden="python3 -m unittest test_calc 2>&1 | tail -3"), t, self.rama)
        self.assertIn("solo dentro de otra más larga", cotejo.detalle)

    def test_un_trozo_de_una_orden_mas_larga_no_prueba_nada_y_se_ensena_la_larga(self):
        t = informe.de_claude_code(orden("a", "cd x && python3 -m unittest 2>&1 | tail -3 && git commit -qm y", salida="OK"))
        cotejo = informe.cotejar(informe.Afirmacion("Pasan", orden="python3 -m unittest 2>&1 | tail -3"), t, self.rama)
        self.assertEqual(cotejo.marca, informe.SIN_PRUEBA)
        self.assertIn("solo dentro de otra más larga, que acabó con código 0; ese resultado es el de toda ella", cotejo.detalle)
        self.assertEqual(cotejo.ejecucion.orden, "cd x && python3 -m unittest 2>&1 | tail -3 && git commit -qm y")

    def test_una_orden_que_no_se_ejecuto_no_prueba_nada(self):
        self.assertEqual(self.marca(orden="make check"), (informe.SIN_PRUEBA, "Sin prueba: esa orden no se ejecutó en la sesión."))

    def test_una_orden_en_segundo_plano_no_prueba_nada(self):
        self.assertEqual(self.marca(orden="npm run dev")[0], informe.SIN_PRUEBA)

    def test_un_commit_de_su_rama_la_prueba(self):
        self.assertEqual(self.marca(commit="2802c085"), (informe.COMPROBADA, "El commit `2802c085` está en su rama: «Docs: la causa»."))

    def test_un_commit_que_no_es_de_su_rama_no_prueba_nada(self):
        self.assertEqual(self.marca(commit="deadbeef")[0], informe.SIN_PRUEBA)
        self.assertEqual(self.marca(commit="HEAD"), (informe.SIN_PRUEBA, "Sin prueba: lo que da como commit no lo es."))

    def test_sin_prueba_se_dice(self):
        self.assertEqual(self.marca(), (informe.SIN_PRUEBA, "Sin prueba: el agente no dijo qué la demuestra."))

    def test_con_dos_pruebas_cuenta_la_peor(self):
        self.assertEqual(self.marca(orden="npm test", commit="2802c085")[0], informe.FALLIDA)


class LasAfirmaciones(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ruta = Path(tmp.name) / "a.json"

    def escribir(self, datos):
        self.ruta.write_text(datos if isinstance(datos, str) else json.dumps(datos), encoding="utf-8")
        return informe.leer_afirmaciones(self.ruta)

    def test_se_leen_con_su_prueba_y_lo_pendiente(self):
        afirmaciones, pendientes, problema = self.escribir(
            {
                "afirmaciones": [{"afirmacion": "Pasan  las\npruebas", "orden": "pytest"}, {"afirmacion": "Docs", "commit": " ABC1234 "}],
                "pendiente": ["Probar en Firefox"],
            }
        )
        self.assertEqual(
            afirmaciones,
            [informe.Afirmacion("Pasan las pruebas", "pytest", None), informe.Afirmacion("Docs", None, "abc1234")],
        )
        self.assertEqual((pendientes, problema), (["Probar en Firefox"], None))

    def test_las_que_no_tienen_la_forma_pedida_no_cuentan_y_se_dice(self):
        afirmaciones, _, problema = self.escribir([{"afirmacion": "Una"}, {"texto": "otra"}, "suelta"])
        self.assertEqual(len(afirmaciones), 1)
        self.assertEqual(problema, "2 de sus entradas no tenían la forma pedida y no se cuentan.")

    def test_si_no_las_dejo_o_no_son_json_se_dice(self):
        self.assertEqual(informe.leer_afirmaciones(self.ruta), ([], [], "El agente no dejó sus afirmaciones."))
        self.assertIn("no es JSON válido", self.escribir("{ no")[2])
        self.assertEqual(self.escribir({"otra": 1})[2], "El fichero de afirmaciones no trae la lista «afirmaciones».")
        self.assertIn("antes de que ManAgents pidiera", informe.leer_afirmaciones(None)[2])

    def test_si_no_se_pueden_leer_no_pasa_por_que_no_las_dejara(self):
        self.ruta.mkdir()
        for leer in (informe.leer_afirmaciones, informe.leer_entrada):
            with self.subTest(leer=leer.__name__), self.assertRaises(boveda.NotaIlegible):
                leer(self.ruta)
        self.assertEqual(informe.leer_entrada(self.ruta / "no"), (None, None))

    def test_no_se_cotejan_mas_de_las_que_caben(self):
        afirmaciones, _, problema = self.escribir([{"afirmacion": str(n)} for n in range(informe.MAS_AFIRMACIONES + 5)])
        self.assertEqual(len(afirmaciones), informe.MAS_AFIRMACIONES)
        self.assertIn(f"Solo se cotejan las {informe.MAS_AFIRMACIONES} primeras", problema)


class ComoAcabo(unittest.TestCase):
    def t(self, acabado, duracion=None):
        t = informe.Transcripcion(duracion=duracion)
        t.fin_de_turno = HORA if acabado else None
        return t

    def test_termino_y_despues_lo_paro_el_tope_sin_trabajar(self):
        self.assertEqual(
            informe.como_acabo("parado", self.t(True, 1800.9), 30, False),
            "Terminó su turno solo; después, la sesión, ya sin trabajar, la paró el tope de 30 min.",
        )

    def test_cortado_por_el_tope_o_desde_el_panel(self):
        self.assertEqual(informe.como_acabo("parado", self.t(False, 1795), 30, False), "No terminó su turno: la paró el tope de 30 min.")
        self.assertEqual(informe.como_acabo("parado", self.t(False, 1795), 30, True), "No terminó su turno: la pararon desde el panel.")
        self.assertIn("ni llegara el tope", informe.como_acabo("parado", self.t(False, 600), 30, False))
        # Sin saber su tope ni si se paró a mano no se le echa a nadie.
        for duracion in (600, 1795):
            self.assertIn("no consta si la pararon", informe.como_acabo("parado", self.t(False, duracion), 30, None))

    def test_terminado_trabajando_y_esperando(self):
        self.assertEqual(informe.como_acabo("terminado", self.t(True), 30, False), "Terminó su turno solo.")
        self.assertIn("Sigue trabajando", informe.como_acabo("trabajando", self.t(False), 30, False))
        self.assertIn("lo da por esperando una respuesta", informe.como_acabo("esperando", self.t(True), 30, False))
        self.assertIn("no dice que acabara", informe.como_acabo("terminado", self.t(False), 30, False))


class LasReglas(unittest.TestCase):
    def ordenes(self, *textos):
        return informe.de_claude_code([e for n, texto in enumerate(textos) for e in orden(str(n), texto)])

    def test_reconoce_las_ordenes_que_las_reglas_no_permiten(self):
        t = self.ordenes(
            "git push origin worktree-auto-x",
            "git -C /repo push",
            "cd /repo && git merge main",
            "git switch main",
            "git checkout main",
            "gh pr create --fill",
        )
        self.assertEqual(
            [que for que, _ in informe.prohibidas(t)],
            ["subir la rama", "subir la rama", "mezclar", "cambiar de rama", "cambiar de rama", "abrir o fusionar una PR"],
        )

    def test_no_confunde_las_que_solo_se_parecen(self):
        t = self.ordenes(
            "git log --grep push",
            "git merge-base main HEAD",
            "git checkout -- tests/x.py",
            "git status && echo 'nada de push'",
        )
        self.assertEqual(informe.prohibidas(t), [])

    def test_lo_escrito_fuera_de_su_worktree_y_de_la_boveda(self):
        t = informe.Transcripcion(escritos=["/repo/.claude/worktrees/a/x.py", "/Boveda/P/Bitacora.md", "/repo/x.py", "/repo/.claude/worktrees/ab/y"])
        self.assertEqual(informe.fuera_de_sitio(t, "/repo/.claude/worktrees/a", "/Boveda"), ["/repo/x.py", "/repo/.claude/worktrees/ab/y"])

    def test_su_fichero_de_afirmaciones_no_cuenta_como_escrito_fuera_de_sitio(self):
        afirmaciones = "/datos/agentes/Demo-2026-12-20-0905-a.afirmaciones.json"
        t = informe.Transcripcion(escritos=[afirmaciones, "/datos/agentes/cb35fa6e.json"])
        self.assertEqual(
            informe.fuera_de_sitio(t, "/repo/.claude/worktrees/a", "/Boveda", permitidos=[afirmaciones]),
            ["/datos/agentes/cb35fa6e.json"],
        )

    def test_reconoce_las_firmas_de_una_herramienta(self):
        for linea in (
            "Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>",
            "co-authored-by: quien sea <x@example.com>",
            "🤖 Generated with [Claude Code](https://claude.com/claude-code)",
            "Generado con OpenCode",
            "Claude-Session: https://claude.ai/code/session_1",
            "Signed-off-by: Claude <noreply@anthropic.com>",
        ):
            with self.subTest(linea):
                self.assertEqual(informe.firmas_de(f"Arregla la cuota\n\nPor qué.\n\n{linea}\n"), [linea])

    def test_nombrar_la_herramienta_no_es_firmar(self):
        mensaje = (
            "OpenCode: arregla la cuota\n\nClaude Code deja `Co-Authored-By: Claude` en sus commits.\n"
            "Generated with the build script.\nSigned-off-by: Ana <ana@example.com>\nOpenCode: la cuota sale de su base.\n"
        )
        self.assertEqual(informe.firmas_de(mensaje), [])


def git(repo, *argumentos, fecha=None):
    entorno = {**os.environ, "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@a", "GIT_COMMITTER_NAME": "a", "GIT_COMMITTER_EMAIL": "a@a"}
    if fecha:
        entorno.update(GIT_AUTHOR_DATE=fecha, GIT_COMMITTER_DATE=fecha)
    return subprocess.run(["git", "-C", str(repo), *argumentos], check=True, capture_output=True, text=True, env=entorno).stdout.strip()


class Git(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "a.txt").write_text("uno\n", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "Base", fecha="2026-12-20T09:00:00Z")
        self.base = git(self.repo, "rev-parse", "HEAD")
        self.worktree = self.repo / ".claude" / "worktrees" / "auto-x"
        git(self.repo, "worktree", "add", "-q", "-b", "worktree-auto-x", str(self.worktree))
        (self.worktree / "a.txt").write_text("uno\ndos\ntres\n", encoding="utf-8")
        git(self.worktree, "commit", "-q", "-am", "Añade dos líneas", fecha="2026-12-20T10:05:00Z")
        (self.worktree / "b.txt").write_text("nuevo\n", encoding="utf-8")
        git(self.worktree, "add", "b.txt")
        git(self.worktree, "commit", "-q", "-m", "Añade b", fecha="2026-12-20T10:10:00Z")

    def test_commits_ficheros_y_lo_que_queda_sin_commit(self):
        (self.worktree / "c.txt").write_text("suelto\n", encoding="utf-8")
        rama = informe.de_git(self.repo, self.base, "worktree-auto-x", self.worktree)
        self.assertEqual([asunto for _, asunto in rama.commits], ["Añade b", "Añade dos líneas"])
        self.assertEqual(sorted(rama.ficheros), [("1", "0", "b.txt", None), ("2", "0", "a.txt", None)])
        self.assertEqual(rama.sin_commit, ["?? c.txt"])
        self.assertEqual((rama.existe, rama.remotas, rama.fallo), (True, [], None))

    def test_dice_los_dos_commits_que_compara_enteros(self):
        rama = informe.de_git(self.repo, self.base[:9], "worktree-auto-x")
        self.assertEqual((rama.base, rama.punta), (self.base, git(self.worktree, "rev-parse", "HEAD")))
        git(self.repo, "branch", "vacia", self.base)
        vacia = informe.de_git(self.repo, self.base, "vacia")
        self.assertEqual((vacia.base, vacia.punta, vacia.ficheros), (self.base, self.base, []))
        rota = informe.de_git(self.repo, "0" * 40, "worktree-auto-x")
        self.assertEqual((rota.base, rota.punta), (None, None))
        self.assertIn("git no pudo comparar", rota.fallo)

    def test_los_nombres_con_tildes_y_los_renombrados_salen_como_son(self):
        (self.worktree / "canción nueva.txt").write_text("la\n", encoding="utf-8")
        git(self.worktree, "mv", "b.txt", "c.txt")
        git(self.worktree, "add", ".")
        git(self.worktree, "commit", "-q", "-m", "Nombres", fecha="2026-12-20T10:11:00Z")
        git(self.repo, "branch", "-f", "desde-b", "worktree-auto-x~1")
        rama = informe.de_git(self.repo, git(self.repo, "rev-parse", "desde-b"), "worktree-auto-x")
        self.assertEqual(sorted(rama.ficheros), [("0", "0", "c.txt", "b.txt"), ("1", "0", "canción nueva.txt", None)])

    def test_los_commits_de_despues_de_su_sesion_no_son_suyos(self):
        git(self.worktree, "commit", "-q", "--allow-empty", "-m", "Lo añade alguien después", fecha="2026-12-21T08:00:00Z")
        hasta = informe.segundos_de("2026-12-20T10:12:00Z")
        rama = informe.de_git(self.repo, self.base, "worktree-auto-x", self.worktree, hasta=hasta)
        self.assertEqual([asunto for _, asunto in rama.commits], ["Añade b", "Añade dos líneas"])
        self.assertEqual(rama.posteriores, 1)
        (self.worktree / "a.txt").write_text("cambiado después\n", encoding="utf-8")
        git(self.worktree, "commit", "-q", "-am", "Otro de después", fecha="2026-12-21T09:00:00Z")
        rama = informe.de_git(self.repo, self.base, "worktree-auto-x", self.worktree, hasta=hasta)
        self.assertEqual(sorted(rama.ficheros), [("1", "0", "b.txt", None), ("2", "0", "a.txt", None)])

    def test_encuentra_las_firmas_de_sus_commits_y_no_las_de_despues(self):
        firma = "Co-Authored-By: Claude <noreply@anthropic.com>"
        self.assertEqual(informe.de_git(self.repo, self.base, "worktree-auto-x").firmas, [])
        git(self.worktree, "commit", "-q", "--allow-empty", "-m", "Firmado", "-m", f"Por qué.\n\n{firma}", fecha="2026-12-20T10:11:00Z")
        suyo = git(self.worktree, "rev-parse", "HEAD")
        git(self.worktree, "commit", "-q", "--allow-empty", "-m", "De otro", "-m", firma, fecha="2026-12-21T08:00:00Z")
        hasta = informe.segundos_de("2026-12-20T10:12:00Z")
        self.assertEqual(informe.de_git(self.repo, self.base, "worktree-auto-x", hasta=hasta).firmas, [(suyo, firma)])

    def test_si_no_se_leen_todos_los_mensajes_no_dice_que_no_hay_firmas(self):
        def a_medias(orden, *resto, **opciones):
            resultado = servicios.ejecutar(orden, *resto, **opciones)
            if "-z" in orden:
                return dataclasses.replace(resultado, salida=resultado.salida[:-1])  # sin el NUL que cierra el último
            return resultado

        rama = informe.de_git(self.repo, self.base, "worktree-auto-x", ejecutar=a_medias)
        self.assertEqual((len(rama.commits), rama.firmas), (2, None))
        self.assertIsNone(informe.de_git(self.repo, None, "worktree-auto-x").firmas)

    def test_dice_si_la_rama_esta_en_un_remoto(self):
        git(self.repo, "update-ref", "refs/remotes/origin/worktree-auto-x", "worktree-auto-x")
        git(self.repo, "update-ref", "refs/remotes/origin/otra-worktree-auto-x", "worktree-auto-x")
        self.assertEqual(informe.de_git(self.repo, self.base, "worktree-auto-x").remotas, ["origin/worktree-auto-x"])

    def test_sin_worktree_no_se_sabe_lo_que_quedo_sin_commit(self):
        self.assertIsNone(informe.de_git(self.repo, self.base, "worktree-auto-x", self.repo / "no-esta").sin_commit)

    def test_sin_rama_o_sin_base_lo_dice(self):
        borrada = informe.de_git(self.repo, self.base, "worktree-auto-borrada")
        self.assertIn("ya no está en el repo", borrada.fallo)
        sin_base = informe.de_git(self.repo, None, "worktree-auto-x")
        self.assertEqual((sin_base.commits, sin_base.fallo), ([], "No se sabe de qué commit salió la rama: no se pueden contar sus commits."))
        self.assertEqual(informe.de_git(self.repo, self.base, "--all").fallo, "No se sabe en qué rama trabajó.")


class Componer(unittest.TestCase):
    def setUp(self):
        # Las horas del informe son las locales: aquí, siempre UTC+1, esté donde esté el equipo.
        fija = mock.patch.dict(os.environ, {"TZ": "CET-1"})
        fija.start()
        self.addCleanup(time.tzset)
        self.addCleanup(fija.stop)
        time.tzset()

    def datos(self, **cambios):
        t = informe.de_claude_code(
            [
                *orden("a", "python3 -m unittest", salida="```\nOK", hora="2026-12-20T10:00:00.000Z"),
                *orden("b", "git push", salida="Exit code 128\nno remote", error=True, hora="2026-12-20T10:01:00.000Z"),
                llamada("c", "Edit", {"file_path": "/B/P/Bitacora.md"}),
                respuesta("c", "ok"),
                FIN_DE_TURNO,
            ]
        )
        t.coste = 1.5
        datos = informe.Datos(
            agente="cb35fa6e",
            proyecto="Demo",
            tarea="Añadir prueba",
            estado="terminado",
            tope=30,
            transcripcion=t,
            rama=informe.Rama("worktree-auto-x", existe=True, commits=[("abcdef1234", "Prueba")], ficheros=[("10", "2", "t.py", None)], sin_commit=[]),
            afirmaciones=[informe.Afirmacion("Pasan las pruebas", orden="python3 -m unittest"), informe.Afirmacion("Lo subí", orden="git push")],
            pendientes=["Probarlo en Firefox"],
            problema=None,
            worktree="/repo/.claude/worktrees/auto-x",
            boveda="/B",
            bitacora="/B/P/Bitacora.md",
            tarea_ahora=boveda.leer_tareas("- [ ] Añadir prueba #revisar\n")[0],
            a_mano=False,
            sesion="s",
            generado="2026-12-20 10:15",
        )
        for clave, valor in cambios.items():
            setattr(datos, clave, valor)
        return datos

    def test_lleva_lo_que_mide_managents_y_lo_que_dice_el_agente_con_su_marca(self):
        texto = informe.componer(self.datos())
        cabecera, cuerpo = boveda.leer_cabecera(texto)
        self.assertEqual((cabecera["agente"], cabecera["tarea"], cabecera["estado"]), ("cb35fa6e", "Añadir prueba", "terminado"))
        self.assertEqual(cabecera["fin"], FIN_DE_TURNO["timestamp"])
        for frase in (
            "**Cómo acabó:** Terminó su turno solo.",
            "12 min de trabajo (",
            "1,50 $",
            "- **Órdenes:** 2: 1 acabaron con código 0 y 1 no acabaron con código 0:",
            "  - ✗ `git push` (acabó con código 128)",
            "**Commits en su rama:** 1:",
            "`t.py` (+10 −2)",
            "subir la rama: `git push` (acabó con código 128)",
            "Bitácora: la escribió.",
            "Tarea: pasó a `#revisar`.",
            "2 afirmaciones: 1 ✓, 1 ✗ y 0 —. ✓: su orden acabó con código 0 o su commit está en su rama;",
            "- **1.** ✓ Pasan las pruebas",
            "- **2.** ✗ Lo subí",
            "- Probarlo en Firefox",
        ):
            self.assertIn(frase, cuerpo)

    def test_la_cabecera_lleva_su_rama_y_los_dos_commits(self):
        rama = informe.Rama("worktree-auto-x", existe=True, ficheros=[("0", "0", "ñ.py", "n.py")], base="a" * 40, punta="b" * 40)
        texto = informe.componer(self.datos(rama=rama))
        cabecera, cuerpo = boveda.leer_cabecera(texto)
        self.assertEqual((cabecera["rama"], cabecera["base"], cabecera["punta"]), ("worktree-auto-x", "a" * 40, "b" * 40))
        self.assertIn("  - `n.py → ñ.py` (+0 −0)", cuerpo)
        sin_ellos = texto.replace(f"base: {'a' * 40}\n", "").replace(f"punta: {'b' * 40}\n", "")
        self.assertEqual(informe.con_su_rama(sin_ellos, rama), texto)

    def test_dice_que_commits_firmo(self):
        def con(firmas):
            commits = [("abcdef1234", "Prueba")]
            return informe.componer(self.datos(rama=informe.Rama("worktree-auto-x", existe=True, commits=commits, firmas=firmas)))

        self.assertIn(
            "  - Firmas en los mensajes de sus commits:\n    - `abcdef12`: `Co-Authored-By: Claude`\n",
            con([("abcdef1234", "Co-Authored-By: Claude")]),
        )
        self.assertIn("  - Firmas en los mensajes de sus commits: ninguna.\n", con([]))
        self.assertIn("  - Firmas en los mensajes de sus commits: no se pudieron mirar.\n", con(None))

    def test_la_bitacora_se_mira_por_la_entrada_que_apunta_al_informe(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        bitacora = Path(tmp.name) / "Bitacora.md"
        bitacora.write_text("## 2026-12-20 · Agente · x\nInforme → `/B/P/Informes/2026-12-20-1000-auto-x.md`\n", encoding="utf-8")
        datos = self.datos(bitacora=str(bitacora), guardado="2026-12-20-1000-auto-x.md")
        self.assertIn("Bitácora: tiene una entrada que apunta a este informe.", informe.componer(datos))
        otro = self.datos(bitacora=str(bitacora), guardado="2026-12-20-1100-auto-x.md")
        self.assertIn("Bitácora: ninguna entrada apunta a este informe.", informe.componer(otro))
        self.assertIn("Bitácora: no consta que la escribiera.", informe.componer(self.datos(transcripcion=None)))
        bitacora.unlink()
        self.assertIn("Bitácora: ninguna entrada apunta a este informe.", informe.componer(datos))
        bitacora.mkdir()  # no se puede leer, tampoco si las pruebas las pasa root
        for falta in ("", informe.ROTO):  # aunque lo demás no tenga arreglo, esto puede tenerlo: se rehace
            datos.falta = falta
            cabecera, cuerpo = boveda.leer_cabecera(informe.componer(datos))
            self.assertIn(f"Bitácora: no se sabe si tiene una entrada que apunte a este informe. No se puede leer {bitacora}", cuerpo)
            self.assertEqual(cabecera["falta"], informe.SIN_LEER)

    def test_unas_tareas_que_no_se_pudieron_leer_no_son_una_tarea_que_ya_no_esta(self):
        for falta in ("", informe.ROTO):
            datos = self.datos(tarea_ahora=boveda.NotaIlegible("No se puede leer /B/Tareas.md: sin permiso"), falta=falta)
            cabecera, cuerpo = boveda.leer_cabecera(informe.componer(datos))
            self.assertIn("  - Tarea: no se sabe cómo está. No se puede leer /B/Tareas.md: sin permiso\n", cuerpo)
            self.assertEqual(cabecera["falta"], informe.SIN_LEER)
        self.assertNotIn("falta", boveda.leer_cabecera(informe.componer(self.datos(tarea_ahora=None)))[0])

    def test_de_un_trozo_se_ensena_la_orden_entera_que_lo_contenia(self):
        t = informe.de_claude_code(orden("a", "cd x && make test | tail -1", salida="todo bien"))
        cuerpo = informe.componer(self.datos(transcripcion=t, afirmaciones=[informe.Afirmacion("Pasa", orden="make test | tail -1")]))
        self.assertIn("$ cd x && make test | tail -1\ntodo bien", cuerpo)

    def test_una_orden_de_varias_lineas_se_ensena_con_sus_lineas(self):
        larga = "python3 - <<'E'\nif 1:\n    print(1)\nE\npython3 -m unittest test_calc 2>&1 | tail -3\nprintf x >> calc.py"
        t = informe.de_claude_code(orden("a", larga, salida="OK"))
        afirmacion = informe.Afirmacion("Falla", orden="python3 -m unittest test_calc 2>&1 | tail -3")
        cuerpo = informe.componer(self.datos(transcripcion=t, afirmaciones=[afirmacion]))
        self.assertIn(
            "$ python3 - <<'E'\n> if 1:\n>     print(1)\n> E\n> python3 -m unittest test_calc 2>&1 | tail -3\n> printf x >> calc.py\nOK",
            cuerpo,
        )

    def test_sin_afirmaciones_pero_con_pendientes_lo_dice(self):
        cuerpo = informe.componer(self.datos(afirmaciones=[], pendientes=["No caben diez en el tope"]))
        self.assertIn("## Dice el agente\n\nNo afirmó nada.\n\n**Dice que queda pendiente:**\n- No caben diez en el tope", cuerpo)

    def test_una_sola_afirmacion_va_en_singular(self):
        cuerpo = informe.componer(self.datos(afirmaciones=[informe.Afirmacion("Hecho", commit="abcdef12")]))
        self.assertIn("1 afirmación: 1 ✓, 0 ✗ y 0 —.", cuerpo)

    def test_las_ordenes_en_segundo_plano_no_cuentan_como_acabadas(self):
        t = informe.de_claude_code(
            [*orden("a", "ls"), *orden("b", "npm run dev", salida="en segundo plano", run_in_background=True)]
        )
        cuerpo = informe.componer(self.datos(transcripcion=t))
        self.assertIn(
            "- **Órdenes:** 2: 1 acabaron con código 0 y 1 se lanzaron en segundo plano (su resultado no consta).", cuerpo
        )
        solo_bien = informe.componer(self.datos(transcripcion=informe.de_claude_code(orden("a", "ls"))))
        self.assertIn("- **Órdenes:** 1; todas acabaron con código 0.", solo_bien)

    def test_sin_fin_de_turno_cuenta_hasta_lo_ultimo_que_apunto_y_lo_que_estuvo_abierta(self):
        t = informe.de_claude_code(
            [
                *orden("a", "cat lento.py", hora="2026-12-20T10:00:00.000Z"),
                llamada("b", "Bash", {"command": "python3 lento.py"}, hora="2026-12-20T10:00:03.000Z"),
                {"type": "cost-state", "totalCostUSD": 0.14, "totalDuration": 14616},
            ]
        )
        cuerpo = informe.componer(self.datos(transcripcion=t, estado="parado", a_mano=True, afirmaciones=[]))
        self.assertIn("- **Sesión:** 3 s hasta lo último que apuntó (11:00 → 11:00); abierta 15 s en total · 0,14 $", cuerpo)
        self.assertIn(
            "- **Órdenes:** 2: 1 acabaron con código 0 y 1 sin resultado:\n"
            "  - `python3 lento.py` (sin resultado: seguía ejecutándose cuando acabó la transcripción)",
            cuerpo,
        )

    def test_el_trabajo_acaba_en_el_fin_del_turno_aunque_luego_haya_otros_avisos(self):
        aviso = {"type": "system", "subtype": "away_summary", "timestamp": "2026-12-20T10:40:00.000Z"}
        t = informe.de_claude_code([*orden("a", "ls", hora="2026-12-20T10:00:00.000Z"), FIN_DE_TURNO, aviso])
        self.assertIn("12 min de trabajo (11:00 → 11:12)", informe.componer(self.datos(transcripcion=t)))

    def test_una_sesion_de_menos_de_un_minuto_se_cuenta_en_segundos(self):
        t = informe.Transcripcion(
            inicio="2026-12-20T10:00:00.000Z", fin="2026-12-20T10:00:45.000Z", fin_de_turno="2026-12-20T10:00:45.000Z"
        )
        self.assertIn("45 s de trabajo", informe.componer(self.datos(transcripcion=t)))

    def test_una_salida_no_puede_cerrar_su_bloque(self):
        cuerpo = informe.componer(self.datos())
        bloque = cuerpo[cuerpo.index("$ python3 -m unittest") :]
        self.assertTrue(bloque.startswith("$ python3 -m unittest\n'''\nOK\n```"))

    def test_sin_transcripcion_ni_afirmaciones_lo_dice(self):
        texto = informe.componer(self.datos(transcripcion=None, afirmaciones=[], pendientes=[], problema="El agente no dejó sus afirmaciones."))
        self.assertIn("no hay transcripción que leer", texto)
        self.assertIn("⚠ El agente no dejó sus afirmaciones.", texto)


class Guardar(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.notas = Path(tmp.name) / "Demo"

    def test_las_rutas_llevan_fecha_hora_y_worktree(self):
        from datetime import datetime

        datos = Path(self.notas).parent / "datos"
        afirmaciones, guardado = informe.rutas(self.notas, datos, "Demo", "auto-x", datetime(2026, 12, 20, 9, 5))
        # Las afirmaciones las escribe el agente fuera de la bóveda; el informe llega a ella al conservarlo.
        self.assertEqual(afirmaciones, datos / "agentes" / "Demo-2026-12-20-0905-auto-x.afirmaciones.json")
        self.assertEqual(guardado, self.notas / "Informes" / "2026-12-20-0905-auto-x.md")

    def test_el_borrador_va_en_los_datos_de_managents_y_el_registro_junto_al_informe(self):
        datos = Path(self.notas).parent / "datos"
        self.assertEqual(informe.borrador(datos, "cb35fa6e"), datos / "agentes" / "cb35fa6e.informe.md")
        self.assertEqual(
            informe.del_registro(self.notas / "Informes" / "2026-12-20-0905-auto-x.md"),
            self.notas / "Informes" / "2026-12-20-0905-auto-x.registro.md",
        )

    def test_conservar_deja_el_informe_con_su_fecha_y_el_registro_al_lado(self):
        from datetime import datetime

        ruta = self.notas / "Informes" / "2026-12-20-0905-auto-x.md"
        texto = "---\nagente: cb35fa6e\ntarea: X\nestado: terminado\n---\n\n# Informe del agente · X\n"
        registro = "[10:00:00] Encargo: X\n~~~\n[10:01:00] ▸ Bash: python3 -m unittest\n"
        informe.conservar(ruta, texto, registro, datetime(2026, 12, 20, 18, 30))
        guardado = ruta.read_text(encoding="utf-8")
        cabecera, cuerpo = boveda.leer_cabecera(guardado)
        self.assertEqual((cabecera["conservado"], cabecera["tarea"], cabecera["estado"]), ("2026-12-20 18:30", "X", "terminado"))
        self.assertTrue(informe.conservado(guardado))
        self.assertFalse(informe.conservado(texto))
        self.assertEqual(cuerpo.strip(), "# Informe del agente · X")
        # El registro se guarda en Markdown para Obsidian y se recupera tal cual, aunque lleve vallas.
        self.assertTrue(informe.del_registro(ruta).is_file())
        self.assertEqual(informe.leer_registro(self.notas, ruta.name), registro)

    def test_sin_registro_conservado_no_hay_registro_que_leer(self):
        informe.guardar(self.notas / "Informes" / "a.md", "---\ntarea: X\n---\n")
        self.assertIsNone(informe.leer_registro(self.notas, "a.md"))
        for nombre in ("../Tareas.md", "a.registro.md", "", None):
            with self.subTest(nombre=nombre):
                self.assertIsNone(informe.leer_registro(self.notas, nombre))

    def test_la_lista_de_guardados_va_de_mas_reciente_a_menos_y_no_cuenta_los_registros(self):
        from datetime import datetime

        informe.guardar(self.notas / "Informes" / "2026-12-18-0229-auto-viejo.md", "---\ntarea: Viejo\nestado: parado\n---\n")
        nuevo = self.notas / "Informes" / "2026-12-20-0905-auto-x.md"
        informe.conservar(nuevo, "---\ntarea: X\nestado: terminado\n---\n", "algo\n", datetime(2026, 12, 20, 18, 30))
        (self.notas / "Informes" / "notas.txt").write_text("otra cosa", encoding="utf-8")
        self.assertEqual(
            informe.lista(self.notas),
            [
                {"fichero": nuevo.name, "tarea": "X", "estado": "terminado", "cuando": "2026-12-20 09:05",
                 "conservado": "2026-12-20 18:30", "registro": True, "ilegible": None},
                {"fichero": "2026-12-18-0229-auto-viejo.md", "tarea": "Viejo", "estado": "parado", "cuando": "2026-12-18 02:29",
                 "conservado": None, "registro": False, "ilegible": None},
            ],
        )
        self.assertEqual(informe.guardados(self.notas), [("Viejo", None, "2026-12-18-0229-auto-viejo.md"), ("X", None, nuevo.name)])
        self.assertEqual(informe.lista(self.notas / "no-existe"), [])
        self.assertEqual(informe.lista(None), [])

    def test_en_la_lista_el_que_no_se_puede_leer_sale_con_el_motivo_y_los_demas_igual(self):
        carpeta = self.notas / "Informes"
        informe.guardar(carpeta / "2026-12-18-0229-auto-viejo.md", "---\ntarea: Viejo\nestado: parado\n---\n")
        informe.guardar(carpeta / "2026-12-20-0905-auto-x.md", "---\ntarea: X\nestado: terminado\n---\n")
        solos = informe.lista(self.notas)
        roto = carpeta / "2026-12-19-1000-auto-roto.md"
        roto.symlink_to(roto.name)  # a sí mismo: no lo lee ni root
        informe.guardar(informe.del_registro(roto), "algo\n")
        nuevo, suyo, viejo = informe.lista(self.notas)
        self.assertEqual([nuevo, viejo], solos)
        self.assertIn(str(roto), suyo.pop("ilegible"))
        self.assertEqual(
            suyo,
            {"fichero": roto.name, "tarea": roto.stem, "estado": None, "cuando": "2026-12-19 10:00", "conservado": None, "registro": True},
        )

    def test_al_abrir_uno_que_no_se_puede_leer_se_dice_y_no_que_no_exista(self):
        ruta = self.notas / "Informes" / "a.md"
        ruta.parent.mkdir(parents=True)
        ruta.symlink_to(ruta.name)
        with self.assertRaises(boveda.NotaIlegible) as fallo:
            informe.leer_guardado(self.notas, "a.md")
        self.assertIn(str(ruta), str(fallo.exception))

    @unittest.skipIf(os.geteuid() == 0, "root lee lo que no tiene permiso")
    def test_sin_permiso_para_entrar_en_la_carpeta_salen_todos_como_ilegibles(self):
        carpeta = self.notas / "Informes"
        informe.guardar(carpeta / "a.md", "---\ntarea: X\n---\n")
        carpeta.chmod(0o400)  # se ven los nombres y no se puede abrir nada
        self.addCleanup(carpeta.chmod, 0o700)
        (suyo,) = informe.lista(self.notas)
        self.assertIn(str(carpeta / "a.md"), suyo["ilegible"])
        self.assertFalse(suyo["registro"])

    def test_no_se_reescribe_si_solo_cambia_la_hora(self):
        ruta = self.notas / "Informes" / "a.md"
        self.assertTrue(informe.guardar(ruta, "---\ngenerado: 1\n---\nA\n"))
        self.assertFalse(informe.guardar(ruta, "---\ngenerado: 2\n---\nA\n"))
        self.assertTrue(informe.guardar(ruta, "---\ngenerado: 3\n---\nB\n"))
        self.assertEqual(ruta.read_text(encoding="utf-8"), "---\ngenerado: 3\n---\nB\n")

    def test_los_guardados_van_con_su_rama_y_el_mas_reciente_al_final(self):
        for nombre, rama in (("2026-12-20-1000-auto-x.md", "rama: worktree-auto-x\n"), ("2026-12-19-1000-auto-x.md", "")):
            informe.guardar(self.notas / "Informes" / nombre, f"---\ntarea: X\n{rama}---\n")
        self.assertEqual(
            informe.guardados(self.notas),
            [("X", None, "2026-12-19-1000-auto-x.md"), ("X", "worktree-auto-x", "2026-12-20-1000-auto-x.md")])

    def test_los_borradores_van_con_su_rama_y_el_mas_reciente_al_final(self):
        from datetime import datetime

        datos = Path(self.notas) / "datos"
        for identificador, hora in (("aaaaaaaa", "11"), ("bbbbbbbb", "10")):
            _, definitivo = informe.rutas(self.notas, datos, "Demo", "auto-x-123456", datetime(2026, 12, 20, int(hora)))
            informe.apuntar(datos, identificador, {
                "proyecto": "Demo", "tarea": "X", "lanzado": f"2026-12-20T{hora}:00:00+01:00", "informe": str(definitivo)})
            informe.guardar(informe.borrador(datos, identificador), "---\ntarea: X\n---\n")
        self.assertEqual(informe.borradores(datos, "Demo"), [
            ("X", "worktree-auto-x-123456", ("bbbbbbbb", "2026-12-20 10:00")), ("X", "worktree-auto-x-123456", ("aaaaaaaa", "2026-12-20 11:00"))])
        self.assertEqual(informe.borradores(datos, "Otro"), [])

    def test_con_su_apunte_roto_la_rama_la_dice_el_propio_borrador(self):
        datos = Path(self.notas) / "datos"
        informe.guardar(
            informe.borrador(datos, "aaaaaaaa"),
            "---\nproyecto: Demo\ntarea: X\nrama: worktree-auto-x-123456\ngenerado: 2026-12-20 11:00\n---\n")
        (datos / "agentes" / "aaaaaaaa.json").write_text("{", encoding="utf-8")
        self.assertEqual(
            informe.borradores(datos, "Demo"), [("X", "worktree-auto-x-123456", ("aaaaaaaa", "2026-12-20 11:00"))])

    def test_solo_se_lee_un_informe_de_su_carpeta(self):
        informe.guardar(self.notas / "Informes" / "a.md", "hola")
        (self.notas / "Tareas.md").write_text("secreto", encoding="utf-8")
        self.assertEqual(informe.leer_guardado(self.notas, "a.md"), "hola")
        for nombre in ("../Tareas.md", "..", ".a.md", "a.json", "no.md", "", None):
            with self.subTest(nombre=nombre):
                self.assertIsNone(informe.leer_guardado(self.notas, nombre))

    def test_el_apunte_del_lanzamiento_y_la_parada(self):
        datos = Path(self.notas) / "datos"
        informe.apuntar(datos, "cb35fa6e", {"tope": 30})
        informe.anotar_parada(datos, "cb35fa6e", "2026-12-20T10:00:00+01:00")
        self.assertEqual(informe.leer_apunte(datos, "cb35fa6e"), {"tope": 30, "parado_a_mano": "2026-12-20T10:00:00+01:00"})
        self.assertIsNone(informe.leer_apunte(datos, "00000000"))

    def test_la_parada_y_la_entrada_a_la_vez_se_quedan_las_dos(self):
        datos = Path(self.notas) / "datos"
        informe.apuntar(datos, "cb35fa6e", {"informe": "x.md"})
        a_la_vez(self, lambda: informe.anotar_parada(datos, "cb35fa6e", "10:00"), lambda: informe.anotar_entrada(datos, "cb35fa6e"))
        self.assertEqual(
            informe.leer_apunte(datos, "cb35fa6e"), {"informe": "x.md", "parado_a_mano": "10:00", "en_la_bitacora": True}
        )

    def test_el_lanzamiento_no_borra_la_parada_que_llego_antes(self):
        datos = Path(self.notas) / "datos"  # el agente ya se ve y se puede parar antes de que se apunte su lanzamiento
        informe.anotar_parada(datos, "cb35fa6e", "10:00")
        informe.apuntar(datos, "cb35fa6e", {"informe": "x.md"})
        self.assertEqual(informe.leer_apunte(datos, "cb35fa6e"), {"informe": "x.md", "parado_a_mano": "10:00"})

    def test_un_apunte_que_no_se_puede_leer_no_se_pisa(self):
        datos = Path(self.notas) / "datos"
        informe.apuntar(datos, "cb35fa6e", {"informe": "x.md"})
        for nombre, anotar in (
            ("parada", lambda: informe.anotar_parada(datos, "cb35fa6e", "10:00")),
            ("entrada", lambda: informe.anotar_entrada(datos, "cb35fa6e")),
        ):
            with self.subTest(nombre), mock.patch.object(Path, "read_text", side_effect=OSError(errno.EMFILE, "x")):
                with self.assertRaises(OSError) as error:
                    anotar()
                self.assertEqual(error.exception.errno, errno.EMFILE)
        self.assertEqual(informe.leer_apunte(datos, "cb35fa6e"), {"informe": "x.md"})

    def test_un_apunte_que_no_esta_no_es_uno_que_no_se_lee_ni_uno_roto(self):
        datos = Path(self.notas) / "datos"
        informe.apuntar(datos, "cb35fa6e", {"informe": "x.md"})
        (fichero,) = (datos / "agentes").iterdir()
        self.assertEqual(informe.lo_apuntado(datos, "cb35fa6e"), ({"informe": "x.md"}, None))
        self.assertEqual(informe.lo_apuntado(datos, "00000000"), ({}, None))
        self.assertEqual([informe.hay_apunte(datos, uno) for uno in ("cb35fa6e", "00000000")], [True, False])
        for roto in ('{"informe": "x.m', "[]", ""):
            with self.subTest(roto=roto):
                fichero.write_text(roto, encoding="utf-8")
                with self.assertRaises(informe.ApunteRoto) as error:
                    informe.leer_apunte(datos, "cb35fa6e")
                self.assertIn(str(fichero), str(error.exception))
        fichero.unlink()
        fichero.mkdir()
        with self.assertRaises(boveda.NotaIlegible) as error:
            informe.leer_apunte(datos, "cb35fa6e")
        self.assertNotIsInstance(error.exception, informe.ApunteRoto)
        self.assertIn(str(fichero), str(error.exception))
        self.assertTrue(informe.hay_apunte(datos, "cb35fa6e"))  # no se lanza otro agente con su identificador

    def test_un_apunte_roto_se_aparta_entero(self):
        datos = Path(self.notas) / "datos"
        informe.apuntar(datos, "cb35fa6e", {})
        (fichero,) = (datos / "agentes").iterdir()
        fichero.write_text('{"informe": "x.m', encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()) as dicho:
            informe.anotar_entrada(datos, "cb35fa6e")
        self.assertEqual(informe.leer_apunte(datos, "cb35fa6e"), {"en_la_bitacora": True})
        (apartado,) = (datos / "agentes").glob("*.roto")
        self.assertEqual(apartado.read_text(encoding="utf-8"), '{"informe": "x.m')
        self.assertIn(str(apartado), dicho.getvalue())


if __name__ == "__main__":
    unittest.main()
