"""El agente autónomo con OpenCode: su unidad de systemd, su worktree, su estado y lo que hizo.

No se llama a `opencode`, `git` ni `systemctl`: responde `Maquina`. La base de OpenCode sí es una
SQLite de verdad, con las tablas de la 1.19.6."""

import contextlib
import json
import os
import pwd
import shlex
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from managents import agentes, boveda, config, informe, servicios, servidor, vivo
from managents.herramientas import FalloDeHerramienta
from managents.herramientas import opencode_agentes as oa
from managents.herramientas.opencode import OpenCode
from tests.test_opencode import ESQUEMA_1_19_6, PARTES, crear_base
from tests.test_servicios import Maquina
from tests.test_servidor import ID, TAREAS, ConServidor

FICHA = "---\nproyecto: Demo\nresumen: De qué va\nruta: {ruta}\n---\n\n# Demo\n\nUna cosa de prueba.\n"
TEXTO = "Añadir prueba de la cola #auto → `tests/test_cola.py`"
NOMBRE = "auto-anadir-prueba-de-la-cola-85f9c9"
RAMA = f"worktree-{NOMBRE}"
MODELO = "opencode/deepseek-v4.1-flash-free"
BASE = "44d3187e93e673e2817f93b8e1de8b522d391d31"
SES = "ses_d66909c62ffe7J3FB9M69eZzGQ"
DESDE = 1797870000.0  # 2026-12-21T16:20:00Z
def sin_permiso(ruta):
    ruta.chmod(0)


# Cómo se estropea un `agente.json` y lo que se dice de él.
ESTROPICIOS = {
    "sin permiso": (sin_permiso, "Permission denied"),
    "cortado a medias": (lambda ruta: ruta.write_bytes(ruta.read_bytes()[:40]), "está roto"),
    "vacío": (lambda ruta: ruta.write_bytes(b""), "está roto"),
    "en otra codificación": (lambda ruta: ruta.write_bytes(ruta.read_bytes().decode("unicode_escape").encode("utf-16")), "está roto"),
    "no es un objeto": (lambda ruta: ruta.write_text("[]"), "no son los suyos"),
    "de otro agente": (lambda ruta: ruta.write_text(ruta.read_text().replace("0a1b2c3d", "ffffffff")), "no son los suyos"),
    "sin proyecto": (lambda ruta: ruta.write_text('{"id": "0a1b2c3d"}'), "no son los suyos"),
}
FIN_ROTO = "success exited 0\n".encode("utf-16")  # un `fin` que no es lo que escribe systemd, ni UTF-8
NO_ES_ROOT = unittest.skipIf(os.geteuid() == 0, "root lee también lo que no tiene permiso")


def poner_partes(datos, partes):
    """`partes`: (mensaje, papel, creada_ms, actualizada_ms, data) de la sesión SES."""
    with contextlib.closing(sqlite3.connect(Path(datos) / "opencode.db")) as base, base:
        for numero, (mensaje, papel, creada, actualizada, data) in enumerate(partes):
            base.execute(
                "INSERT OR IGNORE INTO message (id, session_id, time_created, time_updated, data) VALUES (?, ?, ?, ?, ?)",
                (mensaje, SES, creada, creada, json.dumps({"role": papel})),
            )
            base.execute(
                "INSERT INTO part (id, message_id, session_id, time_created, time_updated, data) VALUES (?, ?, ?, ?, ?, ?)",
                (f"prt_{numero:03d}", mensaje, SES, creada, actualizada, json.dumps(data)),
            )


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.raiz = raiz = Path(tmp.name)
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
            datos=raiz / "datos", tope_agente=20,
        )
        self.proyecto = config.Proyecto("Demo", self.repo, self.notas, {}, True)
        (self.tarea,) = boveda.leer_tareas(boveda.leer(self.notas / "Tareas.md"))
        self.worktree = self.repo / ".claude" / "worktrees" / NOMBRE
        self.datos_opencode = raiz / "opencode"
        self.carpeta = raiz / "datos" / "opencode-agentes"
        self.maquina = Maquina()
        self.maquina.responder(["git", "-C", str(self.repo), "rev-parse", "HEAD"], servicios.Resultado(0, BASE + "\n", ""))
        self.maquina.responder(["git", "-C", str(self.repo), "symbolic-ref"], servicios.Resultado(0, "main\n", ""))
        self.git_comun = self.repo / ".git"
        self.maquina.responder(
            ["git", "-C", str(self.repo), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            servicios.Resultado(0, f"{self.git_comun}\n", ""),
        )
        self.esperas = []
        self.ids = ["0a1b2c3d"]
        self.agentes = oa.AgentesDeOpenCode(
            self.carpeta, opencode="opencode", datos=self.datos_opencode, ejecutar=self.maquina.ejecutar,
            entorno={"HOME": "/home/x", "XDG_DATA_HOME": "/home/x/.local/share", "OTRA": "no"}, camino="/usr/bin",
            ahora=lambda: datetime(2026, 12, 21, 17, 20), reloj=lambda: DESDE, dormir=self.esperas.append,
            nuevo_id=lambda: self.ids.pop(0) if len(self.ids) > 1 else self.ids[0], buscar=self.maquina.buscar,
        )

    def lanzar(self):
        return self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea, MODELO)

    def apuntado(self, identificador="0a1b2c3d", **cambios):
        """Un agente ya lanzado, como lo deja `lanzar`."""
        apunte = {
            "id": identificador, "proyecto": "Demo", "ruta": str(self.repo), "worktree": str(self.worktree), "rama": RAMA,
            "base": BASE, "rama_original": "main", "nombre": f"auto · Demo · Añadir prueba de la cola",
            "tarea": "Añadir prueba de la cola", "modelo": MODELO, "tope": 20, "desde": DESDE, **cambios,
        }
        suya = self.carpeta / identificador
        suya.mkdir(parents=True, exist_ok=True)
        (suya / "agente.json").write_text(json.dumps(apunte), encoding="utf-8")
        return suya

    def acabo(self, identificador, texto, cuando=DESDE + 600):
        fin = self.carpeta / identificador / "fin"
        fin.write_bytes(texto if isinstance(texto, bytes) else texto.encode())
        os.utime(fin, (cuando, cuando))

    def activos(self, *estados):
        self.maquina.responder(["systemctl", "--user", "is-active"], servicios.Resultado(3, "".join(f"{e}\n" for e in estados), ""))

    def lanzadas(self, *principio):
        return [paso["orden"] for paso in self.maquina.lanzadas(list(principio))]


class Lanzar(Base):
    def test_crea_su_worktree_con_su_rama_desde_lo_que_hay_ahora(self):
        self.lanzar()
        self.assertEqual(
            self.lanzadas("git", "-C", str(self.repo), "worktree"),
            [["git", "-C", str(self.repo), "worktree", "add", "-b", RAMA, str(self.worktree), "HEAD"]],
        )

    def test_es_una_unidad_de_systemd_con_su_tope_que_ejecuta_opencode_sin_nadie_delante(self):
        self.lanzar()
        (orden,) = self.lanzadas("systemd-run")
        suya = self.carpeta / "0a1b2c3d"
        self.assertEqual(orden[:7], ["systemd-run", "--user", "--quiet", "--collect", "--unit=managents-opencode-0a1b2c3d",
                                     "--description=ManAgents · agente 0a1b2c3d de OpenCode", f"--working-directory={self.worktree}"])
        for propiedad in ("RuntimeMaxSec=1200", "TimeoutStopSec=5", f"StandardOutput=file:{suya / 'sucesos.jsonl'}",
                          f"StandardError=file:{suya / 'errores.txt'}"):
            self.assertIn(propiedad, orden)
        self.assertIn(f"--setenv=MANAGENTS_FIN={suya / 'fin'}", orden)
        fin = orden.index("--")
        self.assertEqual(
            orden[fin + 1 : -1],
            ["/bin/sh", "-c", oa.CON_REINTENTO, "sh", "opencode", "run", "--auto", "--format", "json", "--title", "auto · Demo · Añadir prueba de la cola",
             "--dir", str(self.worktree), "-m", MODELO],
        )
        self.assertEqual(orden[-1], agentes.encargo(self.proyecto, self.tarea))

    def test_un_detalle_debajo_de_la_tarea_no_cambia_su_nombre_ni_su_rama_y_va_en_las_instrucciones(self):
        (self.tarea,) = boveda.leer_tareas("- [ ] Arreglar la cola #auto\n  Falla solo a veces.\n  - nota de debajo\n")
        self.lanzar()
        ((*_, rama, worktree, _),) = self.lanzadas("git", "-C", str(self.repo), "worktree")
        self.assertEqual((rama, Path(worktree).name), ("worktree-auto-arreglar-la-cola-925ea3", "auto-arreglar-la-cola-925ea3"))
        apunte = json.loads((self.carpeta / "0a1b2c3d" / "agente.json").read_text(encoding="utf-8"))
        self.assertEqual((apunte["nombre"], apunte["tarea"]), ("auto · Demo · Arreglar la cola", "Arreglar la cola"))
        self.assertIn("- nota de debajo\n", (self.carpeta / "0a1b2c3d" / "instrucciones.md").read_text(encoding="utf-8"))

    def test_systemd_no_cambia_las_variables_de_lo_que_se_le_encarga(self):
        """systemd pone en `${VAR}` y `$VAR` su valor, o nada, y lee `$$` como un `$`: cada `$` va doble, menos en
        el guion, que ya cuenta con ello."""
        orden = oa.orden_de_lanzamiento(
            "0a1b2c3d", self.carpeta / "0a1b2c3d", "/w/$W", "/o/${O}", "m/$M", "$N", "usa ${HOME} y $$ al 5 %", 20, {}, {}, [],
            self.raiz / "datos" / "agentes" / "a.jsonl",
        )
        self.assertEqual(
            orden[orden.index("--") + 1 :],
            ["/bin/sh", "-c", oa.CON_REINTENTO, "sh", "/o/$${O}", "run", "--auto", "--format", "json", "--title", "$$N",
             "--dir", "/w/$$W", "-m", "m/$$M", "usa $${HOME} y $$$$ al 5 %"],
        )
        self.assertIn("--working-directory=/w/$W", orden)  # ahí systemd no cambia nada

    def arrancar(self, *intentos):
        """Ejecuta el guion de la unidad con un `opencode` que en cada intento hace lo que se le diga: (sucesos, error,
        código). Devuelve el código y cuántas veces lo intentó."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for numero, (sucesos, error, codigo) in enumerate(intentos):
                (tmp / f"{numero}.sh").write_text(f"printf %s {shlex.quote(sucesos)}\nprintf %s {shlex.quote(error)} >&2\nexit {codigo}\n")
            falso = tmp / "opencode"
            falso.write_text(f'#!/bin/sh\n[ "$1 $2" = \'run di «hola $HOME»\' ] || exit 99\nn=$(cat {tmp}/n 2>/dev/null || echo 0)\necho $((n+1)) > {tmp}/n\n. {tmp}/$n.sh\n')
            (tmp / "sleep").write_text("#!/bin/sh\n")  # sin esperas
            falso.chmod(0o755)
            (tmp / "sleep").chmod(0o755)
            with open(tmp / "sucesos.jsonl", "w") as salida, open(tmp / "errores.txt", "w") as errores:
                resultado = subprocess.run(
                    ["/bin/sh", "-c", oa.CON_REINTENTO.replace("$$", "$"), "sh", str(falso), "run", "di «hola $HOME»"],
                    stdout=salida, stderr=errores, timeout=20,
                    env={"PATH": f"{tmp}:/usr/bin:/bin", "MANAGENTS_FIN": str(tmp / "fin")},
                )
            return resultado.returncode, int((tmp / "n").read_text())

    BLOQUEADA = ("", "Error: Unexpected error\n\ndatabase is locked\n", 1)

    def test_si_la_base_de_opencode_estaba_bloqueada_al_arrancar_lo_vuelve_a_intentar(self):
        self.assertEqual(self.arrancar(self.BLOQUEADA, self.BLOQUEADA, ("{}\n", "", 0)), (0, 3))
        self.assertEqual(self.arrancar(*[self.BLOQUEADA] * 9), (1, 6))  # y no sin fin

    def test_solo_reintenta_ese_fallo_y_si_no_llego_a_empezar(self):
        self.assertEqual(self.arrancar(("{}\n", "", 0)), (0, 1))
        self.assertEqual(self.arrancar(("", "Error: Model not found\n", 1)), (1, 1))
        self.assertEqual(self.arrancar(("{}\n", "database is locked\n", 1)), (1, 1))  # a medias: repetiría lo hecho
        self.assertEqual(self.arrancar(self.BLOQUEADA, ("", "Error: Model not found\n", 7)), (7, 2))
        self.assertEqual(self.arrancar(("", "database is locked\n", 0)), (0, 1))

    def test_al_pararse_systemd_apunta_como_acabo_en_su_carpeta(self):
        self.lanzar()
        (orden,) = self.lanzadas("systemd-run")
        (al_parar,) = [o.split("=", 1)[1] for o in orden if o.startswith("ExecStopPost=")]
        self.assertNotIn("$", al_parar)  # systemd los dobla al guardar la unidad: tras un `daemon-reload` no valdrían
        fin = self.raiz / "con espacio y $X" / "fin"
        fin.parent.mkdir()
        entorno = {"PATH": os.environ["PATH"], "MANAGENTS_FIN": str(fin), "SERVICE_RESULT": "exit-code", "EXIT_CODE": "exited", "EXIT_STATUS": "7"}
        subprocess.run(shlex.split(al_parar), env=entorno, check=True, timeout=20)
        self.assertEqual(fin.read_text(encoding="utf-8"), "exit-code exited 7\n")

    def test_lleva_el_entorno_que_necesita_opencode_y_nada_mas(self):
        self.lanzar()
        (orden,) = self.lanzadas("systemd-run")
        variables = [o.split("=", 2)[1] for o in orden if o.startswith("--setenv=")]
        self.assertEqual(variables, ["MANAGENTS_FIN", "MANAGENTS_CASA", "MANAGENTS_NOMBRE", "PATH", "HOME", "XDG_DATA_HOME", "OPENCODE_CONFIG_CONTENT"])
        self.assertIn("--setenv=PATH=/usr/bin", orden)
        self.assertIn("--setenv=HOME=/home/x", orden)

    def test_sus_instrucciones_las_skills_de_la_boveda_y_sus_permisos(self):
        self.lanzar()
        (orden,) = self.lanzadas("systemd-run")
        (contenido,) = [o.split("=", 2)[2] for o in orden if o.startswith("--setenv=OPENCODE_CONFIG_CONTENT=")]
        conf = json.loads(contenido)
        (fichero,) = conf["instructions"]
        texto = Path(fichero).read_text(encoding="utf-8")
        self.assertIn("## Agente autónomo", texto)
        self.assertIn(f"en la rama `{RAMA}`", texto)
        self.assertIn("Tienes 20 minutos", texto)
        self.assertEqual(conf["skills"], [str(self.raiz / "Boveda" / "Agente" / "Skills")])
        bash = conf["permission"]["bash"]
        self.assertEqual(list(bash)[0], "*")  # la última regla que encaja manda: las negadas van después
        self.assertEqual({p: a for p, a in bash.items() if a == "deny"}, dict.fromkeys(oa.NEGADAS, "deny"))
        self.assertEqual(
            conf["permission"]["external_directory"],
            {"*": "deny", f"{self.raiz / 'Boveda'}/*": "allow", f"{self.raiz / 'datos' / 'agentes'}/*": "allow", "/tmp/*": "allow"},
        )

    def test_todo_el_disco_es_de_solo_lectura_menos_lo_suyo(self):
        """Lo que las reglas de OpenCode no ven (`echo x > fuera`, un guion) lo para la unidad."""
        self.lanzar()
        (orden,) = self.lanzadas("systemd-run")
        # Sin ProtectHome, `strict` deja /home escribible.
        self.assertIn("ProtectSystem=strict", orden)
        self.assertIn("ProtectHome=read-only", orden)
        # Sin él, systemd anterior a la 254 se salta los dos en una unidad de usuario, y el agente no arranca.
        self.assertIn("PrivateUsers=yes", orden)
        (escribibles,) = [o.split("=", 1)[1] for o in orden if o.startswith("ReadWritePaths=")]
        self.assertEqual(
            shlex.split(escribibles),
            [str(self.worktree), str(self.git_comun), str(self.raiz / "Boveda"), str(self.raiz / "datos" / "agentes"),
             str(self.carpeta / "0a1b2c3d"), "/tmp", f"-{self.datos_opencode}", "-/home/x/.local/share/opencode",
             "-/home/x/.local/state/opencode", "-/home/x/.cache", "-/home/x/.npm", "-/home/x/.m2/repository", "-/home/x/.m2/wrapper"],
        )
        self.assertNotIn(str(self.repo), shlex.split(escribibles))

    def test_no_ve_la_llave_del_panel(self):
        """Con ella podría abrir desde el panel una sesión que no lleva este aislamiento."""
        self.agentes.entorno["XDG_RUNTIME_DIR"] = str(self.raiz)
        self.lanzar()
        (orden,) = self.lanzadas("systemd-run")
        self.assertIn(f'InaccessiblePaths="{self.raiz / "managents"}"', orden)
        self.assertTrue((self.raiz / "managents").is_dir())  # una carpeta que no está no se puede ocultar

    def leidos_por_ssh(self, **ficheros):
        """`ssh` dice que lee estos ficheros: {nombre: (dueño, permisos)}. Devuelve la ruta de cada uno."""
        rutas = {}
        for nombre, (dueno, permisos) in ficheros.items():
            rutas[nombre] = ruta = (self.raiz / "etc" / f"{nombre}.conf").resolve()
            ruta.parent.mkdir(exist_ok=True)
            ruta.write_text(f"Host {nombre}\n", encoding="utf-8")
            ruta.chmod(permisos)
        duenos = {rutas[nombre]: dueno for nombre, (dueno, _) in ficheros.items()}
        de_verdad = Path.stat

        def stat(ruta, **mas):
            datos = list(de_verdad(ruta, **mas))
            datos[4] = duenos.get(ruta, datos[4])
            return os.stat_result(datos)

        cambio = mock.patch.object(Path, "stat", stat)
        cambio.start()
        self.addCleanup(cambio.stop)
        lineas = ["OpenSSH_10.6p1", *(f"Reading configuration data {ruta}" for ruta in ["/etc/ssh/ssh_config", *rutas.values()])]
        dicho = "".join(f"debug1: {linea}\r\n" for linea in lineas) * 2  # con `Match final` los lee dos veces
        self.maquina.responder(["ssh", "-G", "-v"], servicios.Resultado(0, "host 127.0.0.1\n", dicho))
        return rutas

    def montadas(self):
        (orden,) = self.lanzadas("systemd-run")
        return [o.split("=", 1)[1] for o in orden if o.startswith("BindReadOnlyPaths=")]

    def test_lo_de_root_que_lee_ssh_va_con_una_copia_suya_encima(self):
        """Dentro de la unidad sale como de `nobody`, y `ssh` lo rechaza: sin las copias, `git fetch` por SSH falla."""
        rutas = self.leidos_por_ssh(proxy=(0, 0o644), suyo=(os.getuid() or 1000, 0o644), cifrado=(0, 0o644))
        antes = os.umask(0o002)  # el de muchos equipos: con él, el grupo podría escribir la copia y `ssh` no la querría
        self.addCleanup(os.umask, antes)
        self.lanzar()
        copias = [self.carpeta / "0a1b2c3d" / "ssh" / f"{n}.conf" for n in (0, 1)]
        self.assertEqual(self.montadas(), [f'"-{copias[0]}":"{rutas["proxy"]}"', f'"-{copias[1]}":"{rutas["cifrado"]}"'])
        self.assertEqual([copia.read_text(encoding="utf-8") for copia in copias], ["Host proxy\n", "Host cifrado\n"])
        self.assertEqual([copia.stat().st_mode & 0o777 for copia in copias], [0o600, 0o600])

    def test_lo_que_ssh_rechaza_tambien_fuera_no_se_copia(self):
        """Lo que puede escribir cualquiera, o es de otro usuario, no se da por bueno por pasar por aquí."""
        self.leidos_por_ssh(del_grupo=(0, 0o664), de_todos=(0, 0o646), de_otro=(os.getuid() + 1, 0o644))
        self.lanzar()
        self.assertEqual(self.montadas(), [])

    def test_sin_ssh_o_si_no_contesta_el_agente_se_lanza_igual(self):
        for respuesta in (FileNotFoundError(2, "No existe"), servicios.Resultado(None, "", ""), servicios.Resultado(255, "", "Bad configuration option\n")):
            with self.subTest(respuesta):
                self.maquina.ordenes.clear()
                shutil.rmtree(self.carpeta, ignore_errors=True)
                self.maquina.responder(["ssh"], respuesta)
                self.lanzar()
                self.assertEqual(self.montadas(), [])

    def test_con_comillas_en_la_ruta_no_se_monta(self):
        """systemd no sabe leerlas en esta propiedad (`"`, la 262; `'`, la 255), y no arrancaría la unidad."""
        rutas = self.leidos_por_ssh(**{nombre: (0, 0o644) for nombre in ('con"doble', "con'simple", "con\\barra", "con espacio")})
        self.lanzar()
        (montada,) = self.montadas()
        self.assertTrue(montada.endswith(f':"{rutas["con espacio"]}"'), montada)

    def test_ssh_funciona_dentro_de_la_unidad_de_verdad(self):
        """Con systemd y `ssh` de verdad, y solo si en este equipo falla sin las copias."""
        suya, trabajo, falso = self.raiz / "suya", self.raiz / "trabajo", self.raiz / "falso"
        trabajo.mkdir()
        falso.write_text("#!/bin/sh\nexec ssh -G 127.0.0.1\n")
        falso.chmod(0o755)
        de_verdad = oa.AgentesDeOpenCode(self.carpeta)

        def dentro(numero, copias):
            orden = oa.orden_de_lanzamiento(
                f"prueba-{os.getpid()}-{numero}", suya, trabajo, str(falso), "m", "n", "e", 1, {}, {"PATH": os.environ["PATH"]},
                [trabajo, suya], self.raiz / "a.jsonl", copias,
            )
            for nombre in ("sucesos.jsonl", "errores.txt"):
                (suya / nombre).write_text("")
            try:
                subprocess.run([orden[0], "--wait", *orden[1:]], capture_output=True, timeout=60)
            except FileNotFoundError:
                self.skipTest("hace falta systemd")
            return (suya / "sucesos.jsonl").read_text(), (suya / "errores.txt").read_text()

        suya.mkdir()
        if "Bad owner or permissions" not in dentro(1, [])[1]:
            self.skipTest("en este equipo no falla: no hay systemd de usuario, o `ssh` no incluye nada de root")
        sucesos, errores = dentro(2, de_verdad._copias_para_ssh(suya))
        self.assertNotIn("Bad owner", errores)
        self.assertIn("hostname 127.0.0.1\n", sucesos)

    def test_si_el_disco_no_queda_de_solo_lectura_no_arranca(self):
        """systemd se salta el aislamiento sin avisar cuando no puede ponerlo: se mira antes de empezar."""
        self.lanzar()
        (orden,) = self.lanzadas("systemd-run")
        self.assertIn("ExecStartPre=/bin/sh -c '! test -w \"$$MANAGENTS_CASA\"'", orden)
        self.assertIn(f"--setenv=MANAGENTS_CASA={pwd.getpwuid(os.getuid()).pw_dir}", orden)

    def test_sabe_como_ponerse_nombre_y_puede_escribirlo(self):
        lanzado = self.lanzar()
        (orden,) = self.lanzadas("systemd-run")
        nombre = vivo.fichero_de_nombre(lanzado["afirmaciones"])
        self.assertIn(f"--setenv=MANAGENTS_NOMBRE={nombre}", orden)
        (escribibles,) = [parte for parte in orden if parte.startswith("ReadWritePaths=")]
        self.assertIn(f'"{nombre.parent}"', escribibles)
        instrucciones = (self.carpeta / "0a1b2c3d" / "instrucciones.md").read_text(encoding="utf-8")
        self.assertIn(f'`{vivo.orden_de_nombrar()} "', instrucciones)

    def test_una_ruta_con_espacios_y_comillas_es_una_sola(self):
        self.assertEqual(oa.lista_de_rutas(["/a b/c", '-/d"e\\f']), '"/a b/c" "-/d\\"e\\\\f"')

    def test_si_no_se_sabe_donde_guarda_git_sus_commits_no_se_crea_nada(self):
        self.maquina.responder(
            ["git", "-C", str(self.repo), "rev-parse", "--path-format=absolute"], servicios.Resultado(128, "", "fatal: no es un repo")
        )
        with self.assertRaisesRegex(FalloDeHerramienta, "dónde guarda git sus commits: fatal: no es un repo"):
            self.lanzar()
        self.assertEqual(self.lanzadas("git", "-C", str(self.repo), "worktree"), [])

    def test_apunta_lo_que_sabe_de_el_y_devuelve_lo_que_necesita_el_panel(self):
        lanzado = self.lanzar()
        self.assertEqual(
            lanzado,
            {
                "id": "0a1b2c3d", "tope": 20, "modelo": MODELO,
                "afirmaciones": str(self.raiz / "datos" / "agentes" / f"Demo-2026-12-21-1720-{NOMBRE}.afirmaciones.json"),
                "informe": str(self.notas / "Informes" / f"2026-12-21-1720-{NOMBRE}.md"),
            },
        )
        apunte = json.loads((self.carpeta / "0a1b2c3d" / "agente.json").read_text(encoding="utf-8"))
        self.assertEqual(
            {clave: apunte[clave] for clave in ("ruta", "worktree", "rama", "base", "rama_original", "modelo", "tope", "desde")},
            {"ruta": str(self.repo), "worktree": str(self.worktree), "rama": RAMA, "base": BASE, "rama_original": "main",
             "modelo": MODELO, "tope": 20, "desde": DESDE},
        )

    def test_lo_apuntado_nunca_se_ve_a_medias(self):
        # Quien liste mientras se escribe lo ve entero o no lo ve; cortado, no queda un `agente.json` roto.
        vistos = []
        escribir = Path.write_text

        def cortado(ruta, texto, **mas):
            if "agente.json" in ruta.name:
                escribir(ruta, texto[:40], **mas)
                vistos.append((self.carpeta / "0a1b2c3d" / "agente.json").exists())
                raise OSError(28, "No space left on device")
            return escribir(ruta, texto, **mas)

        with mock.patch.object(Path, "write_text", cortado), self.assertRaises(OSError):
            self.lanzar()
        self.assertEqual(vistos, [False])

    def test_no_repite_el_identificador_de_otro_agente(self):
        informe.apuntar(self.configuracion.datos, "0a1b2c3d", {"proyecto": "Demo"})  # uno de Claude Code
        self.apuntado("11112222")
        (self.configuracion.datos / "agentes" / "22223333.json").write_text("{", encoding="utf-8")  # roto, pero es de otro
        self.ids[:] = ["0a1b2c3d", "11112222", "22223333", "33334444"]
        self.assertEqual(self.lanzar()["id"], "33334444")

    def test_solo_toma_tareas_abiertas_marcadas_con_auto(self):
        (self.notas / "Tareas.md").write_text("- [ ] Sin etiqueta\n", encoding="utf-8")
        (tarea,) = boveda.leer_tareas(boveda.leer(self.notas / "Tareas.md"))
        with self.assertRaisesRegex(FalloDeHerramienta, "solo toma tareas abiertas marcadas con #auto"):
            self.agentes.lanzar(self.proyecto, self.configuracion, tarea, MODELO)
        self.assertEqual(self.maquina.ordenes, [])

    def test_sin_modelo_no_se_lanza(self):
        with self.assertRaisesRegex(FalloDeHerramienta, "OpenCode no tiene modelo"):
            self.agentes.lanzar(self.proyecto, self.configuracion, self.tarea, None)
        self.assertEqual(self.maquina.ordenes, [])

    def test_si_la_tarea_ya_tiene_worktree_no_lanza_otro(self):
        self.worktree.mkdir(parents=True)
        with self.assertRaisesRegex(FalloDeHerramienta, "ya tiene el worktree de un agente anterior"):
            self.lanzar()
        self.assertEqual(self.maquina.ordenes, [])

    def test_si_git_no_crea_el_worktree_no_arranca_nada(self):
        self.maquina.responder(["git", "-C", str(self.repo), "worktree", "add"], servicios.Resultado(128, "", "fatal: a branch named 'x' already exists"))
        with self.assertRaisesRegex(FalloDeHerramienta, "No se pudo crear su worktree: fatal: a branch named"):
            self.lanzar()
        self.assertEqual(self.lanzadas("systemd-run"), [])
        self.assertFalse(self.carpeta.exists())

    def test_si_no_arranca_la_unidad_deshace_el_worktree_y_la_rama(self):
        self.maquina.responder(["systemd-run"], servicios.Resultado(1, "", "Failed to start transient service unit"))
        with self.assertRaisesRegex(FalloDeHerramienta, "No se pudo arrancar su unidad de systemd: Failed to start"):
            self.lanzar()
        self.assertEqual(
            self.lanzadas("git", "-C", str(self.repo), "worktree", "remove") + self.lanzadas("git", "-C", str(self.repo), "branch"),
            [["git", "-C", str(self.repo), "worktree", "remove", "--force", str(self.worktree)],
             ["git", "-C", str(self.repo), "branch", "-D", RAMA]],
        )
        self.assertEqual(list(self.carpeta.iterdir()), [])


    def test_tambien_si_systemd_falta_o_no_contesta_o_falla_algo_antes(self):
        deshecho = [["git", "-C", str(self.repo), "worktree", "remove", "--force", str(self.worktree)], ["git", "-C", str(self.repo), "branch", "-D", RAMA]]
        for respuesta in (FileNotFoundError(2, "No existe"), servicios.Resultado(None, "", "")):
            with self.subTest(respuesta):
                self.maquina.ordenes.clear()
                self.maquina.responder(["systemd-run"], respuesta)
                with self.assertRaises(FalloDeHerramienta):
                    self.lanzar()
                self.assertEqual([o for o in (p["orden"] for p in self.maquina.ordenes) if o in deshecho], deshecho)
                self.assertEqual(list(self.carpeta.iterdir()), [])
                # Que no contestara no quiere decir que no arrancara: antes de quitarle la carpeta, se para.
                (parada,) = self.lanzadas("systemctl", "--user", "kill")
                self.assertLess([p["orden"] for p in self.maquina.ordenes].index(parada), [p["orden"] for p in self.maquina.ordenes].index(deshecho[0]))
        self.maquina.ordenes.clear()
        with mock.patch.object(oa, "configuracion_del_agente", side_effect=OSError("disco lleno")), self.assertRaises(OSError):
            self.lanzar()
        self.assertEqual([o for o in (p["orden"] for p in self.maquina.ordenes) if o in deshecho], deshecho)

    def test_si_git_se_corta_creando_el_worktree_no_deja_restos_ni_pierde_una_rama_de_antes(self):
        self.maquina.responder(["git", "-C", str(self.repo), "worktree", "add"], servicios.Resultado(None, "", ""))
        with self.assertRaisesRegex(FalloDeHerramienta, "no ha contestado a tiempo"):
            self.lanzar()
        self.assertEqual(
            self.lanzadas("git", "-C", str(self.repo), "worktree", "remove") + self.lanzadas("git", "-C", str(self.repo), "branch"),
            [["git", "-C", str(self.repo), "worktree", "remove", "--force", str(self.worktree)], ["git", "-C", str(self.repo), "branch", "-d", RAMA]],
        )

    def test_si_quitar_el_worktree_falla_se_sigue_con_lo_demas(self):
        self.maquina.responder(["systemd-run"], servicios.Resultado(1, "", "no"))
        self.maquina.responder(["git", "-C", str(self.repo), "worktree", "remove"], servicios.Resultado(None, "", ""))
        with self.assertRaisesRegex(FalloDeHerramienta, "No se pudo arrancar su unidad de systemd: no"):
            self.lanzar()
        self.assertEqual(self.lanzadas("git", "-C", str(self.repo), "branch"), [["git", "-C", str(self.repo), "branch", "-D", RAMA]])


class Lista(Base):
    def test_su_estado_sale_de_su_unidad_y_de_como_acabo(self):
        for identificador, desde in (("aaaa0001", 1), ("aaaa0002", 2), ("aaaa0003", 3), ("aaaa0004", 4)):
            self.apuntado(identificador, desde=DESDE + desde, worktree=str(self.worktree.with_name(identificador)))
        self.acabo("aaaa0002", "success exited 0\n")
        self.acabo("aaaa0003", "timeout killed KILL\n")
        self.activos("active", "inactive", "inactive", "inactive")
        lista = self.agentes.listar(self.proyecto)
        self.assertEqual(
            [(a["id"], a["estado"], a["vivo"]) for a in lista],
            [("aaaa0004", "parado", False), ("aaaa0003", "parado", False), ("aaaa0002", "terminado", False), ("aaaa0001", "trabajando", True)],
        )
        (orden,) = self.lanzadas("systemctl", "--user", "is-active")
        self.assertEqual(orden[3:], [f"managents-opencode-aaaa000{n}" for n in (1, 2, 3, 4)])

    def test_si_no_se_entiende_como_acabo_uno_salen_todos_y_no_se_da_por_terminado(self):
        self.apuntado("aaaa0001")
        self.apuntado("aaaa0002")
        self.acabo("aaaa0001", FIN_ROTO)
        self.acabo("aaaa0002", "success exited 0\n")
        self.activos("inactive", "inactive")
        estados = {agente["id"]: agente["estado"] for agente in self.agentes.listar(self.proyecto)}
        self.assertEqual(estados, {"aaaa0001": "parado", "aaaa0002": "terminado"})
        self.assertEqual(self.agentes.como_se_paro("aaaa0001"), (None, None))

    def test_lo_que_el_panel_pinta_de_cada_uno(self):
        self.apuntado()
        crear_base(self.datos_opencode, [{"id": SES, "directory": str(self.worktree)}], esquema=ESQUEMA_1_19_6 + PARTES)
        self.acabo("0a1b2c3d", "success exited 0\n")
        self.activos("inactive")
        (agente,) = self.agentes.listar(self.proyecto)
        self.assertEqual(
            agente,
            {"id": "0a1b2c3d", "nombre": "auto · Demo · Añadir prueba de la cola", "tarea": "Añadir prueba de la cola",
             "auto": True, "estado": "terminado", "vivo": False, "desde": "2026-12-21T16:20:00.000Z", "rama": RAMA,
             "sesion": SES, "adjuntable": True},
        )

    def test_mientras_trabaja_no_se_adjunta(self):
        self.apuntado()
        crear_base(self.datos_opencode, [{"id": SES, "directory": str(self.worktree)}], esquema=ESQUEMA_1_19_6 + PARTES)
        self.activos("active")
        (agente,) = self.agentes.listar(self.proyecto)
        self.assertEqual((agente["sesion"], agente["adjuntable"]), (SES, False))

    def test_solo_los_del_proyecto(self):
        self.apuntado("aaaa0001")
        self.apuntado("aaaa0002", ruta=str(self.raiz / "Projects" / "Otro"))
        (self.carpeta / "no-es-un-id").mkdir()
        self.activos("inactive")
        self.assertEqual([a["id"] for a in self.agentes.listar(self.proyecto)], ["aaaa0001"])

    def test_sin_agentes_no_pregunta_a_systemd(self):
        self.assertEqual(self.agentes.listar(self.proyecto), [])
        self.assertEqual(self.maquina.ordenes, [])

    def test_si_systemctl_no_dice_como_estan_se_cuenta(self):
        self.apuntado()
        self.maquina.responder(["systemctl"], servicios.Resultado(1, "", "Failed to connect to bus"))
        with self.assertRaisesRegex(FalloDeHerramienta, "systemctl no ha dicho cómo están los agentes: Failed to connect to bus"):
            self.agentes.listar(self.proyecto)


class Parar(Base):
    def test_lo_mata_al_momento_y_espera_a_que_deje_de_estar_activo(self):
        self.apuntado()
        self.maquina.responder(["systemctl", "--user", "is-active"], [
            servicios.Resultado(0, "deactivating\n", ""), servicios.Resultado(3, "inactive\n", "")
        ])
        self.agentes.parar(self.proyecto, "0a1b2c3d")
        self.assertEqual(self.lanzadas("systemctl", "--user", "kill"), [["systemctl", "--user", "kill", "--signal=KILL", "managents-opencode-0a1b2c3d"]])
        self.assertEqual(len(self.lanzadas("systemctl", "--user", "is-active")), 2)
        self.assertEqual(self.esperas, [oa._PAUSA])

    def test_si_systemd_no_lo_mata_se_cuenta(self):
        self.apuntado()
        self.maquina.responder(["systemctl", "--user", "kill"], servicios.Resultado(1, "", "Failed to kill unit"))
        with self.assertRaisesRegex(FalloDeHerramienta, "Failed to kill unit"):
            self.agentes.parar(self.proyecto, "0a1b2c3d")

    def test_si_tras_la_espera_sigue_en_marcha_se_cuenta(self):
        self.apuntado()
        self.activos("active")
        with self.assertRaisesRegex(FalloDeHerramienta, "sigue en marcha"):
            self.agentes.parar(self.proyecto, "0a1b2c3d")
        self.assertEqual(sum(self.esperas), oa.ESPERA_DE_PARADA)

    def test_si_se_para_en_la_ultima_espera_no_es_un_fallo(self):
        self.apuntado()
        activa, parada = servicios.Resultado(0, "active\n", ""), servicios.Resultado(3, "inactive\n", "")
        self.maquina.responder(["systemctl", "--user", "is-active"], [activa] * int(oa.ESPERA_DE_PARADA / oa._PAUSA) + [parada])
        self.agentes.parar(self.proyecto, "0a1b2c3d")

    def test_solo_los_suyos(self):
        self.apuntado(ruta=str(self.raiz / "Projects" / "Otro"))
        for identificador, motivo in (("0a1b2c3d", "no tiene ese agente de OpenCode"), ("../x", "no es el identificador")):
            with self.subTest(identificador=identificador), self.assertRaisesRegex(FalloDeHerramienta, motivo):
                self.agentes.parar(self.proyecto, identificador)
        self.assertEqual(self.maquina.ordenes, [])


class Borrar(Base):
    def setUp(self):
        super().setUp()
        self.worktree.mkdir(parents=True)
        self.apuntado()
        self.activos("inactive")
        self.repo_git = ["git", "-C", str(self.repo)]

    def contiene(self, *ramas):
        refs = "".join(f"refs/heads/{rama}\n" for rama in ramas)
        self.maquina.responder([*self.repo_git, "for-each-ref"], servicios.Resultado(0, refs, ""))

    def test_con_sus_commits_en_otra_rama_y_sin_cambios_quita_worktree_rama_y_lo_apuntado(self):
        self.contiene(RAMA, "main")
        self.agentes.borrar(self.proyecto, "0a1b2c3d")
        self.assertEqual(
            self.lanzadas(*self.repo_git, "worktree") + self.lanzadas(*self.repo_git, "branch"),
            [[*self.repo_git, "worktree", "remove", str(self.worktree)], [*self.repo_git, "branch", "-D", RAMA]],
        )
        self.assertEqual(self.lanzadas("git", "-C", str(self.worktree)), [["git", "-C", str(self.worktree), "status", "--porcelain", "--untracked-files=all"]])
        self.assertFalse((self.carpeta / "0a1b2c3d").exists())

    def test_si_su_rama_tiene_commits_que_no_estan_en_otra_no_se_borra(self):
        self.contiene(RAMA)
        with self.assertRaisesRegex(FalloDeHerramienta, f"Su rama `{RAMA}` tiene commits que no están en ninguna otra rama"):
            self.agentes.borrar(self.proyecto, "0a1b2c3d")
        self.assertEqual(self.lanzadas(*self.repo_git, "worktree"), [])
        self.assertTrue((self.carpeta / "0a1b2c3d").exists())

    def test_si_su_worktree_tiene_cambios_sin_commit_no_se_borra(self):
        self.contiene(RAMA, "main")
        self.maquina.responder(["git", "-C", str(self.worktree), "status"], servicios.Resultado(0, "?? nuevo.py\n", ""))
        with self.assertRaisesRegex(FalloDeHerramienta, "tiene cambios sin commit"):
            self.agentes.borrar(self.proyecto, "0a1b2c3d")
        self.assertEqual(self.lanzadas(*self.repo_git, "worktree"), [])

    def test_si_sigue_trabajando_no_se_toca(self):
        self.activos("active")
        with self.assertRaisesRegex(FalloDeHerramienta, "Sigue trabajando: páralo antes de borrarlo"):
            self.agentes.borrar(self.proyecto, "0a1b2c3d")
        self.assertEqual(self.lanzadas("git"), [])

    def test_si_ya_no_estan_ni_su_rama_ni_su_worktree_solo_queda_lo_apuntado(self):
        self.worktree.rmdir()
        self.maquina.responder([*self.repo_git, "rev-parse", "--verify"], servicios.Resultado(1, "", ""))
        self.agentes.borrar(self.proyecto, "0a1b2c3d")
        self.assertEqual(self.lanzadas(*self.repo_git, "worktree"), [[*self.repo_git, "worktree", "prune"]])
        self.assertEqual(self.lanzadas(*self.repo_git, "branch"), [])
        self.assertFalse((self.carpeta / "0a1b2c3d").exists())


@NO_ES_ROOT
class Ilegible(Base):
    """Un `agente.json` que está y no se puede leer: su agente existe, y puede estar en marcha."""

    ID = "0a1b2c3d"

    def setUp(self):
        super().setUp()
        self.fichero = self.apuntado() / "agente.json"

    def estropear(self, como="sin permiso"):
        ESTROPICIOS[como][0](self.fichero)

    def test_sale_en_la_lista_con_el_fichero_y_el_motivo_y_sin_perder_a_los_demas(self):
        self.apuntado("1a1b2c3d")
        self.activos("active", "inactive")
        for como, (_, motivo) in ESTROPICIOS.items():
            with self.subTest(como=como):
                self.fichero.unlink()
                self.apuntado()
                self.estropear(como)
                lista = {agente["id"]: agente for agente in self.agentes.listar(self.proyecto)}
                self.assertEqual(set(lista), {self.ID, "1a1b2c3d"})
                self.assertIn(str(self.fichero), lista[self.ID]["ilegible"])
                self.assertIn(motivo, lista[self.ID]["ilegible"])
                self.assertNotIn("ilegible", lista["1a1b2c3d"])

    def test_se_dice_lo_que_consta_fuera_de_su_fichero_y_nada_mas(self):
        escrito = self.fichero.with_name("instrucciones.md")
        escrito.write_text("x", encoding="utf-8")
        os.utime(escrito, (DESDE, DESDE))
        self.estropear()
        for unidad, fin, estado in (
            ("active", None, "trabajando"), ("inactive", None, "desconocido"),
            ("inactive", "success exited 0", "terminado"), ("inactive", "signal killed KILL", "parado"),
            ("inactive", FIN_ROTO, "desconocido"),
        ):
            with self.subTest(unidad=unidad, fin=fin):
                self.activos(unidad)
                if fin:
                    self.acabo(self.ID, fin)
                (agente,) = self.agentes.listar(self.proyecto)
                del agente["ilegible"]
                self.assertEqual(agente, {
                    "id": self.ID, "nombre": "", "tarea": "", "auto": True, "estado": estado, "vivo": unidad == "active",
                    "desde": "2026-12-21T16:20:00.000Z", "rama": None, "sesion": None, "adjuntable": False,
                })

    def test_si_no_hay_fichero_no_es_que_no_se_pueda_leer(self):
        self.fichero.unlink()
        self.assertEqual(self.agentes.listar(self.proyecto), [])

    def test_si_no_se_puede_mirar_la_carpeta_de_todos_se_cuenta(self):
        for modo in (0, 0o300):  # sin poder entrar, y sin poder ver qué hay
            with self.subTest(modo=modo):
                self.carpeta.chmod(modo)
                self.addCleanup(self.carpeta.chmod, 0o700)
                with self.assertRaisesRegex(FalloDeHerramienta, f"{self.carpeta}.*Permission denied"):
                    self.agentes.listar(self.proyecto)
                self.carpeta.chmod(0o700)

    def test_en_marcha_se_puede_parar(self):
        self.estropear()
        self.activos("inactive")
        self.agentes.parar(self.proyecto, self.ID)
        self.assertEqual(self.lanzadas("systemctl", "--user", "kill"), [["systemctl", "--user", "kill", "--signal=KILL", f"managents-opencode-{self.ID}"]])

    def test_por_que_paro_no_se_da_por_el_tope_si_no_se_sabe_cuando_empezo(self):
        self.acabo(self.ID, "timeout killed KILL", DESDE + 1201)
        self.assertEqual(self.agentes.como_se_paro(self.ID), (informe.TOPE, DESDE + 1201))
        self.estropear()
        self.assertEqual(self.agentes.como_se_paro(self.ID), (None, None))
        self.acabo(self.ID, "exit-code exited 1")
        self.assertEqual(self.agentes.como_se_paro(self.ID), (informe.SOLO, DESDE + 600))

    def test_adjuntarlo_dice_por_que_no_se_puede(self):
        self.estropear()
        with self.assertRaisesRegex(FalloDeHerramienta, str(self.fichero)):
            self.agentes.orden_de_adjuntar(self.ID)

    def test_borrarlo_sin_saber_su_worktree_no_quita_nada_y_dice_que_hacer(self):
        self.worktree.mkdir(parents=True)
        self.estropear()
        self.activos("inactive")
        for rama in (None, "main", "worktree-../../.."):
            with self.subTest(rama=rama):
                with self.assertRaisesRegex(FalloDeHerramienta, "no se sabe cuál es su worktree") as visto:
                    self.agentes.borrar(self.proyecto, self.ID, rama)
                self.assertIn(str(self.fichero.parent), str(visto.exception))
                self.assertEqual(self.lanzadas("git"), [])
                self.assertTrue(self.fichero.exists())

    def test_borrarlo_sabiendo_su_rama_lleva_los_mismos_controles_y_quita_todo_lo_suyo(self):
        crear_base(self.datos_opencode, [{"id": SES, "directory": str(self.worktree)}], esquema=ESQUEMA_1_19_6 + PARTES)
        self.worktree.mkdir(parents=True)
        self.estropear()
        self.activos("inactive")
        repo_git = ["git", "-C", str(self.repo)]
        self.maquina.responder([*repo_git, "for-each-ref"], servicios.Resultado(0, f"refs/heads/{RAMA}\n", ""))
        with self.assertRaisesRegex(FalloDeHerramienta, "tiene commits que no están en ninguna otra rama"):
            self.agentes.borrar(self.proyecto, self.ID, RAMA)
        self.assertEqual((self.lanzadas(*repo_git, "worktree"), self.fichero.exists()), ([], True))
        self.maquina.responder([*repo_git, "for-each-ref"], servicios.Resultado(0, f"refs/heads/{RAMA}\nrefs/heads/main\n", ""))
        self.agentes.borrar(self.proyecto, self.ID, RAMA)
        self.assertEqual(self.lanzadas(*repo_git, "worktree"), [[*repo_git, "worktree", "remove", str(self.worktree)]])
        self.assertEqual(self.lanzadas(*repo_git, "branch"), [[*repo_git, "branch", "-D", RAMA]])
        self.assertEqual(self.lanzadas("opencode"), [["opencode", "session", "delete", SES]])
        self.assertFalse(self.fichero.parent.exists())

    def test_en_marcha_no_se_borra(self):
        self.estropear()
        self.activos("active")
        with self.assertRaisesRegex(FalloDeHerramienta, "Sigue trabajando"):
            self.agentes.borrar(self.proyecto, self.ID, RAMA)

    def test_si_lo_apuntado_no_se_deja_borrar_se_cuenta(self):
        suya = self.fichero.parent
        suya.chmod(0o500)
        self.addCleanup(suya.chmod, 0o700)
        self.activos("inactive")
        self.maquina.responder(["git", "-C", str(self.repo), "for-each-ref"], servicios.Resultado(0, "refs/heads/main\n", ""))
        with self.assertRaisesRegex(FalloDeHerramienta, "no lo apuntado de él"):
            self.agentes.borrar(self.proyecto, self.ID)


class BorrarSesion(Base):
    def setUp(self):
        super().setUp()
        crear_base(self.datos_opencode, [
            {"id": SES, "directory": str(self.worktree)},
            {"id": "ses_ajena0000000000", "directory": str(self.raiz / "Projects" / "Otro")},
        ], esquema=ESQUEMA_1_19_6 + PARTES)

    def test_borra_con_opencode_la_de_un_worktree_del_proyecto(self):
        self.assertTrue(self.agentes.borrar_sesion(self.proyecto, SES))
        self.assertEqual(self.lanzadas("opencode"), [["opencode", "session", "delete", SES]])

    def test_la_de_otro_proyecto_no(self):
        with self.assertRaisesRegex(FalloDeHerramienta, "Esa conversación no es de «Demo»"):
            self.agentes.borrar_sesion(self.proyecto, "ses_ajena0000000000")
        self.assertEqual(self.lanzadas("opencode"), [])

    def test_la_que_ya_no_esta_no_se_cuenta_como_borrada(self):
        self.assertFalse(self.agentes.borrar_sesion(self.proyecto, "ses_noesta000000000"))
        self.maquina.responder(["opencode", "session"], servicios.Resultado(1, "", "Error: Session not found: " + SES))
        self.assertFalse(self.agentes.borrar_sesion(self.proyecto, SES))

    def test_si_opencode_no_la_borra_se_cuenta(self):
        self.maquina.responder(["opencode", "session"], servicios.Resultado(1, "", "Error: database is locked"))
        with self.assertRaisesRegex(FalloDeHerramienta, "database is locked"):
            self.agentes.borrar_sesion(self.proyecto, SES)


class LoQueHizo(Base):
    MS = int(DESDE * 1000)

    def setUp(self):
        super().setUp()
        crear_base(self.datos_opencode, [{"id": SES, "directory": str(self.worktree)}], esquema=ESQUEMA_1_19_6 + PARTES)
        poner_partes(self.datos_opencode, [
            ("msg_1", "user", self.MS + 1000, self.MS + 1000, {"type": "text", "text": "Tarea de Tareas.md: «Añadir…»"}),
            ("msg_2", "assistant", self.MS + 2000, self.MS + 2000, {"type": "text", "text": "Empiezo por las pruebas."}),
            ("msg_2", "assistant", self.MS + 3000, self.MS + 4000,
             {"type": "tool", "tool": "bash", "state": {"status": "completed", "input": {"command": "python3 -m unittest"},
                                                        "metadata": {"output": "OK\n", "exit": 0}}}),
            ("msg_2", "assistant", self.MS + 5000, self.MS + 5000,
             {"type": "tool", "tool": "bash", "state": {"status": "error", "input": {"command": "git push"}, "error": "The user has specified a rule"}}),
            ("msg_2", "assistant", self.MS + 6000, self.MS + 6000, {"type": "step-finish", "reason": "stop", "cost": 0.1}),
        ])

    def test_la_transcripcion_sale_de_su_base_y_lo_demas_de_lo_apuntado(self):
        self.apuntado()
        self.acabo("0a1b2c3d", "success exited 0\n", cuando=DESDE + 7)
        t = self.agentes.transcripcion(SES)
        self.assertEqual([(e.orden, e.resultado) for e in t.ordenes], [("python3 -m unittest", informe.BIEN), ("git push", informe.ERROR)])
        self.assertEqual((t.base, t.rama, t.worktree, t.rama_original), (BASE, RAMA, str(self.worktree), "main"))
        self.assertEqual((t.duracion, t.coste, t.turno_acabado), (7.0, 0.1, True))

    def test_lo_que_duro_se_sabe_aunque_no_se_entienda_como_acabo(self):
        self.apuntado()
        self.acabo("0a1b2c3d", FIN_ROTO, cuando=DESDE + 7)
        self.assertEqual(self.agentes.transcripcion(SES).duracion, 7.0)

    def test_sin_lo_apuntado_queda_lo_de_la_base(self):
        t = self.agentes.transcripcion(SES)
        self.assertEqual((len(t.ordenes), t.rama, t.duracion), (2, None, None))

    def test_si_ya_no_esta_no_hay_transcripcion(self):
        self.assertIsNone(self.agentes.transcripcion("ses_noesta000000000"))
        self.assertIsNone(self.agentes.transcripcion("no-es-de-opencode"))

    def test_el_registro_dice_el_encargo_lo_que_fue_diciendo_y_lo_que_uso(self):
        lineas = [linea.split("] ", 1)[1] for linea in self.agentes.registro(SES).splitlines()]
        self.assertEqual(
            lineas,
            ["Encargo: Tarea de Tareas.md: «Añadir…»", "Empiezo por las pruebas.", "▸ bash: python3 -m unittest",
             "▸ bash: git push", "✗ The user has specified a rule"],
        )


class Adjuntar(Base):
    def setUp(self):
        super().setUp()
        self.apuntado()
        crear_base(self.datos_opencode, [{"id": SES, "directory": str(self.worktree)}], esquema=ESQUEMA_1_19_6 + PARTES)

    def test_abre_su_sesion_en_su_worktree_con_su_modelo(self):
        self.activos("inactive")
        self.assertEqual(self.agentes.orden_de_adjuntar("0a1b2c3d"), ["opencode", "-m", MODELO, "-s", SES, str(self.worktree)])

    def test_mientras_trabaja_no(self):
        self.activos("active")
        with self.assertRaisesRegex(FalloDeHerramienta, "Sigue trabajando: su sesión se puede abrir cuando acabe"):
            self.agentes.orden_de_adjuntar("0a1b2c3d")


class LaBaseParaLosAgentes(Base):
    def setUp(self):
        super().setUp()
        otro = self.worktree.with_name("auto-otra")
        crear_base(self.datos_opencode, [
            {"id": "ses_vieja000000000", "directory": str(self.worktree), "time_created": 1},
            {"id": SES, "directory": str(self.worktree), "time_created": 5},
            {"id": "ses_hija0000000000", "directory": str(self.worktree), "time_created": 9, "parent_id": SES},
            {"id": "ses_otra0000000000", "directory": str(otro), "time_created": 2},
            {"id": "ses_repo0000000000", "directory": str(self.repo), "time_created": 3},
            {"id": "ses_vecina00000000", "directory": str(self.repo / ".claude" / "worktrees-viejos"), "time_created": 4},
        ], esquema=ESQUEMA_1_19_6 + PARTES)

    def test_la_sesion_de_un_worktree_es_la_ultima_de_primer_nivel(self):
        from managents.herramientas import opencode_base
        self.assertEqual(opencode_base.ultima_de_la_carpeta(self.datos_opencode, self.worktree), SES)
        self.assertIsNone(opencode_base.ultima_de_la_carpeta(self.datos_opencode, self.raiz / "nada"))
        self.assertEqual(opencode_base.carpeta_de_sesion(self.datos_opencode, SES), str(self.worktree))
        self.assertIsNone(opencode_base.carpeta_de_sesion(self.datos_opencode, "ses_noesta00000000"))

    def test_las_carpetas_de_los_worktrees_y_no_la_del_repo(self):
        from managents.herramientas import opencode_base
        raiz = self.repo / ".claude" / "worktrees"
        self.assertEqual(opencode_base.carpetas_bajo(self.datos_opencode, raiz), [str(self.worktree), str(raiz / "auto-otra")])

    def test_una_parte_que_no_es_json_no_tumba_las_demas(self):
        from managents.herramientas import opencode_base
        poner_partes(self.datos_opencode, [("msg_1", "assistant", 10, 20, {"type": "text", "text": "hola"})])
        with contextlib.closing(sqlite3.connect(self.datos_opencode / "opencode.db")) as base, base:
            base.execute("INSERT INTO part VALUES ('prt_roto', 'msg_1', ?, 30, 30, 'no es json')", (SES,))
        self.assertEqual(
            opencode_base.partes_de(self.datos_opencode, SES), [(10, 20, {"type": "text", "text": "hola"}, "assistant"), (30, 30, None, "assistant")]
        )

    def test_sin_base_no_hay_nada_y_con_otro_esquema_se_dice(self):
        from managents.herramientas import opencode_base
        self.assertEqual(opencode_base.partes_de(self.raiz / "sin", SES), [])
        (self.datos_opencode / "opencode.db").unlink()
        crear_base(self.datos_opencode, esquema="CREATE TABLE session (id text);")
        with self.assertRaisesRegex(FalloDeHerramienta, "No se pudo leer lo que hizo la sesión de OpenCode"):
            opencode_base.partes_de(self.datos_opencode, SES)


class SinCarpeta(Base):
    def test_sin_donde_apuntarlos_no_tiene_agentes_ni_lanza_ninguno(self):
        sin = oa.AgentesDeOpenCode(None, datos=self.datos_opencode, ejecutar=self.maquina.ejecutar, camino="/usr/bin")
        self.assertEqual(sin.listar(self.proyecto), [])
        with self.assertRaisesRegex(FalloDeHerramienta, "no le ha dado a OpenCode dónde apuntar sus agentes"):
            sin.lanzar(self.proyecto, self.configuracion, self.tarea, MODELO)
        self.assertEqual(self.maquina.ordenes, [])
        self.assertIsNone(OpenCode(MODELO).encargado.carpeta)


class ElPanel(ConServidor):
    """El panel con agentes de Claude Code y de OpenCode a la vez."""

    AUTO = "Tercera, para el agente #auto"
    CORTO = "cb35fa6e"
    WORKTREE = "auto-tercera-para-el-agente-c77654"

    def setUp(self):
        super().setUp()
        (self.notas / "Tareas.md").write_text(TAREAS + f"- [ ] {self.AUTO}\n", encoding="utf-8")
        self.linea = (self.notas / "Tareas.md").read_text(encoding="utf-8").splitlines().index(f"- [ ] {self.AUTO}")
        self.de_claude = {
            "pid": 20831, "id": self.CORTO, "cwd": str(self.repo / ".claude" / "worktrees" / "otra"), "kind": "background",
            "startedAt": 1794520737284, "sessionId": ID, "name": "auto · Demo · Otra", "status": "busy", "state": "working",
        }
        self.maquina.responder(["claude", "agents"], servicios.Resultado(0, json.dumps([self.de_claude]), ""))
        self.maquina.responder(["claude", "--bg"], servicios.Resultado(0, f"backgrounded · {self.CORTO} · auto · Demo · x\n", ""))
        self.maquina.responder(
            ["git", "-C", str(self.repo), "rev-parse", "--path-format=absolute"], servicios.Resultado(0, f"{self.repo}/.git\n", "")
        )
        self.worktree = self.repo / ".claude" / "worktrees" / self.WORKTREE
        self.datos_opencode = self.configuracion.datos.parent / "opencode"
        crear_base(self.datos_opencode, [{"id": SES, "directory": str(self.worktree), "cost": 0.3}], esquema=ESQUEMA_1_19_6 + PARTES)
        self.carpeta = self.configuracion.datos / "opencode-agentes"
        encargado = oa.AgentesDeOpenCode(
            self.carpeta, datos=self.datos_opencode, ejecutar=self.maquina.ejecutar, entorno={}, camino="/usr/bin",
            reloj=lambda: DESDE, nuevo_id=lambda: "0a1b2c3d", dormir=lambda segundos: None, buscar=self.maquina.buscar,
        )
        self.panel.otras = {"opencode": OpenCode(MODELO, datos=self.datos_opencode, encargado=encargado)}

    def de_opencode(self, estado="inactive", fin="success exited 0\n"):
        """Un agente de OpenCode ya lanzado sobre la tarea `#auto`."""
        suya = self.carpeta / "0a1b2c3d"
        suya.mkdir(parents=True)
        apunte = {
            "id": "0a1b2c3d", "proyecto": "Demo", "ruta": str(self.repo), "worktree": str(self.worktree),
            "rama": f"worktree-{self.WORKTREE}", "base": BASE, "rama_original": "main",
            "nombre": "auto · Demo · Tercera, para el agente", "tarea": "Tercera, para el agente", "modelo": MODELO,
            "tope": 30, "desde": DESDE,
        }
        (suya / "agente.json").write_text(json.dumps(apunte), encoding="utf-8")
        if fin:
            (suya / "fin").write_text(fin, encoding="utf-8")
        self.maquina.responder(["systemctl", "--user", "is-active"], servicios.Resultado(0 if estado == "active" else 3, f"{estado}\n", ""))

    def lanzar(self, **cambios):
        return self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "lanzar", "linea": self.linea, "texto": self.AUTO, **cambios})

    def test_la_lista_trae_los_de_las_dos_cada_uno_con_su_herramienta(self):
        self.de_opencode()
        _, datos = self.pedir("GET", "/api/agentes?nombre=Demo")
        self.assertEqual(
            [(a["id"], a["herramienta"], a["estado"], a["adjuntable"]) for a in datos["agentes"]],
            [("0a1b2c3d", "opencode", "terminado", True), (self.CORTO, "claude-code", "trabajando", True)],
        )

    FALLOS = {  # quién no contesta → la orden que falla, cómo, y con qué motivo se cuenta
        "claude-code": (["claude", "agents"], servicios.Resultado(1, "", "sin sesión iniciada"), "sin sesión iniciada"),
        "opencode": (
            ["systemctl", "--user", "is-active"],
            servicios.Resultado(1, "", "Failed to connect to bus"),
            "systemctl no ha dicho cómo están los agentes: Failed to connect to bus",
        ),
    }
    SUYO = {"claude-code": "cb35fa6e", "opencode": "0a1b2c3d"}

    def cada_una_falla(self):
        """Con un agente de cada una, falla una y contesta la otra; y al revés. Da quién falla, quién contesta y el motivo."""
        self.de_opencode()
        siempre = list(self.maquina.respuestas)
        for falla, contesta in (("claude-code", "opencode"), ("opencode", "claude-code")):
            orden, resultado, motivo = self.FALLOS[falla]
            self.maquina.respuestas = list(siempre)
            self.maquina.responder(orden, resultado)
            self.maquina.ordenes.clear()
            yield falla, contesta, motivo

    def test_si_una_no_contesta_se_ven_los_de_la_otra_y_por_que_falta_esa(self):
        for falla, contesta, motivo in self.cada_una_falla():
            estado, datos = self.pedir("GET", "/api/agentes?nombre=Demo&parcial=1")
            self.assertEqual(estado, 200, datos)
            self.assertEqual([(a["id"], a["herramienta"]) for a in datos["agentes"]], [(self.SUYO[contesta], contesta)])
            self.assertEqual(datos["fallos"], [{"herramienta": falla, "motivo": motivo}])

    def test_si_contestan_las_dos_no_hay_fallos(self):
        self.de_opencode()
        self.assertEqual(self.pedir("GET", "/api/agentes?nombre=Demo&parcial=1")[1]["fallos"], [])

    def test_a_quien_no_dice_que_entiende_una_lista_parcial_no_se_le_da(self):
        # Una aplicación de antes la tomaría por entera: los que faltan, por borrados.
        for _, _, motivo in self.cada_una_falla():
            estado, datos = self.pedir("GET", "/api/agentes?nombre=Demo")
            self.assertEqual((estado, datos), (500, {"error": f"No se pudo preguntar por las sesiones en segundo plano: {motivo}"}))

    def test_si_no_contesta_ninguna_es_un_error_con_los_dos_motivos(self):
        self.de_opencode()
        for orden, resultado, _ in self.FALLOS.values():
            self.maquina.responder(orden, resultado)
        estado, datos = self.pedir("GET", "/api/agentes?nombre=Demo&parcial=1")
        self.assertEqual(estado, 500)
        for _, _, motivo in self.FALLOS.values():
            self.assertIn(motivo, datos["error"])

    def test_si_una_no_contesta_no_se_lanza_otro_con_ninguna(self):
        # La que falla puede tener ya el de esa tarea.
        for _, _, motivo in self.cada_una_falla():
            for herramienta in self.SUYO:
                estado, datos = self.lanzar(herramienta=herramienta)
                self.assertEqual(estado, 500, datos)
                self.assertIn(motivo, datos["error"])
            self.assertEqual(self.maquina.lanzadas(["claude", "--bg"]) + self.maquina.lanzadas(["systemd-run"]), [])

    # ---- Sin el programa de una ----

    FALTA = "{} no está instalado, o no está en el PATH con el que se abrió ManAgents."

    def dejado_por_claude(self, identificador="cb35fa6e", lanzado="2026-12-20T10:00:00+01:00", herramienta="claude-code", tope=None):
        """Un agente de Claude Code en la tarea `#auto`, de cuando estaba instalado. `tope`: el temporizador que le quede."""
        self.worktree.mkdir(parents=True, exist_ok=True)
        informe.apuntar(self.configuracion.datos, identificador, {
            "proyecto": "Demo", "herramienta": herramienta, "tarea": "Tercera, para el agente", "lanzado": lanzado,
            "informe": str(self.notas / "Informes" / f"2026-12-20-1000-{self.WORKTREE}.md"),
        })
        self.maquina.temporizadores = {tope: 500} if tope else {}

    def test_sin_claude_code_se_ven_los_de_opencode_y_solo_se_ofrece_opencode(self):
        self.de_opencode()
        self.maquina.faltan = {"claude"}
        for mas in ("", "&parcial=1"):  # también a una aplicación de antes: la lista está entera
            estado, datos = self.pedir("GET", f"/api/agentes?nombre=Demo{mas}")
            self.assertEqual((estado, [a["id"] for a in datos["agentes"]], datos["fallos"]), (200, ["0a1b2c3d"], []), datos)
        self.assertEqual([(m["herramienta"], m["defecto"]) for m in datos["modelos"]], [("opencode", True)])

    def test_sin_claude_code_opencode_lanza_agentes(self):
        self.maquina.faltan = {"claude"}
        self.maquina.responder(["systemctl", "--user", "is-active"], servicios.Resultado(0, "active\n", ""))
        estado, datos = self.lanzar(herramienta="opencode")
        self.assertEqual((estado, datos["id"]), (200, "0a1b2c3d"), datos)
        self.assertEqual([a["herramienta"] for a in datos["agentes"]], ["opencode"])

    def test_con_la_que_no_esta_no_se_lanza_y_se_dice_por_que(self):
        for falta, herramienta, nombre in (("claude", "claude-code", "Claude Code"), ("opencode", "opencode", "OpenCode")):
            self.maquina.faltan = {falta}
            self.assertEqual(self.lanzar(herramienta=herramienta), (409, {"error": self.FALTA.format(nombre)}))
        self.assertEqual(self.maquina.lanzadas(["claude", "--bg"]) + self.maquina.lanzadas(["systemd-run"]), [])

    def test_sin_ninguna_no_hay_error_ni_con_que_lanzar(self):
        self.maquina.faltan, self.panel.otras = {"claude"}, {}
        self.panel.no_disponibles = {"opencode": "Falta el modelo."}
        estado, datos = self.pedir("GET", "/api/agentes?nombre=Demo&parcial=1")
        self.assertEqual((estado, datos["agentes"], datos["fallos"], datos["modelos"]), (200, [], [], []))
        self.assertEqual(self.lanzar(herramienta="claude-code"), (409, {"error": f"{self.FALTA.format('Claude Code')} Falta el modelo."}))
        self.assertEqual(self.pedir("GET", "/api/baja?nombre=Demo")[1]["impedimentos"], [])

    def test_si_se_instala_o_se_desinstala_con_managents_abierto_se_nota(self):
        herramientas = lambda: list(dict.fromkeys(m["herramienta"] for m in self.pedir("GET", "/api/agentes?nombre=Demo")[1]["modelos"]))
        for faltan, quedan in (({"claude"}, ["opencode"]), (set(), ["claude-code", "opencode"]), ({"opencode"}, ["claude-code"])):
            self.maquina.faltan = faltan
            self.assertEqual(herramientas(), quedan)

    def test_la_que_esta_y_no_se_deja_ejecutar_sigue_siendo_un_fallo(self):
        for error, esta in (
            (PermissionError(13, "Permission denied"), None),  # sin permiso de ejecución, `shutil.which` tampoco lo da
            (FileNotFoundError(2, "No such file or directory"), "/usr/bin/claude"),  # se instala justo entonces, o le falta su intérprete
        ):
            self.panel.herramienta.encargado.buscar = lambda programa: esta
            self.maquina.responder(["claude", "agents"], error)
            _, datos = self.pedir("GET", "/api/agentes?nombre=Demo&parcial=1")
            self.assertEqual([fallo["herramienta"] for fallo in datos["fallos"]], ["claude-code"])
            self.assertEqual(self.lanzar(herramienta="opencode")[0], 500)

    def test_con_los_programas_de_un_path_de_verdad(self):
        carpeta = self.configuracion.datos.parent / "bin"
        carpeta.mkdir()
        claude = carpeta / "claude"
        with mock.patch.dict(os.environ, {"PATH": str(carpeta)}):
            panel = servidor.Panel(self.configuracion)
            self.addCleanup(panel.vigia.parar)
            sale = lambda: {clave: panel.agentes("Demo")[clave] and True for clave in ("agentes", "fallos", "modelos")}
            self.assertEqual(sale(), {"agentes": [], "fallos": [], "modelos": []})
            claude.write_text("#!/bin/sh\necho '[]'\n", encoding="utf-8")
            claude.chmod(0o755)
            self.assertEqual(sale(), {"agentes": [], "fallos": [], "modelos": True})
            claude.write_text("#!/bin/sh\necho rota >&2\nexit 1\n", encoding="utf-8")
            with self.assertRaisesRegex(servidor.Fallo, "rota"):
                sale()

    def test_el_agente_que_dejo_claude_code_sale_y_ocupa_su_tarea(self):
        self.dejado_por_claude()
        self.maquina.faltan = {"claude"}
        _, datos = self.pedir("GET", "/api/agentes?nombre=Demo&parcial=1")
        (agente,) = datos["agentes"]
        self.assertEqual(datos["fallos"], [])
        for dicho in (self.FALTA.format("Claude Code"), f"git worktree remove .claude/worktrees/{self.WORKTREE}"):
            self.assertIn(dicho, agente["nombre"])
        self.assertEqual(
            {clave: agente[clave] for clave in ("id", "herramienta", "tarea", "rama_de_su_tarea", "estado", "vivo", "adjuntable", "desde")},
            {"id": self.CORTO, "herramienta": "claude-code", "tarea": "Tercera, para el agente", "rama_de_su_tarea": f"worktree-{self.WORKTREE}",
             "estado": "desconocido", "vivo": False, "adjuntable": False, "desde": "2026-12-20T09:00:00.000Z"},
        )
        self.assertEqual(self.lanzar(herramienta="opencode")[0], 409)
        # Quitado a mano su worktree, como dice, se acabó.
        self.worktree.rmdir()
        self.assertEqual(self.pedir("GET", "/api/agentes?nombre=Demo")[1]["agentes"], [])
        self.assertEqual(self.lanzar(herramienta="opencode")[0], 200)

    def test_de_un_worktree_solo_cuenta_el_ultimo_agente(self):
        self.dejado_por_claude(identificador="bbbbbbbb", lanzado="2026-12-20T10:00:00+01:00")
        self.dejado_por_claude(identificador="aaaaaaaa", lanzado="2026-12-20T09:30:00Z")
        self.maquina.faltan = {"claude"}
        salen = lambda: [a["id"] for a in self.pedir("GET", "/api/agentes?nombre=Demo")[1]["agentes"]]
        self.assertEqual(salen(), ["aaaaaaaa"])
        self.dejado_por_claude(identificador="cccccccc", lanzado="2026-12-21T09:30:00Z", herramienta="opencode")
        self.assertEqual(salen(), [])

    def test_el_que_dejo_claude_code_con_tope_puede_estar_en_marcha_y_no_se_borra_el_proyecto(self):
        self.maquina.faltan = {"claude"}
        baja = lambda: self.pedir("GET", "/api/baja?nombre=Demo")[1]
        for tope in ("managents-tope-cb35fa6e.timer", "managents-tope-cb35fa6e-0a1b2c3d.timer"):  # también el renovado
            self.dejado_por_claude(tope=tope)
            self.assertIn("Tiene un agente en marcha: «Tercera, para el agente». Páralo antes.", baja()["impedimentos"], tope)
        self.dejado_por_claude(tope="managents-tope-aaaaaaaa.timer")  # el de otro
        datos = baja()
        self.assertEqual(datos["impedimentos"], [])
        self.assertTrue(any(self.FALTA.format("Claude Code") in aviso for aviso in datos["avisos"]), datos["avisos"])
        # Si systemd no lo dice, no se sabe.
        self.maquina.responder(["systemctl", "--user", "list-units"], servicios.Resultado(1, "", "Failed to connect to bus"))
        self.assertTrue(any("Failed to connect to bus" in uno for uno in baja()["impedimentos"]))

    def test_sin_opencode_sus_agentes_siguen_saliendo_y_se_paran_pero_no_se_adjuntan(self):
        self.panel.otras = {}  # como lo deja `detectar` al arrancar sin él
        (self.panel.sin_usar[0].encargado.ejecutar, self.panel.sin_usar[0].encargado.buscar) = (self.maquina.ejecutar, self.maquina.buscar)
        self.panel.sin_usar[0].encargado.datos = self.datos_opencode
        self.assertEqual([h.nombre for h in self.panel._con_agentes()], ["claude-code"])
        self.de_opencode(estado="active", fin=None)
        self.maquina.faltan = {"opencode"}
        _, datos = self.pedir("GET", "/api/agentes?nombre=Demo")
        self.assertEqual([(a["id"], a["estado"]) for a in datos["agentes"] if a["herramienta"] == "opencode"], [("0a1b2c3d", "trabajando")])
        self.assertEqual({m["herramienta"] for m in datos["modelos"]}, {"claude-code"})
        self.assertIn("Tiene un agente en marcha: «Tercera, para el agente». Páralo antes.", self.pedir("GET", "/api/baja?nombre=Demo")[1]["impedimentos"])
        self.assertEqual(self.lanzar(herramienta="opencode"), (409, {"error": self.FALTA.format("OpenCode")}))
        activa, parada = servicios.Resultado(0, "active\n", ""), servicios.Resultado(3, "inactive\n", "")
        self.maquina.responder(["systemctl", "--user", "is-active"], [activa, parada])
        self.assertEqual(self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "parar", "id": "0a1b2c3d"})[0], 200)
        estado, datos = self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "adjuntar", "id": "0a1b2c3d"})
        self.assertEqual(estado, 500)
        self.assertIn(self.FALTA.format("OpenCode"), datos["error"])

    def test_el_vigia_no_se_queda_preguntando_por_la_que_no_esta(self):
        self.maquina.faltan = {"claude"}
        vigia = self.panel.vigia_de_agentes
        vigia.primera_vuelta()
        self.assertIsNone(vigia.pausa())

    def test_si_una_no_contesta_no_se_borra_el_proyecto(self):
        for _, _, motivo in self.cada_una_falla():
            _, datos = self.pedir("GET", "/api/baja?nombre=Demo")
            self.assertTrue(any(motivo in uno for uno in datos["impedimentos"]), datos["impedimentos"])

    def test_si_una_no_contesta_se_puede_con_los_de_la_otra_y_de_los_suyos_se_dice_que_no_se_sabe(self):
        for falla, contesta, motivo in self.cada_una_falla():
            estado, datos = self.pedir("GET", f"/api/informe?nombre=Demo&id={self.SUYO[contesta]}")
            self.assertEqual(estado, 200, datos)
            # Sin la lista entera, no se manda una a medias como si lo fuera.
            cuerpo = {"proyecto": "Demo", "accion": "nombrar", "id": self.SUYO[contesta], "nombre": "Otro"}
            self.assertEqual(self.pedir("POST", "/api/agente", cuerpo), (200, {"agentes": None}))
            estado, datos = self.pedir("GET", f"/api/informe?nombre=Demo&id={self.SUYO[falla]}")
            self.assertEqual(estado, 500, "«no tiene ese agente» no es verdad")
            self.assertIn(motivo, datos["error"])

    def test_se_avisa_del_que_acaba_aunque_la_otra_no_conteste_y_no_se_pierde_el_de_esa(self):
        self.panel.avisos = mock.Mock()
        self.de_opencode(estado="active", fin=None)
        vigia = self.panel.vigia_de_agentes
        vigia.primera_vuelta()
        orden, resultado, _ = self.FALLOS["opencode"]
        self.maquina.responder(orden, resultado)
        self.maquina.responder(["claude", "agents"], servicios.Resultado(0, json.dumps([{**self.de_claude, "state": "done"}]), ""))
        vigia.paso()
        avisado = lambda: [llamada.args[1]["id"] for llamada in self.panel.avisos.de_agente.call_args_list]
        self.assertEqual(avisado(), [self.CORTO])
        (self.carpeta / "0a1b2c3d" / "fin").write_text("success exited 0\n", encoding="utf-8")
        self.maquina.responder(orden, servicios.Resultado(3, "inactive\n", ""))
        vigia.paso()
        self.assertEqual(avisado(), [self.CORTO, "0a1b2c3d"])

    def test_se_elige_la_herramienta_con_el_modelo_y_por_defecto_la_de_siempre(self):
        self.configuracion.modelo_agente = "sonnet"
        _, datos = self.pedir("GET", "/api/agentes?nombre=Demo")
        self.assertEqual(
            [(m["id"], m["herramienta"], m["defecto"]) for m in datos["modelos"]],
            [("fable", "claude-code", False), ("opus", "claude-code", False), ("sonnet", "claude-code", True),
             ("haiku", "claude-code", False), (None, "opencode", False)],
        )
        self.assertEqual(datos["modelos"][-1]["nombre"], MODELO)

    def test_lanzar_con_opencode_lo_lanza_opencode_y_lo_apunta(self):
        self.maquina.responder(["systemctl", "--user", "is-active"], servicios.Resultado(0, "active\n", ""))
        estado, datos = self.lanzar(herramienta="opencode")
        self.assertEqual((estado, datos["id"], datos["modelo"]), (200, "0a1b2c3d", MODELO))
        (orden,) = [paso["orden"] for paso in self.maquina.lanzadas(["systemd-run"])]
        self.assertIn("--unit=managents-opencode-0a1b2c3d", orden)
        self.assertEqual(self.maquina.lanzadas(["claude", "--bg"]), [])
        apunte = informe.leer_apunte(self.configuracion.datos, "0a1b2c3d")
        self.assertEqual((apunte["herramienta"], apunte["modelo"], apunte["tarea"]), ("opencode", MODELO, "Tercera, para el agente"))
        self.assertEqual([a["herramienta"] for a in datos["agentes"]], ["opencode", "claude-code"])

    def test_si_managents_se_cae_con_el_de_opencode_ya_en_marcha_se_sabe_que_tarea_lleva(self):
        class SeCae(BaseException):
            pass

        self.maquina.responder(["systemctl", "--user", "is-active"], servicios.Resultado(0, "active\n", ""))
        with mock.patch.object(informe, "apuntar", side_effect=SeCae), self.assertRaises(SeCae):
            self.panel.lanzar_agente("Demo", self.linea, self.AUTO, herramienta="opencode")
        self.assertIsNone(informe.leer_apunte(self.configuracion.datos, "0a1b2c3d"))
        self.pedir("GET", "/api/agentes?nombre=Demo")
        apunte = informe.leer_apunte(self.configuracion.datos, "0a1b2c3d")
        self.assertEqual((apunte["herramienta"], apunte["tarea"]), ("opencode", "Tercera, para el agente"))
        self.assertIn(self.WORKTREE, apunte["afirmaciones"])

    def test_si_no_se_puede_apuntar_el_de_opencode_no_se_lanza_y_no_deja_nada(self):
        with mock.patch.object(informe, "apuntar_lanzamiento", side_effect=OSError("disco lleno")):
            estado, datos = self.lanzar(herramienta="opencode")
        self.assertEqual((estado, self.maquina.lanzadas(["systemd-run"])), (500, []))
        self.assertIn("disco lleno", datos["error"])
        self.assertFalse((self.carpeta / "0a1b2c3d").exists())

    def test_sin_decir_herramienta_lo_lanza_la_de_siempre(self):
        estado, _ = self.lanzar()
        self.assertEqual(estado, 200)
        self.assertEqual(len(self.maquina.lanzadas(["claude", "--bg"])), 1)
        # Los únicos `systemd-run` son los topes de Claude Code: el provisional y el suyo.
        provisional, suyo = [p["orden"][4] for p in self.maquina.lanzadas(["systemd-run"])]
        self.assertTrue(provisional.startswith("--unit=managents-tope-auto-tercera-para-el-agente-c77654-"), provisional)
        self.assertEqual(suyo, f"--unit=managents-tope-{self.CORTO}")

    def test_con_opencode_no_se_elige_otro_modelo(self):
        estado, datos = self.lanzar(herramienta="opencode", modelo="sonnet")
        self.assertEqual((estado, datos["error"]), (400, "Ese modelo no está entre los que puede usar el agente."))
        self.assertEqual(self.maquina.lanzadas(["systemd-run"]), [])

    def test_una_herramienta_que_no_lanza_agentes_no(self):
        estado, datos = self.lanzar(herramienta="codex")
        self.assertEqual((estado, datos["error"]), (400, "Esa herramienta no lanza agentes en este equipo."))

    def test_parar_uno_de_opencode_lo_para_su_unidad(self):
        self.de_opencode(estado="active", fin=None)
        activa, parada = servicios.Resultado(0, "active\n", ""), servicios.Resultado(3, "inactive\n", "")
        self.maquina.responder(["systemctl", "--user", "is-active"], [activa, parada])
        estado, _ = self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "parar", "id": "0a1b2c3d"})
        self.assertEqual(estado, 200)
        self.assertEqual(len(self.maquina.lanzadas(["systemctl", "--user", "kill", "--signal=KILL", "managents-opencode-0a1b2c3d"])), 1)
        self.assertEqual(self.maquina.lanzadas(["claude", "stop"]), [])
        self.assertTrue(informe.leer_apunte(self.configuracion.datos, "0a1b2c3d")["parado_a_mano"])

    def test_uno_de_opencode_que_sigue_en_marcha_no_consta_como_parado(self):
        self.de_opencode(estado="active", fin=None)
        with mock.patch.object(servidor, "ESPERA_DE_PARADA", 0):
            estado, datos = self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "parar", "id": "0a1b2c3d"})
        self.assertEqual((estado, informe.leer_apunte(self.configuracion.datos, "0a1b2c3d")["parado_a_mano"]), (500, None))
        self.assertIn("sigue en marcha", datos["error"])

    def test_por_que_paro_lo_dice_systemd_y_no_lo_que_duro(self):
        """Uno que falla al filo del tope no lo paró el tope, ni nadie si falló mientras se le paraba."""
        por_el_tope, a_mano = "la paró el tope de 30 min", "la pararon desde el panel"
        por_un_fallo, solo = "se paró sola por un fallo", "se paró sin que nadie la parara"
        self.de_opencode()
        ms = int(DESDE * 1000)
        poner_partes(self.datos_opencode, [("m1", "assistant", ms, ms + 1000, {"type": "text", "text": "Voy."})])
        fin = self.carpeta / "0a1b2c3d" / "fin"
        for resultado, minutos, parado, dice, en_la_lista in (
            ("exit-code exited 1\n", 29.5, None, por_un_fallo, "fallo"),
            ("exit-code exited 1\n", 10, "2026-12-21T17:30:00+01:00", por_un_fallo, "fallo"),
            ("signal killed KILL\n", 10, "2026-12-21T17:30:00+01:00", a_mano, "panel"),
            ("timeout killed KILL\n", 30.1, None, por_el_tope, "tope"),
            ("timeout killed KILL\n", 30.1, "2026-12-21T17:21:00+01:00", por_el_tope, "tope"),
            ("timeout killed KILL\n", 10, None, solo, "nadie"),  # al apagar el equipo tampoco se para con SIGTERM
        ):
            with self.subTest(resultado=resultado, minutos=minutos, parado=parado):
                fin.write_text(resultado, encoding="utf-8")
                os.utime(fin, (DESDE + minutos * 60,) * 2)
                informe.anotar_parada(self.configuracion.datos, "0a1b2c3d", parado)
                self.assertIn(dice, self.pedir("GET", "/api/informe?nombre=Demo&id=0a1b2c3d")[1]["informe"])
                self.assertEqual(self.suyo()["paro"], en_la_lista)

    def test_si_no_se_entiende_como_acabo_hay_lista_e_informe_y_cuenta_lo_que_consta(self):
        self.de_opencode()
        ms = int(DESDE * 1000)
        poner_partes(self.datos_opencode, [("m1", "assistant", ms, ms + 1000, {"type": "text", "text": "Voy."})])
        fin = self.carpeta / "0a1b2c3d" / "fin"
        fin.write_bytes(FIN_ROTO)
        os.utime(fin, (DESDE + 600,) * 2)
        informe.anotar_parada(self.configuracion.datos, "0a1b2c3d", "2026-12-21T17:30:00+01:00")
        self.assertEqual(self.suyo()["estado"], "parado")
        self.assertIn("la pararon desde el panel", self.pedir("GET", "/api/informe?nombre=Demo&id=0a1b2c3d")[1]["informe"])

    def test_su_registro_y_su_informe_salen_de_su_base(self):
        self.de_opencode()
        ms = int(DESDE * 1000)
        poner_partes(self.datos_opencode, [
            ("msg_1", "assistant", ms + 1000, ms + 1000, {"type": "tool", "tool": "skill", "state": {"status": "completed", "input": {"name": "escribir-y-verificar-codigo"}}}),
            ("msg_1", "assistant", ms + 2000, ms + 3000,
             {"type": "tool", "tool": "bash", "state": {"status": "completed", "input": {"command": "python3 -m unittest"}, "metadata": {"output": "OK", "exit": 0}}}),
            ("msg_1", "assistant", ms + 4000, ms + 4000, {"type": "step-finish", "reason": "stop", "cost": 0.3}),
        ])
        _, datos = self.pedir("GET", "/api/agente?nombre=Demo&id=0a1b2c3d")
        self.assertIn("▸ bash: python3 -m unittest", datos["registro"])
        _, datos = self.pedir("GET", "/api/informe?nombre=Demo&id=0a1b2c3d")
        self.assertIn("- **Skills que cargó:** `escribir-y-verificar-codigo`", datos["informe"])
        self.assertIn("- **Órdenes:** 1; todas acabaron con código 0.", datos["informe"])
        self.assertIn("Terminó su turno solo.", datos["informe"])

    def test_borrar_uno_de_opencode_quita_su_worktree_y_su_conversacion(self):
        self.de_opencode()
        self.worktree.mkdir(parents=True)
        refs = f"refs/heads/worktree-{self.WORKTREE}\nrefs/heads/main\n"
        self.maquina.responder(["git", "-C", str(self.repo), "for-each-ref"], servicios.Resultado(0, refs, ""))
        estado, _ = self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "borrar", "id": "0a1b2c3d"})
        self.assertEqual(estado, 200)
        self.assertEqual(len(self.maquina.lanzadas(["git", "-C", str(self.repo), "worktree", "remove"])), 1)
        self.assertEqual([p["orden"] for p in self.maquina.lanzadas(["opencode"])], [["opencode", "session", "delete", SES]])
        self.assertEqual(self.maquina.lanzadas(["claude", "rm"]), [])
        self.assertFalse((self.carpeta / "0a1b2c3d").exists())
        libro = (self.configuracion.datos / "libro.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertIn(("Demo", "opencode", SES, 0.3), [(l["p"], l["h"], l["s"], l["c"]) for l in map(json.loads, libro)])

    # ---- Con su `agente.json` ilegible ----

    def ilegible(self, sabido=True, **mas):
        """El de `de_opencode`, sin poder leer su fichero. `sabido`: ManAgents apuntó aparte de qué tarea es."""
        self.de_opencode(**mas)
        if sabido:
            self.apuntar_lanzamiento("Demo")
        self.fichero = self.carpeta / "0a1b2c3d" / "agente.json"
        self.fichero.chmod(0)

    def apuntar_lanzamiento(self, proyecto):
        informe.apuntar(self.configuracion.datos, "0a1b2c3d", {
            "proyecto": proyecto, "herramienta": "opencode", "tarea": "Tercera, para el agente", "tope": 30,
            "informe": str(self.notas / "Informes" / f"2026-12-21-1720-{self.WORKTREE}.md"),
        })

    def otro_proyecto(self):
        notas, repo = self.notas.with_name("Otro"), self.repo.with_name("Otro")
        notas.mkdir()
        repo.mkdir()
        (notas / "Ficha.md").write_text(FICHA.replace("Demo", "Otro").format(ruta=repo), encoding="utf-8")

    def suyo(self, proyecto="Demo"):
        estado, datos = self.pedir("GET", f"/api/agentes?nombre={proyecto}&parcial=1")
        self.assertEqual((estado, datos["fallos"]), (200, []), datos)
        return next((agente for agente in datos["agentes"] if agente["id"] == "0a1b2c3d"), None)

    @NO_ES_ROOT
    def test_el_ilegible_sale_con_el_motivo_y_con_lo_que_managents_apunto_de_el(self):
        self.ilegible(estado="active", fin=None)
        agente = self.suyo()
        for dicho in (str(self.fichero), "Permission denied"):
            self.assertIn(dicho, agente["nombre"])
        self.assertEqual(
            {clave: agente[clave] for clave in ("tarea", "rama", "rama_de_su_tarea", "estado", "vivo", "adjuntable", "sesion")},
            {"tarea": "Tercera, para el agente", "rama": f"worktree-{self.WORKTREE}", "rama_de_su_tarea": f"worktree-{self.WORKTREE}",
             "estado": "trabajando", "vivo": True, "adjuntable": False, "sesion": None},
        )

    @NO_ES_ROOT
    def test_el_ilegible_sale_solo_en_su_proyecto_o_en_todos_si_no_se_sabe_cual_es(self):
        self.otro_proyecto()
        self.ilegible()
        self.assertTrue(self.suyo())
        self.assertIsNone(self.suyo("Otro"))
        self.apuntar_lanzamiento("Uno que ya no se llama así")
        self.assertTrue(self.suyo() and self.suyo("Otro"))
        informe._apunte(self.configuracion.datos, "0a1b2c3d").unlink()
        for agente in (self.suyo(), self.suyo("Otro")):
            self.assertEqual((agente["tarea"], agente["rama"], agente["rama_de_su_tarea"]), ("", None, None))

    @NO_ES_ROOT
    def test_la_rama_del_ilegible_no_se_deduce_de_su_tarea(self):
        self.ilegible(sabido=False)
        informe.apuntar(self.configuracion.datos, "0a1b2c3d", {"proyecto": "Demo", "tarea": "Tercera, para el agente"})
        agente = self.suyo()
        self.assertEqual((agente["tarea"], agente["rama"]), ("Tercera, para el agente", None))

    @NO_ES_ROOT
    def test_con_el_ilegible_no_se_lanza_otro_en_su_tarea(self):
        self.ilegible()
        for herramienta in ("claude-code", "opencode"):
            estado, datos = self.lanzar(herramienta=herramienta)
            self.assertEqual((estado, datos["error"]), (409, "Esa tarea ya tiene un agente. Para lanzar otro, borra antes ese."))

    @NO_ES_ROOT
    def test_sin_saber_la_tarea_del_ilegible_lo_impide_el_worktree_que_dejo(self):
        self.ilegible(sabido=False)
        self.worktree.mkdir(parents=True)
        for herramienta in ("claude-code", "opencode"):
            estado, datos = self.lanzar(herramienta=herramienta)
            self.assertEqual(estado, 500, datos)
            self.assertIn(f"el worktree de un agente anterior ({self.worktree})", datos["error"])
        self.assertEqual(self.maquina.lanzadas(["claude", "--bg"]) + self.maquina.lanzadas(["systemd-run"]), [])

    @NO_ES_ROOT
    def test_en_marcha_el_ilegible_impide_borrar_el_proyecto_y_se_puede_parar(self):
        self.ilegible(sabido=False, estado="active", fin=None)
        impedimentos = self.pedir("GET", "/api/baja?nombre=Demo")[1]["impedimentos"]
        self.assertIn("Tiene un agente en marcha: «0a1b2c3d». Páralo antes.", impedimentos)
        activa, parada = servicios.Resultado(0, "active\n", ""), servicios.Resultado(3, "inactive\n", "")
        self.maquina.responder(["systemctl", "--user", "is-active"], [activa, parada])
        self.assertEqual(self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "parar", "id": "0a1b2c3d"})[0], 200)
        self.assertEqual(len(self.maquina.lanzadas(["systemctl", "--user", "kill", "--signal=KILL", "managents-opencode-0a1b2c3d"])), 1)

    @NO_ES_ROOT
    def test_del_ilegible_no_se_hace_un_informe_sin_lo_que_falta(self):
        self.ilegible()
        with mock.patch.object(self.panel, "_informe") as hacerlo:  # tampoco se intenta en cada consulta
            self.suyo()
        hacerlo.assert_not_called()
        borrador = informe.borrador(self.configuracion.datos, "0a1b2c3d")
        for metodo, ruta, cuerpo in (
            ("GET", "/api/informe?nombre=Demo&id=0a1b2c3d", None),
            ("GET", "/api/agente?nombre=Demo&id=0a1b2c3d", None),
            ("POST", "/api/agente", {"proyecto": "Demo", "accion": "conservar", "id": "0a1b2c3d"}),
        ):
            with self.subTest(ruta=ruta, metodo=metodo):
                estado, datos = self.pedir(metodo, ruta, cuerpo)
                self.assertEqual(estado, 500, datos)
                self.assertIn(str(self.fichero), datos["error"])
        self.assertFalse(borrador.exists())
        self.assertFalse((self.notas / "Informes").exists())
        self.fichero.chmod(0o600)
        self.suyo()
        hecho = borrador.read_text(encoding="utf-8")
        self.fichero.chmod(0)
        self.assertEqual(self.pedir("GET", "/api/informe?nombre=Demo&id=0a1b2c3d")[0], 200)
        # El que ya había se enseña, pero ni se conserva sin su registro ni se aprueba lo que hizo.
        for accion, codigo in (("conservar", 500), ("fusionar", 409)):
            estado, datos = self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": accion, "id": "0a1b2c3d", "commit": BASE})
            self.assertEqual(estado, codigo, datos)
            self.assertIn(str(self.fichero), datos["error"])
        self.assertEqual(borrador.read_text(encoding="utf-8"), hecho)

    @NO_ES_ROOT
    def test_borrar_el_ilegible_solo_si_se_sabe_su_worktree(self):
        self.ilegible(sabido=False)
        self.worktree.mkdir(parents=True)
        refs = f"refs/heads/worktree-{self.WORKTREE}\nrefs/heads/main\n"
        self.maquina.responder(["git", "-C", str(self.repo), "for-each-ref"], servicios.Resultado(0, refs, ""))
        borrar = lambda: self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "borrar", "id": "0a1b2c3d"})
        estado, datos = borrar()
        self.assertEqual((estado, self.fichero.exists()), (409, True), datos)
        self.assertIn("no se sabe cuál es su worktree", datos["error"])
        self.apuntar_lanzamiento("Demo")
        self.assertEqual(borrar()[0], 200)
        self.assertEqual([p["orden"][-1] for p in self.maquina.lanzadas(["git", "-C", str(self.repo), "worktree", "remove"])], [str(self.worktree)])
        self.assertEqual([p["orden"] for p in self.maquina.lanzadas(["opencode"])], [["opencode", "session", "delete", SES]])
        self.assertFalse(self.fichero.parent.exists())

    @NO_ES_ROOT
    def test_borrar_el_ilegible_no_quita_el_worktree_de_otro_agente(self):
        self.ilegible()
        otro = {**self.de_claude, "state": "done", "cwd": str(self.worktree), "name": "auto · Demo · Tercera, para el agente"}
        self.maquina.responder(["claude", "agents"], servicios.Resultado(0, json.dumps([otro]), ""))
        refs = f"refs/heads/worktree-{self.WORKTREE}\nrefs/heads/main\n"
        self.maquina.responder(["git", "-C", str(self.repo), "for-each-ref"], servicios.Resultado(0, refs, ""))
        self.worktree.mkdir(parents=True)
        estado, datos = self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "borrar", "id": "0a1b2c3d"})
        self.assertEqual((estado, self.fichero.exists()), (409, True), datos)
        self.assertIn("no se sabe cuál es su worktree", datos["error"])
        self.assertEqual(self.maquina.lanzadas(["git", "-C", str(self.repo), "worktree", "remove"]), [])

    def test_el_coste_de_sus_agentes_va_al_libro_sin_salir_en_la_lista(self):
        _, datos = self.pedir("GET", "/api/proyecto?nombre=Demo")
        self.assertNotIn(SES, [s["id"] for s in datos["sesiones"]])
        libro = (self.configuracion.datos / "libro.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertIn(("Demo", "opencode", SES, 0.3), [(l["p"], l["h"], l["s"], l["c"]) for l in map(json.loads, libro)])


if __name__ == "__main__":
    unittest.main()
