"""Aprobar y fusionar la rama de un agente: con git de verdad y un GitHub que contesta con la forma del real."""
import http.server
import json
import os
import socket
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from managents import fusion, guardian, puerta, servicios

AGENTE = "cb35fa6e"
RAMA = "worktree-auto-cola"
SIN_RED = servicios.Resultado(1, "", 'Post "https://api.github.com/graphql": dial tcp: connect: connection refused')


def comprobacion(conclusion="SUCCESS", nombre="Pruebas", flujo="CI"):
    estado = "COMPLETED" if conclusion else "IN_PROGRESS"
    return {"__typename": "CheckRun", "name": nombre, "workflowName": flujo, "status": estado, "conclusion": conclusion}


def de_la(ejecucion, una, empezada="2026-12-23T13:40:04Z"):
    """Esa comprobación, de esa ejecución de su flujo."""
    return una | {"detailsUrl": f"https://github.com/yo/demo/actions/runs/{ejecucion}/job/1", "startedAt": empezada}


class Veredicto(unittest.TestCase):
    def test_solo_es_bien_si_alguna_ha_pasado_y_ninguna_falla_ni_falta(self):
        for esperado, conclusiones in (
            ("bien", ["SUCCESS", "SKIPPED", "NEUTRAL"]), ("nada", []), ("nada", ["SKIPPED"]),
            ("pendiente", ["SUCCESS", ""]), ("mal", ["SUCCESS", "FAILURE"]), ("mal", ["CANCELLED", "FAILURE"]),
            ("cancelada", ["CANCELLED", "SUCCESS"]), ("cancelada", ["CANCELLED", ""]),
            ("mal", ["TIMED_OUT"]), ("mal", ["ACTION_REQUIRED", "SUCCESS"]), ("mal", ["STALE"]),
        ):
            with self.subTest(conclusiones):
                self.assertEqual(fusion.veredicto([comprobacion(una) for una in conclusiones])[0], esperado)

    def test_entiende_los_estados_sueltos_de_otros_servicios(self):
        for esperado, dicho in (("bien", "SUCCESS"), ("mal", "FAILURE"), ("mal", "ERROR"), ("pendiente", "PENDING"), ("pendiente", "EXPECTED")):
            with self.subTest(dicho):
                self.assertEqual(fusion.veredicto([{"__typename": "StatusContext", "context": "otro/ci", "state": dicho}])[0], esperado)

    def test_una_cancelada_que_se_repite_en_otra_ejecucion_no_cuenta(self):
        cancelada = de_la(51346256788, comprobacion("CANCELLED"), "2026-12-23T13:40:20Z")  # en cola: «empieza» al cancelarla
        sin_desplegar = de_la(51346256788, comprobacion("CANCELLED", "Pruebas ${{ matrix.python }} (x64)"))
        for esperado, comprobaciones in (
            ("bien", [cancelada, de_la(51346259500, comprobacion())]),
            ("bien", [de_la(51346259500, comprobacion()), cancelada]),
            ("pendiente", [cancelada, de_la(51346259500, comprobacion(""), None)]),
            ("mal", [cancelada, de_la(51346259500, comprobacion("FAILURE"))]),
            ("cancelada", [cancelada, de_la(51346259500, comprobacion("CANCELLED"))]),
            ("bien", [sin_desplegar, de_la(51346259500, comprobacion(nombre="Pruebas 3.14 (x64)"))]),
            ("cancelada", [sin_desplegar, de_la(51346259500, comprobacion(nombre="Pruebas 3.14 (arm)"))]),
        ):
            with self.subTest(esperado, comprobaciones=comprobaciones):
                self.assertEqual(fusion.veredicto(comprobaciones)[0], esperado)

    def test_una_cancelada_sin_repetir_si_cuenta(self):
        cancelada = de_la(20, comprobacion("CANCELLED"))
        for porque, otra in (
            ("la buena es de antes", de_la(10, comprobacion(), "2026-12-23T14:00:00Z")),
            ("otra con su nombre en la misma ejecución", de_la(20, comprobacion(), "2026-12-23T14:00:00Z")),
            ("otra comprobación", de_la(30, comprobacion(nombre="Lint"))),
            ("otro flujo", de_la(30, comprobacion(flujo="Otro"))),
            ("la de después se la saltó", de_la(30, comprobacion("SKIPPED"))),
        ):
            with self.subTest(porque):
                self.assertEqual(fusion.veredicto([cancelada, otra]), ("cancelada", ["Pruebas"]))

    def test_un_nombre_sin_nada_fijo_no_casa_con_cualquiera(self):
        sin_nombre = de_la(1, comprobacion("CANCELLED", "${{ matrix.nombre }}"))
        self.assertEqual(fusion.veredicto([sin_nombre, de_la(2, comprobacion(nombre="Lint"))])[0], "cancelada")

    def test_un_fallo_no_se_tapa_con_otra_ejecucion(self):
        self.assertEqual(fusion.veredicto([de_la(1, comprobacion("FAILURE")), de_la(2, comprobacion())]), ("mal", ["Pruebas"]))

    def test_dice_cuales(self):
        self.assertEqual(fusion.veredicto([comprobacion(), comprobacion("FAILURE", "Lint")]), ("mal", ["Lint"]))


class GitHub:
    """El remoto es un repo de git de verdad; las PR, un diccionario. Contesta a lo que pide `fusion`."""

    def __init__(self, remoto):
        self.remoto, self.pr, self.ordenes = remoto, None, []
        self.comprobaciones, self.estado, self.ejecuciones = [comprobacion()], "CLEAN", []
        self.fallos = {}  # («pr», «merge») → lo que contesta
        self.cola = False
        self.antes_de = {}  # («pr», «merge») → qué pasa justo antes
        self.quien = ("web-flow", True)

    def git(self, *orden):
        return subprocess.run(["git", "-C", str(self.remoto), *orden], capture_output=True, text=True, check=True).stdout.strip()

    def ejecutar(self, orden, directorio=None, espera=None, soltar=False):
        if orden[0] != "gh":
            hecho = subprocess.run(orden, cwd=directorio, capture_output=True, text=True, check=False)
            if "push" in orden:
                self.ordenes.append(("push",))
            return servicios.Resultado(hecho.returncode, hecho.stdout, hecho.stderr)
        clave = tuple(orden[1:3])
        self.ordenes.append(tuple(orden[1:]))
        self.antes_de.pop(clave, lambda: None)()
        if clave in self.fallos:
            return self.fallos[clave]
        contesta = getattr(self, "_".join(clave[:1] if clave[0] == "api" else clave).replace("-", "_"))(orden)
        return contesta if isinstance(contesta, servicios.Resultado) else servicios.Resultado(0, contesta if isinstance(contesta, str) else json.dumps(contesta), "")

    def cabeza(self):
        return self.pr.get("fija") or self.git("rev-parse", f"refs/heads/{RAMA}")

    def pr_list(self, orden):
        return [{"number": 7, "state": self.pr["state"], "headRefOid": self.cabeza(), "url": self.pr["url"]}] if self.pr else []

    def pr_create(self, orden):
        self.pr = {"state": "OPEN", "url": "https://github.com/yo/demo/pull/7", "titulo": orden[orden.index("--title") + 1], "cuerpo": orden[orden.index("--body") + 1]}
        return self.pr["url"] + "\n"

    def pr_view(self, orden):
        return {"number": 7, "state": self.pr["state"], "url": self.pr["url"], "headRefOid": self.cabeza(), "statusCheckRollup": self.comprobaciones,
                "mergeable": "CONFLICTING" if self.estado == "DIRTY" else "MERGEABLE", "mergeStateStatus": self.estado}

    def pr_update_branch(self, orden):
        self.mezclar(RAMA, "main")
        self.estado, self.comprobaciones = "BLOCKED", [comprobacion("")]
        return ""

    def mezclar(self, en, que, de_mas=None):
        """Mezcla dentro del remoto, sin carpeta de trabajo."""
        arbol = self.git("merge-tree", "--write-tree", en, de_mas or que).splitlines()[0]
        nuevo = self.git("-c", "user.name=G", "-c", "user.email=g@example.com", "commit-tree", arbol, "-p", en, "-p", que, "-m", "Merge")
        self.git("update-ref", f"refs/heads/{en}", nuevo)
        return nuevo

    def pr_merge(self, orden):
        if orden[orden.index("--match-head-commit") + 1] != self.cabeza():
            return servicios.Resultado(1, "", "Head branch was modified. Review and try the merge again.")
        if not self.cola:
            self.mezclar("main", RAMA)
            self.pr["state"] = "MERGED"
        return ""

    def run_list(self, orden):
        return self.ejecuciones

    def repo_view(self, orden):
        return {"mergeCommitAllowed": True, "squashMergeAllowed": True, "rebaseMergeAllowed": True}

    def api(self, orden):
        que = orden[2].removeprefix("repos/yo/demo/")
        if que.startswith("commits/"):
            padres = self.git("rev-list", "--parents", "-n", "1", que.removeprefix("commits/")).split()[1:]
            return {"parents": [{"sha": padre} for padre in padres], "committer": {"login": self.quien[0]}, "commit": {"verification": {"verified": self.quien[1]}}}
        de, a = que.removeprefix("compare/").split("...")
        dentro = subprocess.run(["git", "-C", str(self.remoto), "merge-base", "--is-ancestor", de, a], check=False).returncode == 0
        return {"status": "ahead" if dentro else "diverged"}

    def veces(self, *principio):
        return sum(orden[: len(principio)] == principio for orden in self.ordenes)


class ConRama(unittest.TestCase):
    CASO = puerta.SERVIDOR

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.raiz = Path(tmp.name)
        self.repo, remoto = self.raiz / "Demo", self.raiz / "remoto.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remoto)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        self.git("config", "user.name", "Demo")
        self.git("config", "user.email", "demo@example.com")
        self.git("remote", "add", "origin", str(remoto))
        self.base = self.commit("a.txt", "uno\n", "Base")
        self.git("push", "-q", "origin", "main")
        self.git("checkout", "-q", "-b", RAMA)
        self.commit("cola.py", "1\n", "La cola")
        self.punta = self.commit("cola.py", "2\n", "La cola, con su prueba")
        self.git("checkout", "-q", "main")
        self.github = GitHub(remoto)
        self.ahora, self.puerta, self.acabadas = 1000.0, None, []
        self.fusiones = self.otras()

    def otras(self):
        una = fusion.Fusiones(self.raiz / "datos", self.github.ejecutar, lambda _: self.puerta, self.acabadas.append, reloj=lambda: self.ahora)
        una.arrancar = lambda: None  # los pasos los da la prueba
        return una

    def git(self, *orden):
        return subprocess.run(["git", "-C", str(self.repo), *orden], capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, fichero, texto, asunto):
        (self.repo / fichero).write_text(texto, encoding="utf-8")
        self.git("add", fichero)
        self.git("commit", "-q", "-m", asunto)
        return self.git("rev-parse", "HEAD")

    def aprobar(self, commit=None, remoto="origin"):
        self.fusiones.empezar(AGENTE, "Demo", self.repo, RAMA, self.base, commit or self.punta, puerta.Situacion(self.CASO, "yo/demo", "main", remoto=remoto))

    def paso(self, pasan=15):
        self.ahora += pasan
        self.fusiones.paso(AGENTE)
        return self.fusiones.leer(AGENTE)

    def fallida(self, estado, motivo):
        self.assertEqual(estado["paso"], "fallida", estado)
        self.assertIn(motivo, estado["motivo"])
        self.assertEqual(self.github.veces("pr", "merge"), 0)
        self.assertEqual([una["paso"] for una in self.acabadas], ["fallida"])

    def en_main(self, commit):
        return subprocess.run(["git", "-C", str(self.github.remoto), "merge-base", "--is-ancestor", commit, "main"], check=False).returncode == 0


class ConGitHub(ConRama):
    def test_no_fusiona_hasta_que_pasa_la_ci(self):
        self.github.comprobaciones, self.github.estado = [comprobacion(), comprobacion("", "Lenta")], "BLOCKED"
        self.aprobar()
        for _ in range(3):
            estado = self.paso()
            self.assertEqual((estado["paso"], estado["esperando"], estado["pr"]["numero"]), ("pruebas", ["Lenta"], 7))
        self.assertEqual((self.github.veces("pr", "merge"), self.en_main(self.punta), self.acabadas), (0, False, []))
        self.github.comprobaciones, self.github.estado = [comprobacion(), comprobacion("", "Lenta") | {"status": "COMPLETED", "conclusion": "SUCCESS"}], "CLEAN"
        self.assertEqual(self.paso()["paso"], "fusionada")
        self.assertTrue(self.en_main(self.punta))
        self.assertEqual([una["paso"] for una in self.acabadas], ["fusionada"])
        (orden,) = [orden for orden in self.github.ordenes if orden[:2] == ("pr", "merge")]
        self.assertEqual(orden, ("pr", "merge", "7", "--merge", "--match-head-commit", self.punta, "-R", "github.com/yo/demo"))
        self.assertEqual(self.git("rev-parse", "origin/main"), self.github.git("rev-parse", "main"))
        self.assertEqual(self.git("rev-parse", "main"), self.base)  # la carpeta de la persona no se toca

    def test_todo_se_le_pide_al_servidor_del_repo(self):
        """Sin servidor, `gh` iría a github.com, donde puede haber otro repo que se llame igual."""
        for repo, servidor in (("ghe.empresa.test/yo/demo", "ghe.empresa.test"), ("yo/demo", "github.com")):
            with self.subTest(repo):
                self.setUp()
                self.fusiones.empezar(AGENTE, "Demo", self.repo, RAMA, self.base, self.punta, puerta.Situacion(self.CASO, repo, "main"))
                self.github.estado = "BEHIND"  # para que también la ponga al día y mire los commits
                self.paso()
                self.github.comprobaciones, self.github.estado = [comprobacion()], "CLEAN"
                self.paso()
                self.assertEqual(self.paso()["paso"], "fusionada")
                ordenes = [orden for orden in self.github.ordenes if orden != ("push",)]
                for orden in ordenes:
                    if orden[0] == "api":
                        self.assertEqual((orden[1].split("/")[:3], orden[2:]), (["repos", "yo", "demo"], ("--hostname", servidor)))
                    else:
                        self.assertIn(f"{servidor}/yo/demo", orden)
                self.assertLessEqual(
                    {("pr", "list"), ("pr", "create"), ("pr", "view"), ("pr", "update-branch"), ("pr", "merge"), ("run", "list"), ("repo", "view")},
                    {orden[:2] for orden in ordenes})
                self.assertIn("api", {orden[0] for orden in ordenes})

    def test_sube_y_se_pone_al_dia_por_el_remoto_de_github_aunque_no_sea_origin(self):
        self.git("remote", "rename", "origin", "github")
        self.git("update-ref", "-d", "refs/remotes/github/main")
        self.aprobar(remoto="github")
        self.assertEqual(self.paso()["paso"], "fusionada")
        self.assertTrue(self.en_main(self.punta))
        self.assertEqual(self.git("rev-parse", "github/main"), self.github.git("rev-parse", "main"))
        self.assertEqual(self.git("for-each-ref", "refs/remotes/origin"), "", "no deja en su repo un «origin» que no tiene")

    def test_una_apuntada_por_una_version_anterior_sigue_por_origin(self):
        self.aprobar()
        fichero = self.raiz / "datos" / "fusiones" / f"{AGENTE}.json"
        estado = json.loads(fichero.read_text())
        del estado["remoto"]
        fichero.write_text(json.dumps(estado))
        self.assertEqual(self.paso()["paso"], "fusionada")

    def test_si_la_ci_no_pasa_se_para_y_dice_cual(self):
        self.github.comprobaciones, self.github.estado = [comprobacion(), comprobacion("FAILURE", "Lint")], "UNSTABLE"
        self.aprobar()
        self.fallida(self.paso(), "La CI no ha pasado: Lint.")
        self.paso()
        self.assertEqual(len(self.acabadas), 1)  # un aviso, no uno por vuelta
        self.assertEqual(self.github.pr["state"], "OPEN")

    def test_una_que_no_es_obligatoria_tambien_cuenta(self):
        self.github.comprobaciones = [comprobacion(), comprobacion("FAILURE", "Aplicación")]
        self.aprobar()
        self.fallida(self.paso(), "Aplicación")

    def test_una_cancelada_y_repetida_no_la_para(self):
        cancelada = de_la(1, comprobacion("CANCELLED"))
        self.github.comprobaciones = [cancelada]  # la repetida está en marcha, pero sus trabajos aún no han salido
        self.github.ejecuciones = [{"status": "completed", "workflowName": "CI"}, {"status": "in_progress", "workflowName": "CI"}]
        self.aprobar()
        estado = self.paso()
        self.assertEqual((estado["paso"], estado["esperando"], self.acabadas), ("pruebas", ["CI"], []))
        self.github.comprobaciones, self.github.ejecuciones = [cancelada, de_la(2, comprobacion())], []
        self.assertEqual(self.paso()["paso"], "fusionada")

    def test_una_cancelada_que_nadie_repite_la_para(self):
        self.github.comprobaciones = [comprobacion(), comprobacion("CANCELLED", "Lenta")]
        self.aprobar()
        self.fallida(self.paso(), "La CI no ha pasado: Lenta")

    def test_con_trabajos_por_salir_no_se_da_por_acabada(self):
        self.github.ejecuciones = [{"status": "in_progress", "workflowName": "CI"}]
        self.aprobar()
        estado = self.paso()
        self.assertEqual((estado["paso"], estado["esperando"], self.github.veces("pr", "merge")), ("pruebas", ["CI"], 0))
        self.github.ejecuciones = [{"status": "completed", "workflowName": "CI"}]
        self.assertEqual(self.paso()["paso"], "fusionada")

    def test_con_flujos_y_sin_comprobaciones_se_para(self):
        self.git("checkout", "-q", RAMA)
        (self.repo / ".github/workflows").mkdir(parents=True)
        self.punta = self.commit(".github/workflows/ci.yml", "on: push\n", "CI")
        self.git("checkout", "-q", "main")
        self.github.comprobaciones = []
        self.aprobar()
        self.assertEqual(self.paso()["paso"], "pruebas")
        self.fallida(self.paso(300), "Ninguna comprobación")

    def test_sin_ci_en_el_repo_fusiona_tras_esperar_por_si_acaso(self):
        self.github.comprobaciones = []
        self.aprobar()
        self.assertEqual(self.paso()["paso"], "pruebas")
        self.assertEqual(self.paso(300)["paso"], "fusionada")

    def test_una_ci_que_no_acaba_nunca_no_deja_la_tarjeta_muda(self):
        self.github.comprobaciones = [comprobacion("", "Eterna")]
        self.aprobar()
        self.paso()
        self.fallida(self.paso(fusion.PLAZO + 1), "Eterna")

    def test_con_la_rama_atrasada_la_pone_al_dia_y_espera_otra_vez_la_ci(self):
        self.github.estado = "BEHIND"
        self.git("commit", "-q", "--allow-empty", "-m", "De otra persona")
        self.git("push", "-q", "origin", "main")
        self.aprobar()
        self.assertEqual(self.paso()["paso"], "pruebas")
        self.assertEqual((self.github.veces("pr", "update-branch"), self.github.veces("pr", "merge")), (1, 0))
        estado = self.paso()
        self.assertNotEqual(estado["punta"], self.punta)
        self.assertEqual((estado["paso"], estado["punta"], estado["commit"]), ("pruebas", self.github.cabeza(), self.punta))
        self.github.comprobaciones, self.github.estado = [comprobacion()], "CLEAN"
        self.assertEqual(self.paso()["paso"], "fusionada")

    def test_con_conflictos_se_para(self):
        self.github.estado = "DIRTY"
        self.aprobar()
        self.fallida(self.paso(), "conflictos con «main»")

    def test_un_commit_que_no_se_aprobo_no_entra(self):
        self.github.comprobaciones = [comprobacion("")]
        self.aprobar()
        self.paso()
        self.git("checkout", "-q", RAMA)
        self.commit("otra.py", "x\n", "De más")
        self.git("push", "-q", "origin", RAMA)
        self.github.comprobaciones = [comprobacion()]
        self.fallida(self.paso(), "no aprobaste")

    def test_una_mezcla_solo_vale_si_la_hizo_github_con_la_principal(self):
        for caso in ("de otra persona", "sin firmar", "con otra rama", "con un commit de más debajo"):
            with self.subTest(caso):
                self.setUp()
                self.github.comprobaciones = [comprobacion("")]
                self.aprobar()
                self.paso()
                self.github.quien = {"de otra persona": ("alguien", True), "sin firmar": ("web-flow", False)}.get(caso, ("web-flow", True))
                if caso == "con otra rama":
                    self.github.git("update-ref", "refs/heads/otra", self.github.git(
                        "-c", "user.name=G", "-c", "user.email=g@example.com", "commit-tree", f"{self.base}^{{tree}}", "-p", self.base, "-m", "x"))
                if caso == "con un commit de más debajo":
                    self.github.mezclar(RAMA, RAMA)
                self.github.mezclar(RAMA, "otra" if caso == "con otra rama" else "main")
                self.github.comprobaciones = [comprobacion()]
                self.fallida(self.paso(), "no aprobaste")

    def test_si_la_pr_cambia_justo_al_fusionar_github_la_rechaza_y_no_entra(self):
        self.aprobar()

        def colar():
            self.git("checkout", "-q", RAMA)
            self.colado = self.commit("otra.py", "x\n", "De más")
            self.git("push", "-q", "origin", RAMA)

        self.github.antes_de[("repo", "view")] = colar  # entre mirar la PR y fusionarla
        self.paso()
        estado = self.paso()
        self.assertEqual(estado["paso"], "fallida")
        self.assertIn("no aprobaste", estado["motivo"])
        self.assertFalse(self.en_main(self.colado) or self.en_main(self.punta))

    def test_la_rama_tiene_que_seguir_en_lo_aprobado(self):
        self.git("checkout", "-q", RAMA)
        self.commit("otra.py", "x\n", "Después de aprobar")
        self.aprobar()
        self.fallida(self.paso(), "ya no está en el commit que aprobaste")
        self.assertEqual(self.github.veces("push"), 0)

    def test_no_publica_commits_de_la_persona_que_aun_no_estan_en_github(self):
        self.base = self.commit("mio.txt", "sin subir\n", "Mío, sin subir")
        self.git("checkout", "-q", "-B", RAMA)
        self.punta = self.commit("cola.py", "3\n", "Del agente")
        self.aprobar()
        self.fallida(self.paso(), "aún no están en «main»")
        self.assertEqual((self.github.veces("push"), self.github.pr), (0, None))

    def test_la_pr_solo_dice_lo_que_ya_dicen_los_commits(self):
        self.aprobar()
        self.paso()
        self.assertEqual((self.github.pr["titulo"], self.github.pr["cuerpo"]), ("La cola, con su prueba", "- La cola\n- La cola, con su prueba"))

    def test_sin_red_se_sigue_intentando_sin_avisar(self):
        self.github.comprobaciones = [comprobacion("")]
        self.aprobar()
        self.paso()
        for que in (("pr", "view"), ("run", "list")):
            self.github.fallos, self.github.comprobaciones = {que: SIN_RED}, [comprobacion()]
            estado = self.paso()
            self.assertEqual((estado["paso"], self.acabadas), ("pruebas", []))
            self.assertIn("no contesta", estado["aviso"])
        self.github.fallos = {}
        self.assertEqual(self.paso()["paso"], "fusionada")

    def hasta_que_pare(self, cada=15, tope=2000):
        """Segundos que lo ha seguido intentando."""
        for vuelta in range(tope):
            if self.paso(cada)["paso"] == "fallida":
                return vuelta * cada
        self.fail("no para nunca")

    def test_lo_que_no_avanza_se_para_a_la_hora_y_dice_por_que(self):
        esperando = [comprobacion("")]
        for paso, orden, contesta, motivo in (
            ("subiendo", ("pr", "list"), SIN_RED, "connection refused"),
            ("pruebas", ("pr", "view"), SIN_RED, "connection refused"),
            ("pruebas", ("pr", "view"), servicios.Resultado(None, "", ""), "«gh» no ha acabado en 60 segundos"),
            ("pruebas", ("pr", "view"), servicios.Resultado(0, "<html>Entra en la wifi</html>", ""), "no se entiende"),
            ("pruebas", ("pr", "view"), servicios.Resultado(0, "{}", ""), "headRefOid"),  # lo que no se esperaba
        ):
            with self.subTest(paso=paso, contesta=contesta), mock.patch("traceback.print_exc"):
                self.setUp()
                self.github.comprobaciones = esperando
                self.aprobar()
                if paso == "pruebas":
                    self.paso()
                self.github.fallos = {orden: contesta}
                estado = self.paso()
                self.assertEqual((estado["paso"], self.acabadas), (paso, []))
                self.assertIn("se vuelve a intentar", estado["aviso"])
                self.assertAlmostEqual(self.hasta_que_pare(), fusion.PLAZO, delta=30)
                self.fallida(self.fusiones.leer(AGENTE), "Lleva más de una hora sin poder seguir: ")
                self.assertIn(motivo, self.fusiones.leer(AGENTE)["motivo"])
                self.github.fallos, self.github.comprobaciones = {}, [comprobacion()]
                self.aprobar()
                self.assertEqual(self.paso()["paso"], "fusionada", "volver a intentarlo empieza la cuenta de nuevo")

    def test_la_hora_es_seguida(self):
        self.github.comprobaciones = [comprobacion("")]
        self.aprobar()
        for orden, paso in ((("pr", "list"), "subiendo"), (("pr", "view"), "pruebas")):  # 48 minutos sin red en cada paso
            self.github.fallos = {orden: SIN_RED}
            for _ in range(11):
                self.assertEqual(self.paso(290)["paso"], paso)
            self.github.fallos = {}
            self.assertEqual(self.paso()["paso"], "pruebas")

    def test_el_tiempo_suspendido_o_cerrado_no_cuenta_como_intentado(self):
        self.aprobar()
        self.github.fallos = {("pr", "list"): SIN_RED}
        self.paso()
        self.assertEqual(self.paso(8 * 3600)["paso"], "subiendo")  # al despertar, la wifi aún no está
        self.assertEqual(self.paso(-3600)["paso"], "subiendo")  # y el reloj se corrige
        self.assertLessEqual(self.hasta_que_pare(), fusion.PLAZO)
        self.aprobar()
        self.github.fallos = {}
        self.assertEqual(self.paso()["paso"], "fusionada")

    def test_si_github_no_la_pone_al_dia_se_para_a_la_hora_de_pedirselo(self):
        self.github.estado, self.github.comprobaciones = "BEHIND", [comprobacion("")]
        self.github.pr_update_branch = lambda orden: ""
        self.aprobar()
        self.paso()
        self.assertAlmostEqual(self.hasta_que_pare(), fusion.PLAZO, delta=30)
        self.fallida(self.fusiones.leer(AGENTE), "no la ha puesto")

    def test_atrasada_tras_horas_sin_mirar_se_pone_al_dia_y_no_se_para(self):
        self.github.comprobaciones = [comprobacion("")]
        self.aprobar()
        self.paso()
        self.github.estado = "BEHIND"
        self.assertEqual((self.paso(8 * 3600)["paso"], self.github.veces("pr", "update-branch")), ("pruebas", 1))

    # ---------- Dejarla ----------

    def test_dejarla_vale_en_el_acto_sin_red_y_sin_avisar(self):
        for orden in (("pr", "list"), ("pr", "view")):
            with self.subTest(orden):
                self.setUp()
                self.github.comprobaciones = [comprobacion("")]
                self.aprobar()
                if orden == ("pr", "view"):
                    self.paso()
                self.github.fallos = {orden: SIN_RED}
                self.paso()
                hechas = len(self.github.ordenes)
                self.fusiones.dejar(AGENTE)
                estado = self.fusiones.para_la_pagina(AGENTE)
                self.assertEqual((estado["paso"], estado["motivo"], estado["aviso"], estado["dejando"]),
                                 ("fallida", "Lo has dejado: ManAgents ya no lo fusiona.", None, False))
                self.assertEqual((len(self.github.ordenes), self.acabadas, self.fusiones.activas()), (hechas, [], []))
                self.assertRaises(fusion.NoEstaEnCurso, self.fusiones.dejar, AGENTE)
                self.github.fallos, self.github.comprobaciones = {}, [comprobacion()]
                self.aprobar()
                self.assertEqual(self.paso()["paso"], "fusionada", "se puede volver a intentar")

    def test_dejarla_a_mitad_de_un_paso_no_empieza_nada_mas(self):
        """Justo antes de cada orden que no se deshace la deja otro ManAgents: esa y las siguientes no salen."""
        for en, sin in ((("pr", "list"), ("push",)), (("run", "list"), ("pr", "update-branch")), (("repo", "view"), ("pr", "merge"))):
            with self.subTest(sin):
                self.setUp()
                self.github.estado = "BEHIND" if sin == ("pr", "update-branch") else "CLEAN"
                vistos = []

                def dejar(vistos=vistos):
                    self.otras().dejar(AGENTE)
                    vistos.append(self.fusiones.para_la_pagina(AGENTE))

                self.github.antes_de[en] = dejar
                self.aprobar()
                estado = self.paso()
                self.assertEqual([(uno["dejando"], uno["paso"] in fusion.EN_CURSO, "Dejándolo" in uno["aviso"]) for uno in vistos], [(True, True, True)])
                self.assertEqual((estado["paso"], self.github.veces(*sin), self.acabadas), ("fallida", 0, []))
                self.assertIn("Lo has dejado", estado["motivo"])
                self.assertNotIn("puede que entre", estado["motivo"])
                self.assertFalse(self.fusiones._marca(AGENTE).exists())

    def test_dejarla_mientras_se_espera_a_que_conteste_no_da_otra_vuelta(self):
        self.github.fallos = {("pr", "list"): SIN_RED}
        self.github.antes_de[("pr", "list")] = lambda: self.fusiones.dejar(AGENTE)
        self.aprobar()
        self.assertEqual((self.paso()["paso"], self.github.veces("pr", "list")), ("fallida", 1))

    def test_dejarla_tras_cerrar_managents_con_la_fusion_a_medio_pedir(self):
        def se_cierra():
            raise KeyboardInterrupt
        self.github.antes_de[("pr", "merge")] = se_cierra
        self.aprobar()
        self.assertRaises(KeyboardInterrupt, self.paso)
        self.fusiones = self.otras()
        self.fusiones.dejar(AGENTE)
        self.assertIn("puede que entre igual", self.fusiones.leer(AGENTE)["motivo"])

    def test_dejarla_mientras_se_sube_no_abre_la_pr(self):
        de_verdad = self.github.ejecutar

        def ejecutar(orden, **mas):
            if "push" in orden:
                self.fusiones.dejar(AGENTE)
            return de_verdad(orden, **mas)

        self.fusiones._ejecutar = ejecutar
        self.aprobar()
        self.assertEqual((self.paso()["paso"], self.github.veces("push"), self.github.pr), ("fallida", 1, None))

    def test_dejarla_con_la_fusion_ya_pedida(self):
        """Si ha entrado, se dice que ha entrado; si no se sabe, que puede que entre."""
        self.github.antes_de[("pr", "merge")] = lambda: self.fusiones.dejar(AGENTE)
        self.aprobar()
        self.assertEqual((self.paso()["paso"], [una["paso"] for una in self.acabadas]), ("fusionada", ["fusionada"]))
        self.assertFalse(self.fusiones._marca(AGENTE).exists())
        for como in ("sin contestar", "en cola"):
            with self.subTest(como):
                self.setUp()
                self.github.cola = como == "en cola"
                self.github.fallos = {("pr", "merge"): SIN_RED} if como == "sin contestar" else {}
                self.aprobar()
                self.paso()
                self.fusiones.dejar(AGENTE)
                self.assertIn("puede que entre igual", self.fusiones.leer(AGENTE)["motivo"])

    def test_rechazada_por_github_no_se_dice_que_puede_entrar(self):
        self.github.fallos = {("pr", "merge"): servicios.Resultado(1, "", "the base branch policy prohibits the merge")}
        self.aprobar()
        self.paso()
        self.fusiones.dejar(AGENTE)
        self.assertNotIn("puede que entre", self.fusiones.leer(AGENTE)["motivo"])

    def test_una_marca_de_antes_no_deja_la_siguiente(self):
        self.github.comprobaciones = [comprobacion("FAILURE")]
        self.aprobar()
        self.paso()
        self.fusiones._marca(AGENTE).touch()
        self.github.comprobaciones = [comprobacion()]
        self.aprobar()
        self.assertEqual(self.paso()["paso"], "fusionada")

    def test_solo_la_lleva_uno_a_la_vez(self):
        siguen = []
        self.github.antes_de[("pr", "create")] = lambda: siguen.append(self.otras().paso(AGENTE))
        self.aprobar()
        self.assertEqual(self.paso()["paso"], "fusionada")
        self.assertEqual((siguen, self.github.veces("pr", "create"), len(self.acabadas)), ([True], 1, 1))

    def test_al_olvidarla_no_queda_nada_suyo(self):
        self.aprobar()
        self.paso()
        self.fusiones.olvidar(AGENTE)
        self.assertEqual(list((self.raiz / "datos" / "fusiones").iterdir()), [])

    def test_al_reabrir_sigue_por_donde_iba_con_la_misma_pr(self):
        self.github.comprobaciones = [comprobacion("")]
        self.aprobar()
        self.paso()
        self.fusiones = self.otras()
        self.assertEqual(self.fusiones.activas(), [AGENTE])
        self.github.comprobaciones = [comprobacion()]
        self.assertEqual(self.paso()["paso"], "fusionada")
        self.assertEqual((self.github.veces("pr", "create"), self.github.veces("push")), (1, 1))
        self.assertEqual(self.fusiones.activas(), [])

    def test_reintentar_tras_un_fallo_sigue_con_la_misma_pr(self):
        self.github.comprobaciones = [comprobacion("FAILURE")]
        self.aprobar()
        self.paso()
        self.github.comprobaciones = [comprobacion()]
        self.aprobar()
        self.assertEqual(self.paso()["paso"], "fusionada")
        self.assertEqual(self.github.veces("pr", "create"), 1)

    def test_no_se_empieza_dos_veces(self):
        self.github.comprobaciones = [comprobacion("")]
        self.aprobar()
        self.paso()
        self.assertRaises(fusion.YaEnMarcha, self.aprobar)
        self.github.comprobaciones = [comprobacion()]
        self.paso()
        self.assertRaises(fusion.YaEnMarcha, self.aprobar)

    def test_si_alguien_la_fusiona_a_mano_se_da_por_hecha_y_si_la_cierra_se_dice(self):
        for estado_de_la_pr, paso in (("MERGED", "fusionada"), ("CLOSED", "fallida")):
            with self.subTest(estado_de_la_pr):
                self.setUp()
                self.github.comprobaciones = [comprobacion("")]
                self.aprobar()
                self.paso()
                self.github.pr["state"] = estado_de_la_pr
                self.assertEqual((self.paso()["paso"], self.github.veces("pr", "merge")), (paso, 0))

    def test_en_una_cola_de_fusion_no_se_da_por_hecha_antes_de_tiempo(self):
        self.github.cola = True
        self.aprobar()
        for _ in range(3):
            self.assertEqual(self.paso()["paso"], "fusionando")
        self.assertEqual((self.github.veces("pr", "merge"), self.acabadas), (1, []))
        self.github.pr["state"] = "MERGED"
        self.assertEqual(self.paso()["paso"], "fusionada")

    def al_acabar(self, hacer):
        self.fusiones = self.otras()
        self.fusiones._al_acabar = hacer

    def test_no_se_da_por_acabada_hasta_que_esta_hecho_lo_de_despues(self):
        # Las interfaces releen las notas una vez, al verla acabada: la tarea tiene que estar ya marcada.
        for conclusion, acaba in (("SUCCESS", "fusionada"), ("FAILURE", "fallida")):
            with self.subTest(acaba):
                self.setUp()
                vistos = []
                self.al_acabar(lambda estado: vistos.append((estado["paso"], self.fusiones.leer(AGENTE)["paso"])))
                self.github.comprobaciones = [comprobacion(conclusion)]
                self.aprobar()
                self.assertEqual(self.paso()["paso"], acaba)
                self.assertEqual([(dicho, en_disco in fusion.EN_CURSO) for dicho, en_disco in vistos], [(acaba, True)])

    def test_si_lo_de_despues_revienta_queda_acabada_igual(self):
        self.al_acabar(lambda estado: 1 / 0)
        self.aprobar()
        with mock.patch("traceback.print_exc") as traza:
            self.assertEqual(self.paso()["paso"], "fusionada")
        self.assertTrue(traza.called)

    def test_si_se_cierra_justo_al_fusionar_lo_de_despues_se_hace_al_reabrir(self):
        def se_cierra(estado):
            raise KeyboardInterrupt
        self.al_acabar(se_cierra)
        self.aprobar()
        self.assertRaises(KeyboardInterrupt, self.paso)
        self.fusiones = self.otras()
        self.assertEqual(self.fusiones.activas(), [AGENTE])
        self.assertEqual(self.paso()["paso"], "fusionada")
        self.assertEqual(([una["paso"] for una in self.acabadas], self.github.veces("pr", "merge")), (["fusionada"], 1))

    def test_en_verde_pero_bloqueada_espera_un_poco_y_lo_dice(self):
        self.github.estado = "BLOCKED"
        self.aprobar()
        self.assertEqual(self.paso()["paso"], "pruebas")
        self.fallida(self.paso(fusion.BLOQUEADA + 1), "falte una revisión")

    def test_si_github_no_la_fusiona_lo_dice_a_la_tercera(self):
        self.github.fallos = {("pr", "merge"): servicios.Resultado(1, "", "the base branch policy prohibits the merge")}
        self.aprobar()
        self.assertEqual([self.paso()["paso"] for _ in range(3)], ["pruebas", "pruebas", "fallida"])
        self.assertIn("policy prohibits", self.fusiones.leer(AGENTE)["motivo"])


class LoQueDiceGit(unittest.TestCase):
    """Mensajes de git 2.56 y de ssh, tal cual."""

    ACCESO = "fatal: unable to access 'https://github.com/yo/demo.git/': "

    def test_de_red_es_lo_que_se_arregla_solo(self):
        for dicho in (
            self.ACCESO + "The requested URL returned error: 503", self.ACCESO + "The requested URL returned error: 429",
            self.ACCESO + "The requested URL returned error: 408", self.ACCESO + "Could not resolve host: github.com",
            self.ACCESO + "Failed to connect to github.com:443 after 0 ms: Could not connect to server",
            self.ACCESO + "Recv failure: Connection reset by peer", self.ACCESO + "Empty reply from server",
            "ssh: Could not resolve hostname github.com: Name or service not known", "ssh: connect to host github.com port 22: Connection refused",
            "ssh: connect to host github.com port 22: No route to host", "error: RPC failed; HTTP 502 curl 22 The requested URL returned error: 502",
        ):
            with self.subTest(dicho):
                self.assertTrue(fusion._DE_RED.search(dicho))

    def test_lo_demas_no_aunque_no_se_pueda_acceder(self):
        for dicho in (
            "remote: Permission to yo/demo.git denied to otra.\n" + self.ACCESO + "The requested URL returned error: 403",
            self.ACCESO + "The requested URL returned error: 400", self.ACCESO + "The requested URL returned error: 407",
            self.ACCESO + "SSL certificate problem: self-signed certificate",
            "error: RPC failed; HTTP 403 curl 22 The requested URL returned error: 403\nfatal: the remote end hung up unexpectedly",
            "git@github.com: Permission denied (publickey).\nfatal: Could not read from remote repository.",
        ):
            with self.subTest(dicho):
                self.assertFalse(fusion._DE_RED.search(dicho))


class ConGitHubQueNoDeja(ConRama):
    """git de verdad contra un servidor que solo contesta un código, y con el sistema en español: git traduce lo que dice."""

    def setUp(self):
        super().setUp()
        idioma = mock.patch.dict(os.environ, {"LANG": "es_ES.UTF-8", "LC_ALL": "es_ES.UTF-8", "LANGUAGE": "es"})
        idioma.start()
        self.addCleanup(idioma.stop)

        class Contesta(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(int(self.path.split("/")[1]))
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *_):
                pass

        servidor = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Contesta)
        self.addCleanup(servidor.server_close)
        self.addCleanup(servidor.shutdown)
        threading.Thread(target=servidor.serve_forever, args=(0.02,), daemon=True).start()
        self.servidor = f"http://127.0.0.1:{servidor.server_address[1]}"

    def test_sin_permiso_para_subir_se_para_y_dice_la_causa(self):
        self.git("remote", "set-url", "--push", "origin", f"{self.servidor}/403/demo.git")
        self.aprobar()
        estado = self.paso()
        self.fallida(estado, "No se pudo subir la rama")
        self.assertIn("error: 403", estado["motivo"])
        self.assertEqual(self.github.veces("pr", "create"), 0)

    def test_sin_permiso_para_leer_se_para_y_no_culpa_a_otra_cosa(self):
        self.git("remote", "set-url", "origin", f"{self.servidor}/403/demo.git")
        for rastro in ("con lo de antes", "sin nada"):
            with self.subTest(rastro):
                self.acabadas.clear()
                self.aprobar()
                estado = self.paso()
                self.fallida(estado, "No se pudo leer «main» de GitHub")
                self.assertIn("error: 403", estado["motivo"])
                self.assertEqual(self.github.veces("push"), 0)
            self.git("update-ref", "-d", "refs/remotes/origin/main")

    def test_un_corte_de_verdad_se_reintenta_tambien_en_espanol(self):
        with socket.create_server(("127.0.0.1", 0)) as libre:
            cerrado = f"http://127.0.0.1:{libre.getsockname()[1]}"
        bueno = self.git("remote", "get-url", "origin")
        self.aprobar()
        for url in (f"{self.servidor}/503/demo.git", f"{self.servidor}/429/demo.git", f"{cerrado}/demo.git"):
            with self.subTest(url):
                self.git("remote", "set-url", "origin", url)
                estado = self.paso()
                self.assertEqual((estado["paso"], self.acabadas), ("subiendo", []), estado)
                self.assertIn("no contesta", estado["aviso"])
        self.git("remote", "set-url", "origin", bueno)
        self.assertEqual(self.paso()["paso"], "fusionada")

    def test_si_la_pr_ya_va_por_delante_el_rechazo_no_la_para(self):
        self.github.comprobaciones = [comprobacion("")]
        self.aprobar()
        self.paso()
        self.git("commit", "-q", "--allow-empty", "-m", "Otra cosa en la principal")
        self.git("push", "-q", "origin", "main")
        self.github.mezclar(RAMA, "main")  # GitHub la pone al día y aquí no consta
        self.fusiones.olvidar(AGENTE)
        self.github.comprobaciones = [comprobacion()]
        self.aprobar()
        self.assertEqual(self.paso()["paso"], "fusionada")
        self.assertEqual(self.github.veces("push"), 2)

    def test_a_git_se_le_pide_que_no_traduzca_ni_pregunte_en_la_terminal(self):
        ordenes = []
        with mock.patch.object(self.fusiones, "_ejecutar", lambda orden, **_: ordenes.append(orden) or servicios.Resultado(0, "", "")):
            self.fusiones._git({"ruta": "."}, "status")
        self.assertEqual(ordenes, [["env", "GIT_TERMINAL_PROMPT=0", "SSH_ASKPASS_REQUIRE=force", "LANGUAGE=", "LC_ALL=C.UTF-8", "git", "status"]])


class ConPuertaLocal(ConRama):
    CASO = puerta.LOCAL

    def exigir(self, **que):
        self.puerta = guardian.Puerta(self.raiz / "propia", "yo/demo")
        self.puerta.guardar(activa=True, principal="main", **que)

    def test_cuenta_solo_el_flujo_que_dijo_la_persona(self):
        self.exigir(ci=["CI"])
        self.github.comprobaciones = [comprobacion(flujo="Revisión", nombre="Bot")]
        self.aprobar()
        self.assertEqual(self.paso()["paso"], "pruebas")  # un verde suelto de otro flujo no vale
        self.github.comprobaciones = [comprobacion(), comprobacion("FAILURE", "Bot", "Revisión")]
        self.assertEqual(self.paso()["paso"], "fusionada")

    def test_valen_sus_ordenes_de_prueba_sobre_ese_commit(self):
        self.exigir(ordenes=["make prueba"])
        self.aprobar()
        self.fallida(self.paso(), "Faltan 1 órdenes de prueba")
        self.puerta.apuntar(self.punta, "make prueba")
        self.aprobar()
        self.assertEqual(self.paso()["paso"], "fusionada")

    def test_sin_decir_que_pruebas_valen_no_se_fusiona(self):
        self.exigir()
        self.aprobar()
        self.fallida(self.paso(), "Falta decir qué pruebas valen")


class SinGitHub(ConRama):
    CASO = puerta.SIN_GITHUB

    def test_mezcla_en_la_carpeta(self):
        self.aprobar()
        self.assertEqual(self.paso()["paso"], "fusionada")
        self.assertEqual((self.repo / "cola.py").read_text(encoding="utf-8"), "2\n")
        self.assertEqual(self.github.ordenes, [])

    def test_si_la_mezcla_tarda_demasiado_no_se_repite_ni_la_deja_a_medias(self):
        gancho = self.repo / ".git" / "hooks" / "commit-msg"
        gancho.write_text("#!/bin/sh\nexec sleep 5\n", encoding="utf-8")
        gancho.chmod(0o755)
        self.fusiones._ejecutar = servicios.ejecutar
        self.aprobar()
        with mock.patch.object(fusion, "ESPERA", 1):
            self.fallida(self.paso(), "se ha dejado como estaba: «git» no ha acabado en 1 segundos")
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")), (self.base, ""))

    def test_si_no_se_puede_deshacer_no_dice_que_esta_como_estaba(self):
        self.commit("cola.py", "otra cosa\n", "Mío")
        de_verdad = self.github.ejecutar
        self.fusiones._ejecutar = lambda orden, **mas: servicios.Resultado(128, "", "fatal") if "--abort" in orden else de_verdad(orden, **mas)
        self.aprobar()
        self.fallida(self.paso(), "ha quedado a medias")

    def test_dejarla_a_mitad_no_mezcla(self):
        de_verdad = self.github.ejecutar

        def ejecutar(orden, **mas):
            if "status" in orden:
                self.fusiones.dejar(AGENTE)
            return de_verdad(orden, **mas)

        self.fusiones._ejecutar = ejecutar
        self.aprobar()
        self.assertEqual((self.paso()["paso"], self.git("rev-parse", "HEAD")), ("fallida", self.base))

    def test_no_toca_una_carpeta_con_cambios_ni_en_otra_rama(self):
        (self.repo / "a.txt").write_text("a medias\n", encoding="utf-8")
        self.aprobar()
        self.fallida(self.paso(), "cambios sin commit")
        self.assertEqual((self.repo / "a.txt").read_text(encoding="utf-8"), "a medias\n")
        self.git("checkout", "-q", "a.txt")
        self.git("checkout", "-q", "-b", "otra")
        self.acabadas.clear()
        self.aprobar()
        self.fallida(self.paso(), "rama «otra»")

    def test_con_conflictos_la_deja_como_estaba(self):
        antes = self.commit("cola.py", "otra cosa\n", "Mío")
        self.aprobar()
        self.fallida(self.paso(), "se ha dejado como estaba")
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")), (antes, ""))


class ElHilo(ConRama):
    def test_las_lleva_hasta_el_final_y_una_que_revienta_no_para_a_las_demas(self):
        listas = threading.Event()
        self.fusiones = fusion.Fusiones(self.raiz / "datos", self.github.ejecutar)
        self.addCleanup(self.fusiones.parar)
        de_verdad = self.fusiones.paso
        with mock.patch("traceback.print_exc") as traza:

            def paso(agente):
                if agente != AGENTE:
                    return 1 / 0
                sigue = de_verdad(agente)
                if not sigue:
                    listas.set()
                return sigue

            self.fusiones.paso = paso
            (self.raiz / "datos/fusiones").mkdir(parents=True)
            (self.raiz / "datos/fusiones/aaaaaaaa.json").write_text('{"paso": "pruebas"}', encoding="utf-8")
            self.aprobar()
            self.assertTrue(listas.wait(20))
            self.assertTrue(traza.called)
        self.assertEqual(self.fusiones.leer(AGENTE)["paso"], "fusionada")

    def test_un_identificador_que_no_lo_es_no_lee_ficheros(self):
        self.aprobar()
        self.fusiones._fichero(AGENTE).rename(self.raiz / "datos/x.json")
        (self.raiz / "datos/fusiones/a").mkdir()
        (self.raiz / "datos/fusiones/a/b.json").write_text('{"paso": "pruebas"}', encoding="utf-8")
        for malo in ("../x", "", None, "a/b"):
            self.assertIsNone(self.fusiones.leer(malo))


if __name__ == "__main__":
    unittest.main()
