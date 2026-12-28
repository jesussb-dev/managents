import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from managents import gancho, sesiones, vivo

SESION = "11111111-1111-4111-8111-111111111111"
OTRA = "22222222-2222-4222-8222-222222222222"


def antes(herramienta, ruta, identificador, t, **mas):
    return {"s": "antes", "t": t, "sesion": SESION, "h": herramienta, "id": identificador, "ruta": ruta, **mas}


def despues(herramienta, ruta, identificador, t):
    return {"s": "despues", "t": t, "sesion": SESION, "h": herramienta, "id": identificador, "ruta": ruta}


def skill(nombre, t, suceso="despues"):
    return {"s": suceso, "t": t, "sesion": SESION, "h": "Skill", "id": f"s{t}", "skill": nombre}


def turno(contexto, **mas):
    return {
        "type": "assistant",
        "isSidechain": False,
        "gitBranch": "main",
        "message": {"model": "claude-opus-5-5", "usage": {"input_tokens": 200, "cache_read_input_tokens": contexto - 200}},
        **mas,
    }


def compactada(tokens):
    """La marca que deja Claude Code al compactar, con lo que ocupan los mensajes que quedan."""
    return {"type": "system", "subtype": "compact_boundary", "isSidechain": False, "compactMetadata": {"postTokens": tokens}}


def pide(herramienta, ruta, identificador, momento="2026-12-26T23:00:00.000Z", clave="file_path", **mas):
    uso = {"type": "tool_use", "id": identificador, "name": herramienta, "input": {clave: ruta}}
    return {"type": "assistant", "isSidechain": False, "timestamp": momento, "message": {"content": [uso]}, **mas}


def contesta(identificador, fallo=False, tipo=None):
    hecho = {"type": "tool_result", "tool_use_id": identificador, "content": "ok", **({"is_error": True} if fallo else {})}
    return {"type": "user", "message": {"role": "user", "content": [hecho]}, "toolUseResult": "Error" if fallo else {"type": tipo}}


PETICION = {"type": "user", "message": {"role": "user", "content": "haz algo"}}
RESULTADO = {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "ok"}]}}


def lista_de_skills(nombres, inicial=True):
    return {"type": "attachment", "attachment": {"type": "skill_listing", "names": nombres, "isInitial": inicial}}


def escribir(ruta, entradas, modo="w"):
    with open(ruta, modo, encoding="utf-8") as fichero:
        for entrada in entradas:
            fichero.write(json.dumps(entrada, ensure_ascii=False) + "\n")


class Ajustes(unittest.TestCase):
    def test_cada_gancho_ejecuta_el_gancho_de_managents_con_el_fichero_de_avisos(self):
        ajustes = vivo.ajustes(Path("/cache/vivo/a b.jsonl"), python="/usr/bin/python3")
        self.assertEqual(
            set(ajustes["hooks"]),
            {
                "SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionRequest",
                "Stop", "StopFailure", "Notification",
            },
        )
        for suceso, grupos in ajustes["hooks"].items():
            self.assertEqual(len(grupos), 2 if suceso in ("SessionStart", "UserPromptSubmit") else 1)  # el otro, el del nombre
            (gancho,) = grupos[0]["hooks"]
            self.assertEqual(gancho["type"], "command")
            self.assertEqual(
                shlex.split(gancho["command"]),
                ["/usr/bin/python3", "-I", "-S", str(vivo.GANCHO), "/cache/vivo/a b.jsonl"],
            )

    def test_solo_las_herramientas_que_se_siguen_y_las_que_preguntan_lanzan_el_gancho(self):
        ajustes = vivo.ajustes(Path("/x.jsonl"))
        for suceso in ("PreToolUse", "PostToolUse", "PostToolUseFailure"):
            self.assertEqual(ajustes["hooks"][suceso][0]["matcher"], "Read|Edit|Write|NotebookEdit|Skill|Bash|AskUserQuestion|ExitPlanMode")
        # Un permiso lo puede pedir cualquier herramienta, también las de un servidor MCP.
        for suceso in ("SessionStart", "UserPromptSubmit", "PermissionRequest", "Stop", "StopFailure"):
            self.assertNotIn("matcher", ajustes["hooks"][suceso][0])

    def test_de_los_avisos_de_claude_code_solo_los_que_el_gancho_apunta(self):
        (grupo,) = vivo.ajustes(Path("/x.jsonl"))["hooks"]["Notification"]
        self.assertEqual(set(grupo["matcher"].split("|")), gancho.ESPERAS)

    def test_preparar_escribe_los_ajustes_y_deja_listo_el_fichero_de_avisos(self):
        with tempfile.TemporaryDirectory() as tmp:
            ajustes, avisos = vivo.preparar(Path(tmp) / "cache")
            otros, otros_avisos = vivo.preparar(Path(tmp) / "cache")
            self.assertEqual(avisos.read_text(encoding="utf-8"), "")
            orden = json.loads(ajustes.read_text(encoding="utf-8"))["hooks"]["Stop"][0]["hooks"][0]["command"]
            self.assertEqual(shlex.split(orden)[-1], str(avisos))
            self.assertNotEqual((ajustes, avisos), (otros, otros_avisos))
            self.assertEqual(ajustes.parent, Path(tmp) / "cache" / "vivo")

    def test_los_ajustes_llevan_la_linea_de_estado(self):
        ajustes = vivo.ajustes(
            Path("/x.jsonl"), python="/usr/bin/python3", linea=Path("/l.py"), cuota=Path("/c/q.json")
        )
        self.assertEqual(ajustes["statusLine"]["type"], "command")
        self.assertEqual(
            shlex.split(ajustes["statusLine"]["command"]), ["/usr/bin/python3", "-I", "-S", "/l.py", "/c/q.json", "5 h {uso} % usado"]
        )

    def test_sin_linea_los_ajustes_son_los_de_antes(self):
        self.assertNotIn("statusLine", vivo.ajustes(Path("/x.jsonl")))

    def test_preparar_lleva_la_linea_de_estado_con_el_fichero_de_cuota_de_claude(self):
        with tempfile.TemporaryDirectory() as tmp:
            ajustes, _ = vivo.preparar(Path(tmp) / "cache")
            orden = json.loads(ajustes.read_text(encoding="utf-8"))["statusLine"]["command"]
            partes = shlex.split(orden)
            self.assertEqual(partes[-3], str(vivo.LINEA_DE_ESTADO))
            self.assertEqual(partes[-2], str(Path(tmp) / "cache" / "cuota" / "claude-code.json"))

    def test_la_sesion_puede_ponerse_nombre_sin_pedir_permiso_y_solo_eso(self):
        ajustes = vivo.ajustes(Path("/cache/vivo/a b.jsonl"), python="/con espacio/python3")
        orden = vivo.orden_de_nombrar("/con espacio/python3")
        self.assertEqual(shlex.split(orden), ["/con espacio/python3", "-I", "-S", str(vivo.NOMBRAR)])
        self.assertEqual(ajustes["permissions"], {"allow": [f"Bash({orden} *)"]})
        self.assertEqual(ajustes["env"], {"MANAGENTS_NOMBRE": "/cache/vivo/a b.nombre"})

    def test_la_sesion_sin_nombre_recibe_con_cada_mensaje_como_ponerselo(self):
        with tempfile.TemporaryDirectory() as tmp:
            ajustes, avisos = vivo.preparar(Path(tmp) / "ca ché")
            ganchos = json.loads(ajustes.read_text(encoding="utf-8"))["hooks"]
            fichero = vivo.fichero_de_nombre(avisos)

            def avisar(suceso, **mas):
                aviso = json.dumps({"hook_event_name": suceso, "session_id": SESION, **mas})
                r = subprocess.run(ganchos[suceso][1]["hooks"][0]["command"], shell=True, input=aviso, text=True, capture_output=True, timeout=20)
                self.assertEqual((r.returncode, r.stderr), (0, ""))
                return r.stdout

            dicho = json.loads(avisar("UserPromptSubmit", prompt="Arregla la suma"))["hookSpecificOutput"]
            self.assertEqual(dicho["hookEventName"], "UserPromptSubmit")
            self.assertIn(f'`{vivo.orden_de_nombrar()} "', dicho["additionalContext"])
            fichero.write_text("Arreglar la suma", encoding="utf-8")
            self.assertEqual(avisar("UserPromptSubmit", prompt="Otra cosa"), "")
            # Al arrancar o compactar sigue con el suyo; con `/clear` es otra conversación y vuelve a hacer falta.
            for origen in ("startup", "resume", "compact"):
                self.assertEqual(avisar("SessionStart", source=origen), "")
                self.assertTrue(fichero.exists())
            self.assertEqual(avisar("SessionStart", source="clear"), "")
            self.assertFalse(fichero.exists())
            self.assertEqual(avisar("SessionStart", source="clear"), "")
            self.assertIn("nombrar.py", avisar("UserPromptSubmit", prompt="Lo siguiente"))

    def test_a_la_que_ya_tiene_nombre_no_se_le_pide(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, avisos = vivo.preparar(Path(tmp), con_nombre=True)
            self.assertEqual(vivo.fichero_de_nombre(avisos).read_bytes(), b"")
            _, avisos = vivo.preparar(Path(tmp))
            self.assertFalse(vivo.fichero_de_nombre(avisos).exists())

    def test_la_orden_de_nombrar_escribe_donde_se_le_dice_y_nunca_estorba(self):
        with tempfile.TemporaryDirectory() as tmp:
            donde = Path(tmp) / "x.nombre"

            def nombrar(resto, **entorno):
                r = subprocess.run(f"{vivo.orden_de_nombrar()} {resto}", shell=True, capture_output=True, env=entorno, timeout=20)
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, b"", b""))

            nombrar('"Añadir la cola"', MANAGENTS_NOMBRE=str(donde), LANG="C.UTF-8")
            self.assertEqual(donde.read_text(encoding="utf-8"), "Añadir la cola")
            nombrar("Sin comillas", MANAGENTS_NOMBRE=str(donde))
            self.assertEqual(donde.read_text(encoding="utf-8"), "Sin comillas")
            for resto, entorno in (("", {"MANAGENTS_NOMBRE": str(donde)}), ('" "', {"MANAGENTS_NOMBRE": str(donde)}), ("a", {}),
                                   ("a", {"MANAGENTS_NOMBRE": f"{tmp}/no/existe"})):
                with self.subTest(resto=resto, entorno=entorno):
                    nombrar(resto, **entorno)
            self.assertEqual(donde.read_text(encoding="utf-8"), "Sin comillas")
            self.assertEqual([uno.name for uno in Path(tmp).iterdir()], ["x.nombre"])

    def test_el_gancho_de_los_ajustes_funciona_de_verdad(self):
        with tempfile.TemporaryDirectory() as tmp:
            ajustes, avisos = vivo.preparar(tmp)
            orden = json.loads(ajustes.read_text(encoding="utf-8"))["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
            aviso = {
                "hook_event_name": "PreToolUse",
                "session_id": SESION,
                "tool_name": "Read",
                "tool_input": {"file_path": "/repo/a.py"},
                "tool_use_id": "t1",
            }
            subprocess.run(orden, shell=True, input=json.dumps(aviso), text=True, check=True, timeout=20)
            (linea,) = avisos.read_text(encoding="utf-8").splitlines()
            self.assertEqual(json.loads(linea)["ruta"], "/repo/a.py")


class Nombres(unittest.TestCase):
    def test_el_modelo_se_dice_como_lo_dice_la_gente(self):
        self.assertEqual(vivo.nombre_de_modelo("claude-opus-5-5"), "Opus 5.5")
        self.assertEqual(vivo.nombre_de_modelo("claude-sonnet-4-5-20250929"), "Sonnet 4.5")
        self.assertEqual(vivo.nombre_de_modelo("claude-fable-5-2[1m]"), "Fable 5.2")
        self.assertEqual(vivo.nombre_de_modelo("claude-3-5-haiku-20241022"), "Haiku 3.5")
        self.assertEqual(vivo.nombre_de_modelo(None), "")

    def test_la_rama_sale_de_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self.assertEqual(vivo.rama_de(repo), "")
            (repo / ".git").mkdir()
            (repo / ".git" / "HEAD").write_text("ref: refs/heads/fase-6-en-vivo\n", encoding="utf-8")
            self.assertEqual(vivo.rama_de(repo), "fase-6-en-vivo")
            (repo / ".git" / "HEAD").write_text("0123456789abcdef0123456789abcdef01234567\n", encoding="utf-8")
            self.assertEqual(vivo.rama_de(repo), "01234567")

    def test_la_rama_de_un_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            principal = Path(tmp) / "repo" / ".git" / "worktrees" / "auto"
            principal.mkdir(parents=True)
            (principal / "HEAD").write_text("ref: refs/heads/worktree-auto\n", encoding="utf-8")
            arbol = Path(tmp) / "arbol"
            arbol.mkdir()
            (arbol / ".git").write_text(f"gitdir: {principal}\n", encoding="utf-8")
            self.assertEqual(vivo.rama_de(arbol), "worktree-auto")


class Archivos(unittest.TestCase):
    def setUp(self):
        self.seguimiento = vivo.Seguimiento("/repo")

    def apuntar(self, *apuntes):
        for apunte in apuntes:
            self.seguimiento.apuntar(apunte)

    def uno(self, ahora=1000):
        (archivo,) = self.seguimiento.archivos(ahora)
        return archivo

    def test_un_archivo_leido(self):
        self.apuntar(antes("Read", "/repo/managents/a.py", "t1", 10), despues("Read", "/repo/managents/a.py", "t1", 10.01))
        self.assertEqual(
            self.uno(),
            {"ruta": "managents/a.py", "estado": "leido", "veces": 1, "ultimo": 10.01, "ahora": False, "accion": "leyendo", "antes": False},
        )

    def test_editado_gana_a_leido_y_cuenta_las_ediciones(self):
        self.apuntar(
            antes("Read", "/repo/a.py", "t1", 10), despues("Read", "/repo/a.py", "t1", 10),
            antes("Edit", "/repo/a.py", "t2", 20), despues("Edit", "/repo/a.py", "t2", 20),
            antes("Edit", "/repo/a.py", "t3", 30), despues("Edit", "/repo/a.py", "t3", 30),
            antes("Read", "/repo/a.py", "t4", 40), despues("Read", "/repo/a.py", "t4", 40),
        )
        archivo = self.uno()
        self.assertEqual((archivo["estado"], archivo["veces"], archivo["ultimo"]), ("editado", 2, 40))

    def test_un_fichero_que_no_existia_queda_como_creado(self):
        self.apuntar(antes("Write", "/repo/nuevo.py", "t1", 10, nuevo=True), despues("Write", "/repo/nuevo.py", "t1", 11))
        self.assertEqual(self.uno()["estado"], "creado")
        self.apuntar(antes("Edit", "/repo/nuevo.py", "t2", 12), despues("Edit", "/repo/nuevo.py", "t2", 12))
        archivo = self.uno()
        self.assertEqual((archivo["estado"], archivo["veces"]), ("creado", 2))

    def test_sobrescribir_uno_que_existia_es_editarlo(self):
        self.apuntar(antes("Write", "/repo/a.py", "t1", 10), despues("Write", "/repo/a.py", "t1", 11))
        self.assertEqual(self.uno()["estado"], "editado")

    def test_mientras_la_herramienta_no_acaba_se_esta_tocando_ahora(self):
        self.apuntar(antes("Write", "/repo/a.py", "t1", 10, nuevo=True))
        archivo = self.uno(ahora=500)
        self.assertEqual((archivo["ahora"], archivo["accion"], archivo["estado"]), (True, "escribiendo", "editado"))
        self.apuntar(despues("Write", "/repo/a.py", "t1", 12))
        self.assertIs(self.uno(ahora=500)["ahora"], False)

    def test_una_lectura_de_milisegundos_sigue_ahora_un_momento(self):
        self.apuntar(antes("Read", "/repo/a.py", "t1", 10), despues("Read", "/repo/a.py", "t1", 10.01))
        self.assertIs(self.uno(ahora=10.5)["ahora"], True)
        self.assertIs(self.uno(ahora=10.01 + vivo.MINIMO_AHORA)["ahora"], False)

    def test_dos_herramientas_a_la_vez_sobre_el_mismo_archivo(self):
        self.apuntar(antes("Read", "/repo/a.py", "t1", 10), antes("Read", "/repo/a.py", "t2", 10))
        self.apuntar(despues("Read", "/repo/a.py", "t1", 11))
        self.assertIs(self.uno(ahora=500)["ahora"], True)
        self.apuntar(despues("Read", "/repo/a.py", "t2", 12))
        archivo = self.uno(ahora=500)
        self.assertEqual((archivo["ahora"], archivo["veces"]), (False, 2))

    def test_lo_que_solo_se_intento_no_cuenta_como_tocado(self):
        self.apuntar(antes("Edit", "/repo/a.py", "t1", 10))
        self.assertEqual(len(self.seguimiento.archivos(500)), 1)
        self.apuntar({"s": "fin", "t": 20, "sesion": SESION})
        self.assertEqual(self.seguimiento.archivos(500), [])

    def test_una_herramienta_que_falla_no_cuenta(self):
        fallo = {**despues("Edit", "/repo/a.py", "t1", 11), "s": "fallo"}
        self.apuntar(antes("Edit", "/repo/a.py", "t1", 10), fallo)
        self.assertEqual(self.seguimiento.archivos(500), [])

    def test_el_fin_del_turno_apaga_lo_que_no_aviso_de_su_final(self):
        self.apuntar(
            antes("Read", "/repo/a.py", "t1", 10), despues("Read", "/repo/a.py", "t1", 10),
            antes("Edit", "/repo/a.py", "t2", 20),
            {"s": "fin", "t": 30, "sesion": SESION},
        )
        archivo = self.uno(ahora=500)
        self.assertEqual((archivo["ahora"], archivo["estado"]), (False, "leido"))

    def test_un_error_tambien_acaba_el_turno(self):
        self.apuntar({"s": "peticion", "t": 5, "sesion": SESION}, skill("bitacora", 7), antes("Edit", "/repo/a.py", "t1", 10))
        self.assertEqual((self.seguimiento.trabajando, len(self.seguimiento.archivos(500))), (True, 1))
        self.apuntar({"s": "cortado", "t": 20, "sesion": SESION, "error": "server_error"})
        self.assertEqual((self.seguimiento.trabajando, self.seguimiento.archivos(500)), (False, []))
        self.assertEqual([s["ahora"] for s in self.seguimiento.skills()], [False])

    def test_primero_lo_que_se_toca_ahora_y_luego_por_ultimo_toque(self):
        self.apuntar(
            antes("Read", "/repo/viejo.py", "t1", 10), despues("Read", "/repo/viejo.py", "t1", 10),
            antes("Read", "/repo/reciente.py", "t2", 50), despues("Read", "/repo/reciente.py", "t2", 50),
            antes("Edit", "/repo/en-marcha.py", "t3", 30),
        )
        self.assertEqual(
            [archivo["ruta"] for archivo in self.seguimiento.archivos(500)], ["en-marcha.py", "reciente.py", "viejo.py"]
        )

    def test_las_rutas_de_fuera_del_proyecto_se_dicen_desde_la_carpeta_personal_o_enteras(self):
        casa = str(Path.home() / "Boveda" / "Inicio.md")
        self.apuntar(
            antes("Read", casa, "t1", 10), despues("Read", casa, "t1", 10),
            antes("Read", "/etc/hosts", "t2", 20), despues("Read", "/etc/hosts", "t2", 20),
        )
        self.assertEqual([archivo["ruta"] for archivo in self.seguimiento.archivos(500)], ["/etc/hosts", "~/Boveda/Inicio.md"])

    def test_las_herramientas_que_no_son_de_ficheros_no_cuentan(self):
        self.apuntar(antes("Glob", "/repo/a.py", "t1", 10), despues("Grep", "/repo/a.py", "t1", 10))
        self.apuntar(antes("Read", None, "t2", 10), antes("Read", "", "t3", 10))
        self.assertEqual(self.seguimiento.archivos(500), [])

    def test_sabe_que_sesion_avisa_y_si_hay_un_turno_en_marcha(self):
        self.assertIsNone(self.seguimiento.sesion)
        self.apuntar({"s": "peticion", "t": 1, "sesion": SESION})
        self.assertEqual((self.seguimiento.sesion, self.seguimiento.trabajando), (SESION, True))
        self.apuntar({"s": "fin", "t": 2, "sesion": "no-es-un-identificador"})
        self.assertEqual((self.seguimiento.sesion, self.seguimiento.trabajando), (SESION, False))

    def test_una_conversacion_nueva_empieza_sin_nada_tocado(self):
        self.apuntar(
            antes("Read", "/repo/a.py", "t1", 10), despues("Read", "/repo/a.py", "t1", 10), skill("bitacora", 11),
            {"s": "inicio", "t": 20, "sesion": OTRA, "origen": "clear"},
        )
        self.assertEqual((self.seguimiento.archivos(500), self.seguimiento.skills()), ([], []))
        self.assertEqual(self.seguimiento.sesion, OTRA)

    def test_reanudar_o_compactar_no_borra_lo_tocado(self):
        self.apuntar(antes("Read", "/repo/a.py", "t1", 10), despues("Read", "/repo/a.py", "t1", 10))
        self.apuntar({"s": "inicio", "t": 20, "sesion": SESION, "origen": "compact"})
        self.assertEqual(len(self.seguimiento.archivos(500)), 1)


class ConOrdenesDeTerminal(unittest.TestCase):
    """Con el gancho de verdad, git de verdad y las órdenes ejecutadas."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fuera = Path(tmp.name).resolve()
        self.repo = self.fuera / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        (self.repo / ".gitignore").write_text("hecho/\n", encoding="utf-8")
        for nombre in ("a.py", "b.py", "c.py"):
            (self.repo / nombre).write_text("x\n", encoding="utf-8")
        self.git("add", ".")
        self.seguimiento = vivo.Seguimiento(self.repo)
        self.cuenta = 0

    def git(self, *argumentos):
        subprocess.run(["git", "-C", str(self.repo), *argumentos], check=True, capture_output=True, timeout=20)

    def avisar(self, suceso, orden, identificador, carpeta=None):
        time.sleep(0.02)  # el reloj de los ficheros va a saltos de unos milisegundos
        aviso = {
            "hook_event_name": suceso, "session_id": SESION, "cwd": str(carpeta or self.repo), "tool_name": "Bash",
            "tool_input": {"command": orden}, "tool_use_id": identificador,
        }
        self.seguimiento.apuntar(gancho.apunte(aviso, time.time()))

    def ejecutar(self, orden, carpeta=None):
        self.cuenta += 1
        self.avisar("PreToolUse", orden, f"b{self.cuenta}", carpeta)
        hecho = subprocess.run(["bash", "-c", orden], cwd=carpeta or self.repo, capture_output=True, timeout=20)
        self.avisar("PostToolUseFailure" if hecho.returncode else "PostToolUse", orden, f"b{self.cuenta}", carpeta)

    def vistos(self):
        return {archivo["ruta"]: (archivo["estado"], archivo["veces"]) for archivo in self.seguimiento.archivos(time.time())}

    def test_uno_que_solo_se_nombra_es_leido(self):
        self.ejecutar("cat a.py")
        self.ejecutar("sed -n 1p a.py")
        self.assertEqual(self.vistos(), {"a.py": ("leido", 2)})

    def test_uno_que_cambia_es_editado_aunque_no_se_nombre(self):
        self.ejecutar("sed -i s/x/y/ a.py; python3 - <<'FIN'\nopen('b.' + 'py', 'w').write('z')\nFIN")
        self.assertEqual(self.vistos(), {"a.py": ("editado", 1), "b.py": ("editado", 1)})

    def test_uno_nuevo_es_creado_se_nombre_o_no(self):
        self.ejecutar("echo x > nuevo.py; python3 -c \"open('otro' + '.py', 'w')\"")
        self.assertEqual(self.vistos(), {"nuevo.py": ("creado", 1), "otro.py": ("creado", 1)})
        self.ejecutar("echo y > nuevo.py")
        self.assertEqual(self.vistos()["nuevo.py"], ("creado", 2))

    def test_cuenta_uno_movido_y_no_el_que_ya_no_esta(self):
        self.ejecutar("mv a.py movido.py")
        self.assertEqual(self.vistos(), {"movido.py": ("creado", 1)})

    def test_lo_que_cambia_entre_dos_ordenes_no_es_de_la_sesion(self):
        self.ejecutar("true")
        time.sleep(0.02)
        (self.repo / "b.py").write_text("de la persona\n", encoding="utf-8")
        (self.repo / "suyo.py").write_text("de la persona\n", encoding="utf-8")
        self.ejecutar("true")
        self.assertEqual(self.vistos(), {})

    def test_uno_de_la_persona_que_luego_cambia_la_sesion_es_editado(self):
        (self.repo / "suyo.py").write_text("de la persona\n", encoding="utf-8")
        self.ejecutar("true")
        self.ejecutar("for f in s*.py; do echo y > $f; done")
        self.assertEqual(self.vistos(), {"suyo.py": ("editado", 1)})

    def test_lo_que_cambia_al_acabar_la_orden_y_antes_de_mirarlo_no_es_suyo(self):
        aviso = {"cwd": str(self.repo), "tool_name": "Bash", "tool_input": {"command": "cat a.py"}, "tool_use_id": "x1"}
        time.sleep(0.02)
        for suceso in ("PreToolUse", "PostToolUse"):
            apunte = gancho.apunte({"hook_event_name": suceso, "session_id": SESION, **aviso}, time.time())
            if suceso == "PostToolUse":
                time.sleep(0.02)
                for nombre in ("a.py", "b.py"):
                    (self.repo / nombre).write_text("de la persona\n", encoding="utf-8")
            self.seguimiento.apuntar(apunte)
        self.assertEqual(self.vistos(), {"a.py": ("leido", 1)})

    def test_lo_que_edita_otra_herramienta_a_la_vez_no_se_cuenta_dos_veces(self):
        ruta = str(self.repo / "a.py")
        self.avisar("PreToolUse", "true", "x1")
        self.seguimiento.apuntar(antes("Edit", ruta, "e1", time.time()))
        time.sleep(0.02)
        (self.repo / "a.py").write_text("y\n", encoding="utf-8")
        time.sleep(0.02)
        self.seguimiento.apuntar(despues("Edit", ruta, "e1", time.time()))
        self.avisar("PostToolUse", "true", "x1")
        self.assertEqual(self.vistos(), {"a.py": ("editado", 1)})

    def test_una_orden_que_falla_tambien_pudo_tocar_algo(self):
        self.ejecutar("echo y > a.py; false")
        self.assertEqual(self.vistos(), {"a.py": ("editado", 1)})

    def test_lo_ignorado_por_git_no_sale_salvo_si_se_nombra(self):
        self.ejecutar("mkdir hecho; for n in 1 2; do echo x > hecho/$n.o; done; echo x > hecho/3.o")
        self.assertEqual(self.vistos(), {"hecho/3.o": ("creado", 1)})

    def test_fuera_del_repositorio_solo_lo_que_se_nombra(self):
        nota, otra = self.fuera / "nota.md", self.fuera / "otra.md"
        nota.write_text("x", encoding="utf-8")
        otra.write_text("x", encoding="utf-8")
        self.ejecutar(f"echo y > {nota}; cat {otra}")
        self.assertEqual(self.vistos(), {str(nota): ("editado", 1), str(otra): ("leido", 1)})

    def test_mira_tambien_el_repositorio_al_que_se_cambia(self):
        otro = self.fuera / "otro"
        subprocess.run(["git", "init", "-q", str(otro)], check=True, timeout=20)
        (otro / "z.py").write_text("x", encoding="utf-8")
        self.ejecutar(f"cd {otro} && for f in *.py; do echo y > $f; done")
        self.assertEqual(self.vistos(), {str(otro / "z.py"): ("editado", 1)})

    def test_un_cambio_en_masa_no_llena_la_lista(self):
        self.ejecutar(f"for n in $(seq {vivo.CAMBIOS_MAXIMOS + 1}); do echo x > m$n; done; echo y > a.py")
        self.assertEqual(self.vistos(), {"a.py": ("editado", 1)})

    def test_dos_ordenes_a_la_vez_no_cuentan_dos_veces_el_mismo_cambio(self):
        self.avisar("PreToolUse", "uno", "x1")
        self.avisar("PreToolUse", "otro", "x2")
        time.sleep(0.02)
        (self.repo / "a.py").write_text("y\n", encoding="utf-8")
        self.avisar("PostToolUse", "uno", "x1")
        self.avisar("PostToolUse", "otro", "x2")
        self.assertEqual(self.vistos(), {"a.py": ("editado", 1)})

    def test_una_orden_sin_su_principio_o_denegada_no_cuenta(self):
        self.avisar("PostToolUse", "cat a.py", "x1")
        self.avisar("PreToolUse", "cat a.py", "x2")
        self.seguimiento.apuntar({"s": "fin", "t": time.time(), "sesion": SESION})
        self.avisar("PostToolUse", "cat a.py", "x2")
        self.assertEqual(self.vistos(), {})

    def test_sin_git_solo_lo_que_se_nombra(self):
        suelta = self.fuera / "suelta"
        suelta.mkdir()
        self.ejecutar("echo x > n.txt; for n in 1 2; do echo x > m$n; done", suelta)
        self.assertEqual(self.vistos(), {str(suelta / "n.txt"): ("creado", 1)})


class Skills(unittest.TestCase):
    def setUp(self):
        self.seguimiento = vivo.Seguimiento("/repo")

    def test_una_skill_usada_con_la_herramienta(self):
        self.seguimiento.apuntar(skill("superpowers:brainstorming", 10, "antes"))
        self.assertEqual(self.seguimiento.skills(), [])
        self.seguimiento.apuntar(skill("superpowers:brainstorming", 10))
        self.assertEqual(
            self.seguimiento.skills(), [{"nombre": "superpowers:brainstorming", "veces": 1, "ultimo": 10, "ahora": True}]
        )

    def test_la_del_turno_es_la_ultima_y_se_apaga_al_acabar(self):
        for apunte in (skill("frontend-design", 10), skill("bitacora", 20), skill("frontend-design", 30)):
            self.seguimiento.apuntar(apunte)
        self.assertEqual(
            [(s["nombre"], s["veces"], s["ahora"]) for s in self.seguimiento.skills()],
            [("frontend-design", 2, True), ("bitacora", 1, False)],
        )
        self.seguimiento.apuntar({"s": "fin", "t": 40, "sesion": SESION})
        self.assertEqual([s["ahora"] for s in self.seguimiento.skills()], [False, False])

    def test_una_orden_con_barra_cuenta_si_es_una_skill_cargada(self):
        self.seguimiento.apuntar({"s": "peticion", "t": 10, "sesion": SESION, "orden": "bitacora"})
        self.seguimiento.apuntar({"s": "peticion", "t": 20, "sesion": SESION, "orden": "clear"})
        self.assertEqual(self.seguimiento.skills(), [])
        self.assertEqual(
            self.seguimiento.skills(["bitacora", "code-review"]),
            [{"nombre": "bitacora", "veces": 1, "ultimo": 10, "ahora": False}],
        )

    def test_la_orden_y_la_herramienta_se_suman(self):
        self.seguimiento.apuntar({"s": "peticion", "t": 10, "sesion": SESION, "orden": "bitacora"})
        self.seguimiento.apuntar(skill("bitacora", 30))
        (usada,) = self.seguimiento.skills(["bitacora"])
        self.assertEqual((usada["veces"], usada["ultimo"]), (2, 30))
        self.assertEqual(len(self.seguimiento.skills(["bitacora"])), 1)  # pedir el resumen no acumula


class LaTranscripcion(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ruta = Path(tmp.name) / f"{SESION}.jsonl"
        self.transcripcion = vivo.Transcripcion(self.ruta)

    def test_sin_fichero_no_se_sabe_nada(self):
        self.transcripcion.leer()
        t = self.transcripcion
        self.assertEqual((t.contexto, t.aumento, t.modelo, t.cargadas), (None, None, "", []))

    def test_el_contexto_es_el_del_ultimo_turno_como_en_la_lista_de_sesiones(self):
        escribir(self.ruta, [PETICION, turno(60_000), RESULTADO, turno(84_200)])
        self.transcripcion.leer()
        self.assertEqual(self.transcripcion.contexto, 84_200)
        self.assertEqual(self.transcripcion.contexto, sesiones.leer_sesion(self.ruta).contexto)
        self.assertEqual((self.transcripcion.modelo, self.transcripcion.rama), ("Opus 5.5", "main"))

    def test_el_aumento_es_lo_que_crece_desde_que_la_persona_escribio(self):
        escribir(self.ruta, [PETICION, turno(60_000), RESULTADO, turno(82_100), PETICION, turno(83_000), RESULTADO, turno(84_200)])
        self.transcripcion.leer()
        self.assertEqual(self.transcripcion.aumento, 2_100)

    def test_en_el_primer_turno_no_hay_aumento_que_decir(self):
        escribir(self.ruta, [PETICION, turno(60_000)])
        self.transcripcion.leer()
        self.assertEqual((self.transcripcion.contexto, self.transcripcion.aumento), (60_000, None))

    def test_si_el_contexto_baja_tras_compactar_no_se_dice_aumento(self):
        escribir(self.ruta, [PETICION, turno(180_000), PETICION, turno(40_000)])
        self.transcripcion.leer()
        self.assertIsNone(self.transcripcion.aumento)

    def test_recien_compactada_dice_lo_que_queda_como_minimo_hasta_la_siguiente_respuesta(self):
        escribir(self.ruta, [PETICION, turno(293_725)])
        self.transcripcion.leer()
        self.assertFalse(self.transcripcion.compactada)
        escribir(self.ruta, [compactada(24_501)], "a")
        self.transcripcion.leer()
        t = self.transcripcion
        self.assertEqual((t.contexto, t.compactada, t.aumento), (24_501, True, None))
        # Lo que va del mínimo a la cifra de verdad no es lo que ha crecido en el turno.
        escribir(self.ruta, [PETICION, turno(68_634)], "a")
        self.transcripcion.leer()
        self.assertEqual((t.contexto, t.compactada, t.aumento), (68_634, False, None))
        escribir(self.ruta, [PETICION, turno(70_000)], "a")
        self.transcripcion.leer()
        self.assertEqual(t.aumento, 1_366)

    def test_si_se_compacta_a_mitad_de_un_turno_no_se_dice_aumento(self):
        escribir(self.ruta, [PETICION, turno(60_000), PETICION, turno(293_725), compactada(24_501), turno(68_634)])
        self.transcripcion.leer()
        self.assertEqual((self.transcripcion.contexto, self.transcripcion.aumento), (68_634, None))

    def test_busca_mas_atras_si_al_final_no_hay_turnos(self):
        # Lo que se vio: tras compactar, solo los adjuntos ya llenaban los últimos 256 KB.
        relleno = {"type": "attachment", "attachment": {"type": "otro", "content": "x" * 4000}}
        for ultimo, esperado in ((compactada(24_501), (24_501, True)), (turno(84_200), (84_200, False))):
            with self.subTest(esperado=esperado):
                escribir(self.ruta, [lista_de_skills(["bitacora"]), *[relleno] * 400, PETICION, turno(60_000), PETICION, ultimo])
                escribir(self.ruta, [relleno] * 100, "a")
                t = vivo.Transcripcion(self.ruta)
                t.leer()
                self.assertEqual((t.contexto, t.compactada, t.cargadas), (*esperado, ["bitacora"]))
                escribir(self.ruta, [PETICION, turno(90_000)], "a")
                t.leer()
                self.assertEqual((t.contexto, t.compactada), (90_000, False))
                self.assertEqual(vivo.sesiones.leer_sesion(self.ruta).contexto, 90_000)

    def test_los_subagentes_no_cuentan(self):
        escribir(self.ruta, [PETICION, turno(60_000), turno(5_000, isSidechain=True)])
        self.transcripcion.leer()
        self.assertEqual(self.transcripcion.contexto, 60_000)

    def test_las_skills_cargadas_salen_de_la_lista_y_de_lo_que_se_anade_despues(self):
        escribir(
            self.ruta,
            [lista_de_skills(["bitacora", "code-review"]), lista_de_skills(["nueva", "bitacora"], inicial=False)],
        )
        self.transcripcion.leer()
        self.assertEqual(self.transcripcion.cargadas, ["bitacora", "code-review", "nueva"])

    def test_una_lista_inicial_nueva_sustituye_a_la_anterior(self):
        escribir(self.ruta, [lista_de_skills(["a", "b", "c"]), lista_de_skills(["a", "d"])])
        self.transcripcion.leer()
        self.assertEqual(self.transcripcion.cargadas, ["a", "d"])

    def test_el_modelo_sale_de_su_aviso_y_cambia_si_la_persona_lo_cambia(self):
        aviso = {"type": "attachment", "attachment": {"type": "model", "identity": {"modelId": "claude-fable-5-2", "marketingName": "Fable 5.2"}}}
        escribir(self.ruta, [aviso])
        self.transcripcion.leer()
        self.assertEqual(self.transcripcion.modelo, "Fable 5.2")
        escribir(self.ruta, [PETICION, turno(60_000)], "a")
        self.transcripcion.leer()
        self.assertEqual(self.transcripcion.modelo, "Opus 5.5")

    def test_un_turno_sin_modelo_de_verdad_no_cambia_el_modelo(self):
        sintetico = turno(60_000)
        sintetico["message"]["model"] = "<synthetic>"
        escribir(self.ruta, [turno(50_000), sintetico])
        self.transcripcion.leer()
        self.assertEqual(self.transcripcion.modelo, "Opus 5.5")

    def test_lee_solo_lo_nuevo_y_espera_a_que_la_linea_este_entera(self):
        escribir(self.ruta, [PETICION, turno(60_000)])
        self.transcripcion.leer()
        with open(self.ruta, "a", encoding="utf-8") as fichero:
            mitad = json.dumps(turno(70_000))
            fichero.write(mitad[:40])
            fichero.flush()
            self.transcripcion.leer()
            self.assertEqual(self.transcripcion.contexto, 60_000)
            fichero.write(mitad[40:] + "\n")
        self.transcripcion.leer()
        self.assertEqual((self.transcripcion.contexto, self.transcripcion.aumento), (70_000, None))

    def test_de_una_transcripcion_enorme_lee_el_principio_y_el_final(self):
        relleno = {"type": "user", "isMeta": True, "message": {"content": "x" * 4000}}
        escribir(self.ruta, [lista_de_skills(["bitacora", "code-review"]), PETICION, turno(999_000)])
        escribir(self.ruta, [relleno] * 400, "a")  # 1,6 MB que no hace falta leer
        escribir(self.ruta, [PETICION, turno(60_000), RESULTADO, turno(84_200)], "a")
        self.assertGreater(self.ruta.stat().st_size, vivo.CABEZA + sesiones.VENTANA)
        self.transcripcion.leer()
        t = self.transcripcion
        self.assertEqual((t.contexto, t.aumento, t.cargadas), (84_200, None, ["bitacora", "code-review"]))
        escribir(self.ruta, [PETICION, turno(90_000)], "a")
        self.transcripcion.leer()
        self.assertEqual((t.contexto, t.aumento), (90_000, 5_800))

    def test_las_lineas_rotas_se_saltan(self):
        self.ruta.write_text("esto no es JSON\n[1, 2]\n" + json.dumps(turno(60_000)) + "\n", encoding="utf-8")
        self.transcripcion.leer()
        self.assertEqual(self.transcripcion.contexto, 60_000)


class SinTranscripcion(unittest.TestCase):
    """OpenCode no deja transcripción de Claude: el contexto y el modelo llegan en los propios avisos."""

    def test_el_uso_trae_contexto_y_modelo_y_el_aumento_cuenta_desde_la_peticion(self):
        seguimiento = vivo.Seguimiento("/p")
        seguimiento.apuntar({"s": "peticion", "t": 1})
        self.assertIsNone(seguimiento.aumento)
        seguimiento.apuntar({"s": "uso", "t": 2, "contexto": 8000, "modelo": "m"})
        seguimiento.apuntar({"s": "fin", "t": 3})
        seguimiento.apuntar({"s": "peticion", "t": 4})
        seguimiento.apuntar({"s": "uso", "t": 5, "contexto": 9500, "modelo": "m"})
        self.assertEqual((seguimiento.contexto, seguimiento.modelo, seguimiento.aumento), (9500, "m", 1500))

    def test_lo_que_crece_el_primer_turno_tras_reanudar_cuenta_desde_lo_que_habia(self):
        seguimiento = vivo.Seguimiento("/p")
        seguimiento.recordar([("Read", "/p/a.py", 5, False)], contexto=8000, modelo="m")
        self.assertEqual((seguimiento.contexto, seguimiento.modelo, seguimiento.aumento), (8000, "m", None))
        seguimiento.apuntar({"s": "peticion", "t": 10})
        seguimiento.apuntar({"s": "uso", "t": 11, "contexto": 9500})
        self.assertEqual(seguimiento.aumento, 1500)

    def test_una_conversacion_nueva_de_opencode_no_arrastra_la_anterior(self):
        # `/new` en su interfaz: el plugin lo apunta como cualquier sesión que nace, con «startup».
        seguimiento = vivo.Seguimiento("/p")
        seguimiento.recordar([("Read", "/p/de-antes.py", 5, False)], contexto=8000, modelo="m")
        seguimiento.apuntar(antes("Edit", "/p/a.py", "1", 10))
        seguimiento.apuntar(despues("Edit", "/p/a.py", "1", 11))
        seguimiento.apuntar({"s": "inicio", "origen": "startup", "sesion": "ses_d73bbef65ffeq3bCG7sgHzEyMd", "t": 20})
        self.assertEqual((seguimiento.archivos(30), seguimiento.contexto), ([], None))
        seguimiento.apuntar({"s": "peticion", "t": 21})
        seguimiento.apuntar({"s": "uso", "t": 22, "contexto": 9000, "modelo": "m"})
        self.assertIsNone(seguimiento.aumento)  # no son 1000 más: es otra conversación

    def test_un_uso_sin_numero_no_borra_lo_sabido(self):
        seguimiento = vivo.Seguimiento("/p")
        seguimiento.apuntar({"s": "uso", "contexto": 800, "modelo": "m"})
        seguimiento.apuntar({"s": "uso", "contexto": 0})
        seguimiento.apuntar({"s": "uso", "contexto": "mucho", "modelo": 3})
        self.assertEqual((seguimiento.contexto, seguimiento.modelo), (800, "m"))

    def test_el_vigia_sin_transcripciones_publica_lo_que_cuentan_los_avisos(self):
        with tempfile.TemporaryDirectory() as carpeta:
            avisos = vivo.preparar_avisos(Path(carpeta))
            escribir(avisos, [{"s": "uso", "t": 1, "contexto": 700, "modelo": "m"}], "a")
            publicados = []
            vigia = vivo.Vigia(lambda i, r: publicados.append(r) or True, reloj=lambda: 10.0, pausa=0)
            vigia.seguir("T", avisos, carpeta, None, aviso=150_000)
        self.assertEqual((publicados[-1]["contexto"], publicados[-1]["modelo"], publicados[-1]["sesion"]), (700, "m", None))
        self.assertIsNone(publicados[-1]["skills"])  # no es «ninguna»: esa herramienta no las cuenta


ESPERA = {"s": "espera", "t": 107}


def permiso(herramienta):
    return {"s": "permiso", "t": 101, "h": herramienta}


class LoOcurrido(unittest.TestCase):
    """De lo que apunta el gancho, lo que merece un aviso de escritorio."""

    def ocurrido(self, *apuntes):
        seguimiento = vivo.Seguimiento("/nada")
        for apunte in apuntes:
            seguimiento.apuntar(apunte)
        sucesos = seguimiento.sucesos()
        self.assertEqual(seguimiento.sucesos(), [])  # cada uno se dice una sola vez
        return sucesos

    def que(self, *apuntes):
        return [suceso["que"] for suceso in self.ocurrido(*apuntes)]

    def para(self, *apuntes):
        return [suceso["para"] for suceso in self.ocurrido({"s": "peticion", "t": 100}, *apuntes)]

    def test_esperar_una_respuesta_dice_para_que_herramienta(self):
        self.assertEqual(self.para(permiso("Bash"), ESPERA), ["Bash"])
        self.assertEqual(self.para({**ESPERA, "h": "Elicitation"}), ["Elicitation"])

    def test_una_que_ya_tuvo_su_permiso_no_se_confunde_con_la_siguiente(self):
        hecha = {**antes("Bash", None, "b", 102), "s": "despues"}
        self.assertEqual(self.para(permiso("Bash"), hecha, permiso("Edit"), ESPERA), ["Edit"])
        self.assertEqual(self.para(permiso("WebFetch"), ESPERA, permiso("Bash"), ESPERA), ["WebFetch", "Bash"])
        self.assertEqual(self.para(permiso("Bash"), {"s": "peticion", "t": 103}, permiso("Edit"), ESPERA), ["Edit"])

    def test_si_no_es_seguro_cual_espera_no_se_dice(self):
        self.assertEqual(self.para(ESPERA), [None])  # una sesión abierta antes de actualizar
        self.assertEqual(self.para(permiso("Bash"), permiso("Edit"), ESPERA), [None])

    def test_un_turno_dice_cuanto_y_los_archivos_que_ha_cambiado(self):
        def editar(ruta, id, momento):
            return antes("Edit", ruta, id, momento), despues("Edit", ruta, id, momento)

        leer = antes("Read", "/c", "3", 130), despues("Read", "/c", "3", 130)
        primero = {"s": "peticion", "t": 100}, *editar("/a", "1", 110), *editar("/a", "2", 120), *editar("/b", "4", 125), *leer
        self.assertEqual(self.ocurrido(*primero, {"s": "fin", "t": 170}), [{"que": "turno", "segundos": 70, "archivos": 2}])
        otro = {"s": "fin", "t": 140}, {"s": "peticion", "t": 200}, *editar("/b", "5", 210), {"s": "fin", "t": 300}
        self.assertEqual(self.ocurrido(*primero, *otro), [{"que": "turno", "segundos": 100, "archivos": 1}])

    def test_un_turno_de_mas_de_un_minuto(self):
        self.assertEqual(self.que({"s": "peticion", "t": 100}, {"s": "fin", "t": 161}), ["turno"])

    def test_uno_de_un_minuto_justo_no(self):
        self.assertEqual(self.ocurrido({"s": "peticion", "t": 100}, {"s": "fin", "t": 160}), [])

    def test_el_minuto_cuenta_desde_que_la_persona_contesta(self):
        pregunta = [{"s": "peticion", "t": 100}, antes("AskUserQuestion", None, "p", 101), {"s": "espera", "t": 107}]
        contesta = {**antes("AskUserQuestion", None, "p", 900), "s": "despues"}
        self.assertEqual(self.que(*pregunta, contesta, {"s": "fin", "t": 905}), ["espera"])
        self.assertEqual(self.que(*pregunta, contesta, {"s": "fin", "t": 961}), ["espera", "turno"])

    def test_el_minuto_cuenta_desde_que_contesta_en_opencode(self):
        # Allí `antes` y `despues` solo salen de las herramientas de ficheros: contestar tiene su apunte.
        pide = [{"s": "peticion", "t": 100}, {**ESPERA, "h": "Bash"}, {"s": "contesta", "t": 900}]
        self.assertEqual(self.que(*pide, {"s": "fin", "t": 905}), ["espera"])
        self.assertEqual(self.que(*pide, {"s": "fin", "t": 961}), ["espera", "turno"])

    def test_lo_que_pasa_sin_haber_esperado_no_reinicia_el_minuto(self):
        self.assertEqual(self.que({"s": "peticion", "t": 100}, antes("Read", "/a", "1", 155), {"s": "fin", "t": 161}), ["turno"])

    def test_un_turno_que_muere_se_dice_siempre_y_por_que(self):
        cortado = {"s": "cortado", "t": 101, "error": "rate_limit"}
        esperado = {"que": "cortado", "error": "rate_limit"}
        self.assertEqual(self.ocurrido({"s": "peticion", "t": 100}, cortado), [esperado])  # aunque no llegue al minuto
        self.assertEqual(self.ocurrido({"s": "peticion", "t": 100}, {**cortado, "t": 900}), [esperado])  # y no además «ha terminado»
        self.assertEqual(self.ocurrido(cortado), [esperado])
        for raro in ({"s": "cortado", "t": 101}, {**cortado, "error": ["x"]}):
            self.assertEqual(self.ocurrido(raro), [{"que": "cortado", "error": None}])

    def test_tras_un_error_el_minuto_vuelve_a_empezar(self):
        muere = {"s": "peticion", "t": 100}, {"s": "cortado", "t": 110, "error": "server_error"}
        self.assertEqual(self.que(*muere, {"s": "peticion", "t": 500}, {"s": "fin", "t": 510}), ["cortado"])
        self.assertEqual(self.que(*muere, {"s": "peticion", "t": 500}, {"s": "fin", "t": 570}), ["cortado", "turno"])

    def test_un_permiso_pedido_antes_del_error_no_se_confunde_con_el_siguiente(self):
        self.assertEqual(
            self.ocurrido(permiso("Bash"), {"s": "cortado", "t": 103, "error": "unknown"}, permiso("Edit"), ESPERA)[-1],
            {"que": "espera", "para": "Edit"},
        )

    def test_un_fin_sin_peticion_no_se_sabe_cuanto_duro(self):
        self.assertEqual(self.ocurrido({"s": "fin", "t": 5000}), [])
        self.assertEqual(self.ocurrido({"s": "peticion", "t": 1}, {"s": "inicio", "t": 2}, {"s": "fin", "t": 5000}), [])
        self.assertEqual(self.ocurrido({"s": "peticion", "t": 1}, {"s": "fin", "t": 2}, {"s": "fin", "t": 5000}), [])


class ElVigia(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        raiz = Path(tmp.name)
        self.repo = raiz / "repo"
        self.repo.mkdir()
        self.transcripciones = raiz / "transcripciones"
        self.transcripciones.mkdir()
        self.ajustes, self.avisos = vivo.preparar(raiz / "cache")
        self.publicados = []
        self.abiertas = {"T1"}
        self.ahora = 1000.0
        self.vigia = vivo.Vigia(self.publicar, reloj=lambda: self.ahora, pausa=0)  # sin hilo: los pasos, a mano

    def publicar(self, identificador, resumen):
        if identificador not in self.abiertas:
            return False
        self.publicados.append((identificador, resumen))
        return True

    def seguir(self, sesion=SESION):
        self.vigia.seguir("T1", self.avisos, self.repo, self.transcripciones, ajustes=self.ajustes, sesion=sesion, aviso=150_000)

    def avisar(self, *apuntes):
        escribir(self.avisos, apuntes, "a")

    def test_dice_el_nombre_que_se_pone_la_sesion_una_vez_por_cambio(self):
        dichos = []

        def nombrar(*que):
            dichos.append(que)
            self.assertTrue(self.publicados)  # antes, a qué conversación ha pasado
            if que[1] == "Falla":
                raise RuntimeError("no se pudo")

        self.vigia = vivo.Vigia(self.publicar, reloj=lambda: self.ahora, pausa=0, nombrar=nombrar)
        self.seguir()
        fichero = self.avisos.with_suffix(".nombre")
        fichero.touch()  # abierta con nombre: no hay ninguno que decir
        self.vigia.paso()
        self.assertEqual(dichos, [])
        entorno = {**os.environ, "MANAGENTS_NOMBRE": str(fichero)}
        for nombre in ("Uno", "Uno", "Falla", "Dos"):
            subprocess.run([sys.executable, "-I", "-S", vivo.NOMBRAR, nombre], env=entorno, check=True, timeout=20)
            with mock.patch("sys.stderr"):
                self.vigia.paso()
                self.vigia.paso()
        self.assertEqual(dichos, [("T1", "Uno"), ("T1", "Uno"), ("T1", "Falla"), ("T1", "Dos")])
        self.vigia.soltar("T1")
        self.assertFalse(fichero.exists())

    def test_ponerse_nombre_no_cuenta_como_un_archivo_tocado(self):
        self.seguir()
        rutas = [str(vivo.NOMBRAR), str(self.repo / "a.py")]
        (self.repo / "a.py").write_text("a", encoding="utf-8")
        for suceso, t in (("antes", 1), ("despues", 2)):
            self.avisar({"s": suceso, "t": t, "h": "Bash", "id": "t1", "carpetas": [str(self.repo)], "rutas": rutas})
        self.vigia.paso()
        archivos = self.publicados[-1][1]["archivos"]
        self.assertEqual([archivo["ruta"] for archivo in archivos["lista"]], ["a.py"], archivos)

    def test_dice_lo_que_ha_ocurrido_y_de_que_terminal(self):
        avisados = []
        self.vigia = vivo.Vigia(self.publicar, reloj=lambda: self.ahora, pausa=0, avisar=lambda *que: avisados.append(que))
        self.seguir()
        self.avisar({"s": "peticion", "t": 1}, {"s": "espera", "t": 7})
        self.vigia.paso()
        self.vigia.paso()
        self.assertEqual(avisados, [("T1", {"que": "espera", "para": None})])

    def test_que_no_se_pueda_avisar_no_estorba_a_lo_que_se_ve(self):
        def roto(*que):
            raise RuntimeError("sin escritorio")

        self.vigia = vivo.Vigia(self.publicar, reloj=lambda: self.ahora, pausa=0, avisar=roto)
        self.seguir()
        self.avisar({"s": "peticion", "t": 1}, {"s": "espera", "t": 7})
        with mock.patch("traceback.print_exc") as dicho:
            self.vigia.paso()
        dicho.assert_called_once()
        self.assertTrue(self.publicados[-1][1]["trabajando"])

    def test_al_empezar_a_seguir_publica_la_primera_foto(self):
        self.seguir()
        ((identificador, resumen),) = self.publicados
        self.assertEqual(identificador, "T1")
        self.assertEqual(
            resumen,
            {
                "sesion": SESION,
                "contexto": None,
                "compactada": False,
                "aumento": None,
                "aviso": 150_000,
                "modelo": "",
                "rama": "",
                "trabajando": False,
                "skills": {"cargadas": 0, "usadas": [], "otras": []},
                "archivos": {"editados": 0, "leidos": 0, "lista": []},
            },
        )

    def test_una_sesion_reanudada_trae_su_contexto_desde_el_principio(self):
        escribir(self.transcripciones / f"{SESION}.jsonl", [lista_de_skills(["bitacora"]), PETICION, turno(84_200)])
        (self.repo / ".git").mkdir()
        (self.repo / ".git" / "HEAD").write_text("ref: refs/heads/fase-6\n", encoding="utf-8")
        self.seguir()
        resumen = self.publicados[0][1]
        self.assertEqual((resumen["contexto"], resumen["modelo"], resumen["rama"]), (84_200, "Opus 5.5", "fase-6"))
        self.assertEqual(resumen["skills"], {"cargadas": 1, "usadas": [], "otras": ["bitacora"]})

    def reanudar(self, *entradas):
        escribir(self.transcripciones / f"{SESION}.jsonl", entradas)
        self.seguir()

    def archivos(self):
        """Lo publicado de cada archivo: estado, veces y si es de antes de reanudar."""
        self.vigia.paso()
        lista = self.publicados[-1][1]["archivos"]["lista"]
        return [(archivo["ruta"], archivo["estado"], archivo["veces"], archivo["antes"]) for archivo in lista]

    def test_una_sesion_reanudada_trae_los_archivos_de_antes(self):
        self.ahora = 1798384270.0
        self.reanudar(
            PETICION,
            pide("Read", f"{self.repo}/a.py", "t1", "2026-12-26T22:00:00.000Z"),
            contesta("t1"),
            pide("Read", f"{self.repo}/a.py", "t2", "2026-12-26T22:10:00.000Z"),
            pide("Edit", f"{self.repo}/b.py", "t3", "2026-12-26T22:20:00.000Z"),
            contesta("t3"),
            contesta("t2"),
            pide("Write", f"{self.repo}/c.py", "t4", "2026-12-26T22:30:00.000Z"),
            contesta("t4", tipo="create"),
            pide("NotebookEdit", f"{self.repo}/d.ipynb", "t5", "2026-12-26T22:40:00.000Z", clave="notebook_path"),
            contesta("t5"),
        )
        self.assertEqual(
            self.archivos(),
            [("d.ipynb", "editado", 1, True), ("c.py", "creado", 1, True), ("b.py", "editado", 1, True), ("a.py", "leido", 2, True)],
        )
        cuentas = self.publicados[0][1]["archivos"]
        self.assertEqual((cuentas["editados"], cuentas["leidos"]), (3, 1))
        self.assertEqual(cuentas["lista"][0]["ultimo"], 1798324800.0)  # 2026-12-26T22:40Z
        self.assertFalse(any(archivo["ahora"] for archivo in cuentas["lista"]))

    def test_de_antes_no_cuenta_lo_que_fallo_ni_lo_que_no_acabo_ni_lo_de_un_subagente(self):
        self.reanudar(
            pide("Read", f"{self.repo}/no-esta.py", "t1"),
            contesta("t1", fallo=True),
            pide("Edit", f"{self.repo}/cortada.py", "t2"),
            pide("Read", f"{self.repo}/del-subagente.py", "t3", isSidechain=True),
            contesta("t3"),
            pide("Bash", f"{self.repo}/orden.py", "t4"),
            contesta("t4"),
            pide("Read", 7, "t5"),
            contesta("t5"),
            pide("Read", f"{self.repo}/sin-hora.py", "t6", momento="ayer"),
            contesta("t6"),
            {"type": "assistant", "message": "\"tool_use\" \"Read\""},
            pide("Read", f"{self.repo}/bien.py", "t7"),
            contesta("t7"),
        )
        self.assertEqual(self.archivos(), [("bien.py", "leido", 1, True)])

    def test_uno_de_antes_que_se_vuelve_a_tocar_ya_no_es_de_antes(self):
        self.reanudar(
            pide("Edit", f"{self.repo}/a.py", "t1"), contesta("t1"), pide("Read", f"{self.repo}/b.py", "t2"), contesta("t2")
        )
        ahora = self.ahora = 1798384270.0
        self.avisar(antes("Read", f"{self.repo}/a.py", "n1", ahora), despues("Read", f"{self.repo}/a.py", "n1", ahora))
        self.assertEqual(self.archivos(), [("a.py", "editado", 1, False), ("b.py", "leido", 1, True)])

    def test_lo_de_antes_no_cuenta_en_el_aviso_de_un_turno(self):
        avisados = []
        self.vigia = vivo.Vigia(self.publicar, reloj=lambda: self.ahora, pausa=0, avisar=lambda *que: avisados.append(que[1]))
        self.reanudar(pide("Edit", f"{self.repo}/a.py", "t1"), contesta("t1"))
        self.avisar({"s": "peticion", "t": 1798384270.0}, {"s": "fin", "t": 1798384370.0})
        self.vigia.paso()
        self.assertEqual(avisados, [{"que": "turno", "segundos": 100.0, "archivos": 0}])

    def test_tras_un_clear_no_queda_nada_de_antes(self):
        self.reanudar(pide("Read", f"{self.repo}/a.py", "t1"), contesta("t1"))
        self.assertEqual(len(self.archivos()), 1)
        self.avisar({"s": "inicio", "t": 5, "sesion": OTRA, "origen": "clear"})
        self.assertEqual(self.archivos(), [])

    def test_recien_compactada_se_publica_como_tal(self):
        self.reanudar(PETICION, turno(293_725), compactada(24_501))
        resumen = self.publicados[0][1]
        self.assertEqual((resumen["contexto"], resumen["compactada"]), (24_501, True))

    def test_sin_cambios_no_publica_y_con_un_aviso_si(self):
        self.seguir()
        self.vigia.paso()
        self.assertEqual(len(self.publicados), 1)
        self.avisar(antes("Edit", str(self.repo / "managents" / "vivo.py"), "t1", 999.9))
        self.vigia.paso()
        self.assertEqual(len(self.publicados), 2)
        archivos = self.publicados[-1][1]["archivos"]
        self.assertEqual((archivos["editados"], archivos["leidos"]), (1, 0))
        self.assertEqual(
            archivos["lista"],
            [{"ruta": "managents/vivo.py", "estado": "editado", "veces": 0, "ultimo": 999.9, "ahora": True, "accion": "editando", "antes": False}],
        )
        self.assertIs(self.publicados[-1][1]["trabajando"], True)

    def test_cuando_deja_de_tocarse_vuelve_a_publicar(self):
        ruta = str(self.repo / "a.py")
        self.seguir()
        self.avisar(antes("Read", ruta, "t1", 999.9), despues("Read", ruta, "t1", 999.95))
        self.vigia.paso()
        self.assertIs(self.publicados[-1][1]["archivos"]["lista"][0]["ahora"], True)
        self.ahora += vivo.MINIMO_AHORA
        self.vigia.paso()
        self.assertIs(self.publicados[-1][1]["archivos"]["lista"][0]["ahora"], False)
        self.assertEqual(len(self.publicados), 3)

    def test_las_skills_usadas_salen_de_las_cargadas(self):
        escribir(self.transcripciones / f"{SESION}.jsonl", [lista_de_skills(["bitacora", "code-review", "simplify"])])
        self.seguir()
        self.avisar(skill("code-review", 990), {"s": "peticion", "t": 995, "sesion": SESION, "orden": "bitacora"})
        self.vigia.paso()
        skills = self.publicados[-1][1]["skills"]
        self.assertEqual(skills["cargadas"], 3)
        self.assertEqual([usada["nombre"] for usada in skills["usadas"]], ["code-review", "bitacora"])
        self.assertEqual(skills["otras"], ["simplify"])

    def test_solo_se_ensenan_unas_cuantas_de_las_que_no_se_han_usado(self):
        nombres = [f"skill-{numero}" for numero in range(40)]
        escribir(self.transcripciones / f"{SESION}.jsonl", [lista_de_skills(nombres)])
        self.seguir()
        skills = self.publicados[-1][1]["skills"]
        self.assertEqual((skills["cargadas"], skills["otras"]), (40, nombres[: vivo.SKILLS_SIN_USAR]))

    def test_la_lista_de_archivos_tiene_tope_pero_las_cuentas_no(self):
        self.seguir()
        self.avisar(*[paso for n in range(80) for paso in (antes("Read", f"/x/{n}.py", f"t{n}", n), despues("Read", f"/x/{n}.py", f"t{n}", n))])
        self.vigia.paso()
        archivos = self.publicados[-1][1]["archivos"]
        self.assertEqual((archivos["leidos"], len(archivos["lista"])), (80, vivo.ARCHIVOS_A_LA_VISTA))

    def test_una_sesion_sin_identificador_lo_aprende_de_sus_avisos(self):
        escribir(self.transcripciones / f"{OTRA}.jsonl", [PETICION, turno(61_000)])
        self.seguir(sesion=None)
        self.assertIsNone(self.publicados[-1][1]["contexto"])
        self.avisar({"s": "inicio", "t": 999, "sesion": OTRA, "origen": "startup"})
        self.vigia.paso()
        self.assertEqual((self.publicados[-1][1]["sesion"], self.publicados[-1][1]["contexto"]), (OTRA, 61_000))

    def test_tras_borrar_la_conversacion_sigue_a_la_sesion_nueva(self):
        escribir(self.transcripciones / f"{SESION}.jsonl", [PETICION, turno(120_000)])
        self.seguir()
        self.assertEqual(self.publicados[-1][1]["contexto"], 120_000)
        self.avisar({"s": "inicio", "t": 999, "sesion": OTRA, "origen": "clear"})
        self.vigia.paso()
        self.assertEqual((self.publicados[-1][1]["sesion"], self.publicados[-1][1]["contexto"]), (OTRA, None))

    def test_un_aviso_a_medio_escribir_espera_al_paso_siguiente(self):
        self.seguir()
        linea = json.dumps(antes("Read", "/x/a.py", "t1", 999))
        with open(self.avisos, "a", encoding="utf-8") as fichero:
            fichero.write(linea[:30])
            fichero.flush()
            self.vigia.paso()
            self.assertEqual(len(self.publicados), 1)
            fichero.write(linea[30:] + "\nbasura que no es JSON\n")
        self.vigia.paso()
        self.assertEqual(self.publicados[-1][1]["archivos"]["lista"][0]["ruta"], "/x/a.py")

    def test_soltar_deja_de_seguir_y_borra_sus_ficheros(self):
        self.seguir()
        self.vigia.soltar("T1")
        self.vigia.soltar("T1")  # dos veces no pasa nada
        self.assertFalse(self.ajustes.exists() or self.avisos.exists())
        self.vigia.paso()
        self.assertEqual(len(self.publicados), 1)

    def test_si_la_terminal_ya_no_esta_se_deja_de_seguir(self):
        self.seguir()
        self.abiertas.clear()
        self.avisar(antes("Read", "/x/a.py", "t1", 999))
        self.vigia.paso()
        self.assertFalse(self.avisos.exists())
        self.assertEqual(len(self.publicados), 1)

    def test_parar_borra_los_ficheros_de_todas(self):
        self.seguir()
        self.vigia.parar()
        self.assertFalse(self.ajustes.exists() or self.avisos.exists())


class ElHilo(unittest.TestCase):
    def test_el_vigia_mira_solo_cada_poco(self):
        with tempfile.TemporaryDirectory() as tmp:
            ajustes, avisos = vivo.preparar(Path(tmp) / "cache")
            publicados = []
            vigia = vivo.Vigia(lambda identificador, resumen: publicados.append(resumen) or True, pausa=0.01)
            self.addCleanup(vigia.parar)
            vigia.seguir("T1", avisos, tmp, tmp, ajustes=ajustes)
            escribir(avisos, [antes("Edit", f"{tmp}/a.py", "t1", 1)], "a")
            for _ in range(300):
                if len(publicados) > 1:
                    break
                time.sleep(0.01)
            self.assertEqual(publicados[-1]["archivos"]["lista"][0]["ruta"], "a.py")


if __name__ == "__main__":
    unittest.main()
