"""La puerta local de fusión: con git de verdad y un GitHub que contesta lo que contestó el real."""
import contextlib
import io
import json
import os
import socket
import subprocess
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from managents import config, guardian, puerta, reglas, servicios
from tests.test_guardian import ConSkills
from tests.test_reglas import Base

REPO = "yo/demo"
SHA = "c3f41cd0" * 5
NO_LO_ADMITE = (1, "", "gh: Upgrade to GitHub Pro or make this repository public to enable this feature. (HTTP 403)")
SIN_PROTEGER = {"protected": False, "protection": {"enabled": False, "required_status_checks": {"contexts": [], "enforcement_level": "off"}}}
PROTEGIDA = {"protected": True, "protection": {"enabled": True, "required_status_checks": {"contexts": ["Pruebas"], "enforcement_level": "everyone"}}}


def comprobacion(conclusion="SUCCESS", flujo="CI", estado="COMPLETED", nombre="Pruebas"):
    return {"__typename": "CheckRun", "workflowName": flujo, "name": nombre, "status": estado, "conclusion": conclusion}


class AlFusionar(ConSkills):
    """Lo que decide antes de `gh pr merge`; solo se finge `gh`."""

    def setUp(self):
        super().setUp()
        self.skill("git-github", reglas=[])
        self.puerta = guardian.Puerta(self.propia, REPO)
        self.puerta.guardar(activa=True, principal="main", ci=["CI"], ordenes=[])
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)
        self.poner(self.repo)
        self.contesta([comprobacion()])
        de_verdad, self.pedido = guardian._ejecutar, []

        def ejecutar(orden, carpeta):
            if orden[0] != "gh":
                return de_verdad(orden, carpeta)
            self.pedido.append(orden)
            return subprocess.CompletedProcess(orden, *self.respuesta)

        parche = mock.patch.object(guardian, "_ejecutar", ejecutar)
        parche.start()
        self.addCleanup(parche.stop)

    def poner(self, repo):
        subprocess.run(["git", "config", f"{guardian.PUERTA}.command", f"x subida {REPO}"], cwd=repo, check=True)

    def contesta(self, comprobaciones):
        self.respuesta = (0, json.dumps({"headRefOid": SHA, "statusCheckRollup": comprobaciones}), "")

    def fusionar(self, resto=f"7 --squash --match-head-commit {SHA}"):
        return self.bash(f"gh pr merge {resto}")

    def test_pasa_con_el_flujo_en_verde_y_el_commit_exacto(self):
        self.contesta([comprobacion(), comprobacion("SKIPPED"), comprobacion("FAILURE", flujo="Revisión")])
        self.assertEqual(self.fusionar(), (None, ""))
        self.assertEqual(self.pedido[-1][:4], ["gh", "pr", "view", "7"])

    def test_no_pasa_sin_ese_commit(self):
        for resto in ("7 --squash", "7 --match-head-commit " + "a" * 40, f"7 --match-head-commit {SHA[:8]}"):
            with self.subTest(resto):
                decision, motivo = self.fusionar(resto)
                self.assertEqual(decision, "deny")
                self.assertIn(f"pasa --match-head-commit {SHA}", motivo)

    def test_no_pasa_si_el_flujo_no_esta_en_verde(self):
        casos = {
            "en rojo (Pruebas)": [comprobacion("FAILURE"), comprobacion(nombre="otra")],
            "sin acabar": [comprobacion("", estado="IN_PROGRESS"), comprobacion()],
            "no ha llegado a probar nada": [comprobacion("SKIPPED")],
            # La PR 52 de un proyecto real: el único verde era de un revisor.
            "no ha corrido": [comprobacion(flujo="", nombre="CodeRabbit")],
        }
        for motivo, comprobaciones in casos.items():
            with self.subTest(motivo):
                self.contesta(comprobaciones)
                decision, dicho = self.fusionar()
                self.assertEqual(decision, "deny")
                self.assertIn(motivo, dicho)

    def test_una_cancelada_solo_pasa_si_otra_ejecucion_la_repite_en_verde(self):
        def de_la(ejecucion, conclusion, **mas):
            return comprobacion(conclusion, **mas) | {"detailsUrl": f"https://github.com/yo/demo/actions/runs/{ejecucion}/job/1"}

        self.contesta([de_la(1, "CANCELLED"), de_la(2, "SUCCESS")])
        self.assertEqual(self.fusionar(), (None, ""))
        for porque, otra in (
            ("la buena es de antes", de_la(0, "SUCCESS")), ("aún corre", de_la(2, "", estado="IN_PROGRESS")),
            ("también cancelada", de_la(2, "CANCELLED")), ("en rojo", de_la(2, "FAILURE")), ("es otra", de_la(2, "SUCCESS", nombre="Lint")),
        ):
            with self.subTest(porque):
                self.contesta([de_la(1, "CANCELLED"), otra])
                decision, dicho = self.fusionar()
                self.assertEqual(decision, "deny")
                self.assertIn("(Pruebas)", dicho)

    def test_vale_el_pase_local_de_ese_commit_con_todas_sus_ordenes(self):
        self.puerta.guardar(ordenes=["uno", "dos"])
        self.contesta([comprobacion("FAILURE")])
        self.puerta.apuntar(SHA, "uno")
        self.puerta.apuntar("a" * 40, "dos")
        self.assertIn("faltan 1 de 2", self.fusionar()[1])
        self.puerta.apuntar(SHA, "dos")
        self.assertEqual(self.fusionar(), (None, ""))

    def test_sin_decir_que_pruebas_valen_no_pasa_nada(self):
        self.puerta.guardar(ci=[], ordenes=[])
        self.assertIn("falta decir qué pruebas valen", self.fusionar()[1])

    def test_si_github_no_contesta_no_pasa(self):
        self.respuesta = (1, "", "HTTP 401")
        self.assertIn("HTTP 401", self.fusionar()[1])

    def test_la_ve_se_escriba_como_se_escriba(self):
        self.contesta([])
        otro = self.raiz / "otro"
        otro.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=otro, check=True)
        for orden in (
            "gh pr merge", "gh pr -R Yo/Demo merge 7", "gh pr merge 7 --admin", "gh pr merge 7 --auto",
            f"cd {otro} && gh pr merge -R yo/demo 7", f"cd {otro} && GH_REPO=yo/demo gh pr merge 7",
            f"cd {otro} && gh pr merge https://github.com/yo/demo/pull/7",
        ):
            with self.subTest(orden):
                self.assertIn("Puerta de fusión de yo/demo", self.bash(orden)[1])
        self.assertEqual(self.bash(f"cd {otro} && gh pr merge 7"), (None, ""))
        self.assertIn("yo/demo", self.bash(f"cd {self.repo} && gh pr merge 7", cwd=str(otro))[1])

    def test_sin_saber_en_que_carpeta_o_a_que_repo_va_no_pasa(self):
        libre = self.raiz / "libre"
        libre.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=libre, check=True)
        merge = f"gh pr merge 7 --match-head-commit {SHA}"
        self.contesta([comprobacion("FAILURE")])
        for orden, dicho in (
            (f"cd $N && {merge}", "No se sabe en qué carpeta"), (f'cd "$(git rev-parse --show-toplevel)"; {merge}', "No se sabe en qué carpeta"), (f"cd nada; {merge}", "No se sabe en qué carpeta"),
            ("cd $N; gh api -X PUT repos/{owner}/{repo}/pulls/7/merge", "No se sabe en qué carpeta"), ("cd $N; gh api graphql -f query='mutation { mergePullRequest }'", "No se sabe en qué carpeta"),
            (f"gh -R $R pr merge 7 --match-head-commit {SHA}", "No se sabe a qué repo"), (f"{merge} --repo=yo/$R", "No se sabe a qué repo"), (f'GH_REPO="$R" {merge}', "No se sabe a qué repo"),
            ("gh api -X PUT repos/$R/pulls/7/merge", "No se sabe a qué repo"), ("gh api -X PUT repos/yo/de$R/pulls/7/merge", "No se sabe a qué repo"),
            ("cd $N; gh pr merge -R yo/demo", "No se sabe en qué carpeta"), ("gh api --hostname $H -X PUT repos/yo/demo/pulls/7/merge", "No se sabe a qué repo"),
            (f"S={self.repo}; cd $S; {merge}", "Puerta de fusión de yo/demo"), (f"R=yo/demo; {merge} -R $R", "Puerta de fusión de yo/demo"), (f"cd $N; {merge} -R yo/demo", "Puerta de fusión de yo/demo"),
            ("R=yo/demo; gh api -X PUT repos/$R/pulls/7/merge", "Puerta de fusión de yo/demo"), (f"cd {self.repo}; R=yo/otro; {merge} -R $R", "Puerta de fusión de yo/demo"),
            (f"cd {self.repo} && false && cd {libre}; {merge}", "Puerta de fusión de yo/demo"),
            # Con la dirección de una PR, `gh` va a su repo y no mira ni la carpeta ni `-R`.
            ("gh pr merge https://github.com/yo/demo/pull/7", "Puerta de fusión de yo/demo"), ("gh pr merge https://github.com/yo/demo/pull/7 -R yo/otro", "Puerta de fusión de yo/demo"),
            ("U=https://github.com/yo/demo/pull/7; gh pr merge $U", "Puerta de fusión de yo/demo"), ("gh pr merge https://github.com/yo/demo/pull/$N", "Puerta de fusión de yo/demo"),
            ("gh pr merge $URL", "No se sabe a qué repo"), ('gh pr merge "$URL" --squash', "No se sabe a qué repo"), ("gh pr merge $URL -R yo/otro", "No se sabe a qué repo"), ("gh pr merge https://github.com/$R/pull/7", "No se sabe a qué repo"),
            ("gh pr merge https://$H/yo/demo/pull/7", "No se sabe a qué repo"), ('gh pr merge "$(cat url)"', "No se sabe a qué repo"), ("for p in 7; do gh pr merge $p; done", "No se sabe a qué repo"),
            (f"GIT_DIR={self.repo}/.git {merge}", "Puerta de fusión de yo/demo"), (f"GIT_DIR=$G {merge}", "No se sabe en qué carpeta"), (f"env --chdir {self.repo} {merge}", "Puerta de fusión de yo/demo"),
        ):
            with self.subTest(orden):
                decision, motivo = self.bash(orden, cwd=str(libre))
                self.assertEqual(decision, "deny")
                self.assertTrue(motivo.startswith(dicho), motivo)
        for orden in (
            "cd $N; gh pr view 7", "cd $N; gh api repos/{owner}/{repo}/issues", "gh api repos/$R/issues", "gh -R $R pr view 7", f"S={libre}; cd $S; {merge}", f"R=yo/otro; {merge} -R $R",
            f"cd $N; {merge} -R yo/otro", "N=7; gh pr merge $N", "gh pr merge rama-$N", f"cd {self.repo}; gh pr merge https://github.com/yo/otro/pull/7", f"cd {self.repo}; env -C {libre} {merge}",
        ):
            with self.subTest(orden):
                self.assertEqual(self.bash(orden, cwd=str(libre)), (None, ""))
        self.puerta.fichero.unlink()  # sin ninguna puerta en el equipo, da igual a qué repo vaya
        for orden in (f"{merge} -R $R", "gh pr merge $URL"):
            self.assertEqual(self.bash(orden, cwd=str(libre)), (None, ""))

    def test_el_repo_que_exporta_la_linea(self):
        libre = self.raiz / "libre"
        libre.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=libre, check=True)
        merge = f"gh pr merge 7 --match-head-commit {SHA}"
        self.contesta([comprobacion("FAILURE")])
        for orden, dicho in (
            (f"export GH_REPO=yo/demo; {merge}", "Puerta de fusión de yo/demo"), (f"export GH_REPO=yo/demo && flock f timeout -s KILL 60 {merge}", "Puerta de fusión de yo/demo"), (f"GH_REPO=yo/demo bash -c '{merge}'", "Puerta de fusión de yo/demo"),
            (f"export GH_REPO=yo/otro; unset GH_REPO; cd {self.repo}; {merge}", "Puerta de fusión de yo/demo"), (f"(export GH_REPO=yo/otro); cd {self.repo}; {merge}", "Puerta de fusión de yo/demo"),
            (f"export GH_REPO=$R; {merge}", "No se sabe a qué repo"), (f"false && export GH_REPO=yo/demo; {merge}", "No se sabe a qué repo"), (f"cd {self.repo}; export GH_REPO=$R; {merge}", "No se sabe a qué repo"),
            (f"export GH_HOST=$H; {merge} -R yo/otro", "No se sabe a qué repo"),
        ):
            with self.subTest(orden):
                decision, motivo = self.bash(orden, cwd=str(libre))
                self.assertEqual(decision, "deny")
                self.assertTrue(motivo.startswith(dicho), motivo)
        for orden in (
            f"cd {self.repo}; export GH_REPO=yo/otro; {merge}", f"(export GH_REPO=yo/demo); {merge}", f"export GH_REPO=yo/demo; unset GH_REPO; {merge}", f"GH_REPO=yo/demo; {merge}", f"export GH_REPO=$R; {merge} -R yo/otro",
            "export GH_REPO=$R; gh pr view 7", f"export GH_REPO=yo/demo; {merge} -R yo/otro", f"git commit -m 'explica export GH_REPO=yo/demo'; {merge}",
        ):
            with self.subTest(orden):
                self.assertEqual(self.bash(orden, cwd=str(libre)), (None, ""))

    def test_la_api_va_al_repo_de_la_variable_y_no_al_de_la_carpeta(self):
        """`gh` pone en `{owner}` y `{repo}` los de `GH_REPO`; el servidor no lo toma de ahí (visto en 2.103.3)."""
        libre = self.raiz / "libre"
        libre.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=libre, check=True)
        fusiona = "gh api -X PUT repos/{owner}/{repo}/pulls/7/merge"
        for orden, dicho in (
            (f"GH_REPO=yo/demo {fusiona}", "Puerta de fusión de yo/demo"), (f"export GH_REPO=yo/demo; {fusiona}", "Puerta de fusión de yo/demo"), (f"GH_REPO=https://github.com/Yo/Demo {fusiona}", "Puerta de fusión de yo/demo"),
            ("GH_REPO=yo/demo gh api --method=PUT 'repos/:owner/:repo/pulls/7/merge'", "Puerta de fusión de yo/demo"), ("GH_REPO=yo/otro gh api -X PUT 'repos/{owner}/demo/pulls/7/merge'", "Puerta de fusión de yo/demo"),
            ("GH_REPO=otra/demo gh api -X PUT 'repos/yo/{repo}/pulls/7/merge'", "Puerta de fusión de yo/demo"), (f"GH_REPO=ghe.empresa.test/yo/demo {fusiona}", "Puerta de fusión de yo/demo"),
            (f"R=yo/demo; GH_REPO=$R {fusiona}", "Puerta de fusión de yo/demo"), (f"cd $N; GH_REPO=yo/demo {fusiona}", "Puerta de fusión de yo/demo"), ("GH_REPO=yo/demo gh api 'repos/{owner}/{repo}/merges' -f base=main", "Puerta de fusión de yo/demo"),
            (f"GH_REPO=$R {fusiona}", "No se sabe a qué repo"), (f"cd {self.repo}; export GH_REPO=$R; {fusiona}", "No se sabe a qué repo"), (f"cd {self.repo}; {fusiona}", "Puerta de fusión de yo/demo"),
        ):
            with self.subTest(orden):
                decision, motivo = self.bash(orden, cwd=str(libre))
                self.assertEqual(decision, "deny")
                self.assertTrue(motivo.startswith(dicho), motivo)
        for orden in (
            f"cd {self.repo}; GH_REPO=yo/otro {fusiona}", f"cd $N; GH_REPO=yo/otro {fusiona}", f"R=yo/otro; GH_REPO=$R {fusiona}", fusiona, f"GH_REPO=yo/demo; {fusiona}",
            "GH_REPO=yo/demo gh api -X PUT repos/yo/otro/pulls/7/merge", "GH_REPO=yo/demo gh api 'repos/{owner}/{repo}/pulls/7'", "GH_REPO=$R gh api 'repos/{owner}/{repo}/issues' -f title=x",
        ):
            with self.subTest(orden):
                self.assertEqual(self.bash(orden, cwd=str(libre)), (None, ""))

    def test_lo_que_pone_xargs_no_se_sabe_lo_que_es(self):
        """Cuenta como una variable de la que no se sabe el valor: decide lo mismo que `gh pr merge $N`."""
        libre = self.raiz / "libre"
        libre.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=libre, check=True)
        con_commit = f"--match-head-commit {SHA}"
        self.contesta([comprobacion("FAILURE")])
        for orden, dicho in (
            ("echo https://github.com/yo/demo/pull/7 | xargs gh pr merge", "No se sabe a qué repo"), (f"cat lista | xargs -r -n 1 gh pr merge {con_commit} --squash", "No se sabe a qué repo"), ("xargs -a lista gh -R yo/otro pr merge", "No se sabe a qué repo"),
            (f"cat lista | xargs -I % gh pr merge % {con_commit}", "No se sabe a qué repo"), ("cat lista | xargs -I{} gh pr merge {}", "No se sabe a qué repo"), ("cat lista | xargs -i gh pr merge '{}'", "No se sabe a qué repo"),
            ("cat lista | xargs --replace=PR timeout 60 gh pr merge PR", "No se sabe a qué repo"), ("cat lista | xargs -n1 -I @ gh pr merge @", "No se sabe a qué repo"), ("cat lista | xargs -I @ -n 1 gh pr merge @", "No se sabe a qué repo"),
            ("cat lista | xargs -I @ -L 1 gh pr merge", "No se sabe a qué repo"), ("cat lista | xargs -I @ --max-lines=2 gh pr merge", "No se sabe a qué repo"),
            ("cat lista | xargs -I % gh pr merge 7 -R yo/%", "No se sabe a qué repo"), ("cat lista | xargs -I % env GH_REPO=% gh pr merge 7", "No se sabe a qué repo"), ("cat lista | xargs -I % gh pr merge https://github.com/%/pull/7", "No se sabe a qué repo"),
            ("cat lista | xargs -I % gh api -X PUT repos/%/pulls/7/merge", "No se sabe a qué repo"), ("cat lista | xargs -I XX gh api -X PUT repos/yo/XX/pulls/7/merge", "No se sabe a qué repo"),
            ("cat lista | xargs -I % gh pr merge https://github.com/yo/demo/pull/%", "Puerta de fusión de yo/demo"), ("cat lista | xargs -I % gh api -X PUT repos/yo/demo/pulls/%/merge", "Puerta de fusión de yo/demo"),
            # Dentro de un texto que ejecuta otro shell, también entre comillas simples.
            ("cat lista | xargs -I % bash -c 'gh pr merge %'", "No se sabe a qué repo"), ("cat lista | xargs -I % sh -c \"cd /tmp; gh pr merge '%'\"", "No se sabe a qué repo"), ("cat lista | xargs -I % sh -c 'gh pr merge \"%\"'", "No se sabe a qué repo"),
            ("cat lista | xargs -I % sh -c 'GH_REPO=% gh pr merge 7'", "No se sabe a qué repo"), ("cat lista | xargs -I % sh -c 'cd % && gh pr merge 7'", "No se sabe en qué carpeta"), ("cat lista | xargs -I % env -C % gh pr merge 7", "No se sabe en qué carpeta"),
            ("cat lista | xargs sh -c 'gh pr merge \"$1\"' _", "No se sabe a qué repo"),
        ):
            with self.subTest(orden):
                decision, motivo = self.bash(orden, cwd=str(libre))
                self.assertEqual(decision, "deny")
                self.assertTrue(motivo.startswith(dicho), motivo)
                self.assertNotIn("\0", motivo)
        for orden in (
            "cat lista | xargs gh pr view", "cat lista | xargs -n 1 gh pr close", "cat lista | xargs -I % gh pr comment 7 -b 'gh pr merge %'", "cat lista | xargs -I % echo gh pr merge %", "cat lista | xargs -I % gh api repos/%/issues",
            "cat lista | xargs -I % gh pr merge rama-%", f"cat lista | xargs -I % gh pr merge 7 {con_commit} -t %", f"cat lista | xargs gh pr merge 7 {con_commit}", "cat lista | xargs -I % gh pr merge https://github.com/yo/otro/pull/%",
            "cat lista | xargs -I % gh api repos/yo/demo/pulls/%/merge", "cat lista | xargs grep 'gh pr merge'",
        ):
            with self.subTest(orden):
                self.assertEqual(self.bash(orden, cwd=str(libre)), (None, ""))
        self.puerta.fichero.unlink()  # sin ninguna puerta en el equipo, da igual a qué repo vaya
        for orden in ("cat lista | xargs gh pr merge", "cat lista | xargs -I % gh pr merge %"):
            self.assertEqual(self.bash(orden, cwd=str(libre)), (None, ""))

    def test_la_api_fusiona_tambien_si_no_se_sabe_que_pr(self):
        for orden in ("gh api -X PUT repos/yo/demo/pulls/$N/merge", "for n in 7 8; do gh api -X PUT repos/yo/demo/pulls/$n/merge; done", 'gh api -X PUT "repos/yo/demo/pulls/$(cat pr)/merge"'):
            with self.subTest(orden):
                self.assertIn("se fusiona y se sube con una PR", self.bash(orden)[1])
        for orden in ("gh api repos/yo/demo/pulls/$N/merge", "gh api -X PUT repos/yo/otro/pulls/$N/merge", "gh api -X PUT repos/yo/demo/pulls/$N/update-branch"):
            with self.subTest(orden):
                self.assertEqual(self.bash(orden), (None, ""))

    def _otra_carpeta(self):
        libre = self.raiz / "libre"
        libre.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=libre, check=True)
        return str(libre)

    def _rechaza(self, dicho, ordenes, carpeta):
        for orden in ordenes:
            with self.subTest(orden):
                decision, motivo = self.bash(orden, cwd=carpeta)
                self.assertEqual(decision, "deny")
                self.assertTrue(motivo.startswith(dicho), motivo)
                self.assertNotIn("\0", motivo)

    def _pasan(self, ordenes, carpeta):
        for orden in ordenes:
            with self.subTest(orden):
                self.assertEqual(self.bash(orden, cwd=carpeta), (None, ""))

    def test_la_api_con_la_ruta_en_una_variable(self):
        """Desde una carpeta sin puerta: la ruta puede ir al repo que la tiene."""
        libre = self._otra_carpeta()
        escriben = (
            "gh api -X PUT $RUTA", 'gh api --method=PATCH "${RUTA}" -f sha=x', "gh api $RUTA -f base=main", 'gh api -X PUT "$(cat ruta)"', "gh api -X DELETE `cat ruta`", "gh api -X $M $RUTA", "gh api $RUTA --input datos.json",
            "gh api -X PUT $PR/merge", "gh api -X PUT $BASE/pulls/$N", "gh api -X PUT ${BASE}pulls/12/merge", "gh api -X PATCH $BASE/git/refs/heads/main -f sha=x", "gh api -X PUT https://api.github.com/$RUTA", "gh api -X PUT repos/$RUTA", "gh api -X PUT /$RUTA",
            "cat lista | xargs -I % gh api -X PUT %", "cat lista | xargs gh api -X PUT", "for r in a b; do gh api -X PUT $r; done", "cd $N; gh api -X PUT $RUTA",
        )
        self._rechaza("No se sabe dónde escribe", escriben[:12] + escriben[13:], libre)
        self._rechaza("No se sabe", escriben[12:13], libre)
        self._rechaza("No se sabe a qué repo", ['gh api -X PUT "repos/$(cat repo)/pulls/7/merge"'], libre)
        self._rechaza("Puerta de fusión de yo/demo", ["RUTA=repos/yo/demo/pulls/7/merge; gh api -X PUT $RUTA"], libre)
        self._pasan((
            "gh api $RUTA", 'gh api "$RUTA" --paginate --jq .x', "gh api -X GET $RUTA -f state=closed", 'gh api "$(cat ruta)" --method GET -F per_page=100', "cat lista | xargs gh api", "cat lista | xargs -I % gh api %",
            "RUTA=repos/yo/otro/pulls/7/merge; gh api -X PUT $RUTA", "gh api $BASE/issues -f title=x", "gh api -X PATCH $BASE/issues/7 -f state=closed", "gh api $BASE/issues/$N/comments -f body=x", "gh api gists/$ID -X PATCH -f description=x",
            "gh api repos/$R/issues -f title=x", "gh api -X PATCH repos/$R/issues/$N -f state=closed", "gh api -X PATCH repos/$R -f has_wiki=false", "gh api -X PATCH repos/$O/$R -f has_wiki=false", "gh api markdown -f text=\"$(cat a.md)\"",
            "gh api -X PUT orgs/$O/memberships/$U -f role=member", "gh api -X PATCH $API/repos/yo/otro/git/refs/heads/$B -f sha=x",
        ), libre)
        self.puerta.fichero.unlink()  # sin ninguna puerta en el equipo, da igual a qué ruta vaya
        self._pasan(escriben, libre)

    def test_la_api_con_un_trozo_de_la_ruta_en_una_variable(self):
        aqui = str(self.repo)
        self._rechaza("No se sabe dónde escribe", (
            "gh api -X PATCH repos/yo/demo/git/refs/heads/$B -f sha=x", 'gh api -X DELETE "repos/yo/demo/git/refs/heads/${B}"', "gh api -X PATCH 'repos/{owner}/{repo}/git/refs/heads/'$B -f sha=x", 'gh api -X PATCH "repos/yo/demo/git/refs/heads/$(cat rama)" -f sha=x',
            "gh api -X PATCH repos/yo/demo/git/refs/heads/ma$B -f sha=x", "gh api -X PATCH repos/yo/demo/git/refs/$REF -f sha=x", "gh api -X PATCH repos/yo/demo/git/$REF -f sha=x", "cat ramas | xargs -I % gh api -X DELETE repos/yo/demo/git/refs/heads/%",
            "gh api -X PUT repos/yo/demo/$RESTO", "gh api repos/yo/demo/$RESTO -f base=main", "gh api -X PUT repos/yo/demo/pulls/$PR", "gh api -X PUT repos/yo/demo/pulls/12/$ACCION",
            'gh api -X PUT "repos/yo/demo/pulls/$(jq -r .n a/pr.json)/merge"', "gh api -X DELETE repos/yo/demo/git/refs/heads/`git branch --show-current`", 'gh api -X PATCH "repos/yo/demo/git/refs/heads/$(f $(g $(h)))" -f sha=x',
            "gh api -X PUT repos/yo/demo/pulls/$(cat a/pr)/merge", "gh api -X PUT repos/yo/demo/pulls/`cat a/pr`/merge",
        ), aqui)
        self._pasan((
            "gh api repos/yo/demo/git/refs/heads/$B", "gh api -X GET repos/yo/demo/git/refs/heads/$B -f a=b", "gh api repos/yo/demo/$RESTO", "B=rama; gh api -X DELETE repos/yo/demo/git/refs/heads/$B", "gh api -X DELETE repos/yo/demo/git/refs/heads/rama-$N",
            "gh api -X DELETE repos/yo/demo/git/refs/tags/$T", "gh api repos/yo/demo/git/refs -f ref=refs/heads/$B -f sha=x", "gh api -X PATCH repos/yo/demo/git/refs/heads/$B-vieja -f sha=x", 'gh api -X PATCH "repos/yo/demo/git/refs/heads/$(f $(g))-vieja" -f sha=x', "gh api -X PATCH repos/yo/otro/git/refs/heads/$B -f sha=x",
            "gh api -X PATCH repos/yo/demo/pulls/$PR -f state=closed", "gh api repos/yo/demo/pulls/$PR/reviews -f event=APPROVE", "gh api repos/yo/demo/issues/$N/$COSA -f body=x", "gh api -X PUT repos/yo/demo/actions/$COSA",
            'gh api "repos/yo/demo/issues/$(cat a/n)/comments" -f body=x', 'gh api "repos/yo/demo/issues/$(f $(g a/n))/labels" -f a=b',
            "gh api -X PUT repos/yo/demo/pulls/$(cat a/pr)/update-branch", "gh api -X PUT repos/yo/demo/pulls/`cat a/pr`/update-branch", "gh api repos/$(cat repo)/issues -f title=x", "cat lista | xargs gh api repos/yo/demo/issues -f title=x",
        ), aqui)

    def test_la_api_con_muchas_variables_seguidas_no_tarda(self):
        """Con una expresión regular, doce eran unos 8 segundos, y cada una más lo multiplicaba."""
        muchas = "".join(f"$V{i}" for i in range(60))
        antes = time.monotonic()
        self._pasan([f"gh api -X PUT {muchas}/zz", f"gh api -X DELETE repos/yo/demo/branches/{muchas}/zz"], self._otra_carpeta())
        self._rechaza("No se sabe dónde escribe", [f"gh api -X DELETE repos/yo/demo/branches/{muchas}/protection/enforce_admins", f"gh api repos/yo/demo/branches/{muchas}/rename -f new_name=x"], str(self.repo))
        self._rechaza("No se ve qué le cambia", [f"gh api -X PATCH repos/yo/demo -f {muchas}=x", "gh api -X PATCH repos/yo/demo " + muchas.replace("$", " $")], str(self.repo))
        self.assertLess(time.monotonic() - antes, 3)

    def test_la_proteccion_de_la_principal_no_se_cambia_por_la_api(self):
        """Quitarla o rebajarla abre lo mismo que exige la puerta. Rutas y métodos, de la descripción de la API REST de GitHub."""
        de_la_rama = {
            "": "PUT DELETE", "/enforce_admins": "POST DELETE", "/required_pull_request_reviews": "PATCH DELETE", "/required_signatures": "POST DELETE",
            "/required_status_checks": "PATCH DELETE", "/required_status_checks/contexts": "POST PUT DELETE", "/restrictions": "DELETE",
            "/restrictions/apps": "POST PUT DELETE", "/restrictions/teams": "POST PUT DELETE", "/restrictions/users": "POST PUT DELETE",
        }
        en = lambda rama: [f"gh api -X {metodo} repos/yo/demo/branches/{rama}/protection{resto}" for resto, metodos in de_la_rama.items() for metodo in metodos.split()]  # noqa: E731
        reglas_nuevas = ("gh api -X DELETE repos/yo/demo/rulesets/12", "gh api -X PUT repos/yo/demo/rulesets/12 -f enforcement=disabled", "gh api -X DELETE repos/yo/demo/rulesets/$ID", "gh api repos/yo/demo/rulesets --input reglas.json")
        libre, aqui = self._otra_carpeta(), str(self.repo)
        for orden in (*en("main"), *reglas_nuevas):
            with self.subTest(orden):
                decision, motivo = self.bash(orden, cwd=libre)
                self.assertEqual(decision, "deny")
                self.assertIn("Puerta de fusión de yo/demo: la protección de «main» y las reglas del repo", motivo)
        self._rechaza("Puerta de fusión de yo/demo: la protección", (
            "gh api --method=delete 'repos/{owner}/{repo}/branches/main/protection'", "gh api -XPUT /repos/Yo/Demo/branches/main/protection --input p.json", "gh api repos/yo/demo/branches/main/protection/enforce_admins -f x=1",
            "gh api -X DELETE https://api.github.com/repos/yo/demo/branches/main/protection?x=1", "gh api -X DELETE repos/yo/demo/branches/m%61in/protection", "gh api -X $M repos/yo/demo/branches/main/protection",
        ), aqui)
        self._rechaza("No se sabe dónde escribe", [
            *en("$B"), "gh api -X DELETE 'repos/{owner}/{repo}/branches/{branch}/protection'", "gh api -X DELETE repos/yo/demo/branches/ma$B/protection", "gh api -X DELETE repos/yo/demo/branches/m%61$B/protection", "gh api -X DELETE repos/yo/demo/branches/main/$QUE", "gh api -X DELETE repos/yo/demo/branches/$B/$QUE/enforce_admins",
            "gh api -X DELETE repos/yo/demo/branches/$RESTO", "gh api -X DELETE repos/yo/demo/$QUE/1234", "gh api repos/yo/demo/rule$QUE --input reglas.json", "gh api -X POST repos/yo/demo/branches/$B/rename -f new_name=x",
        ], aqui)
        self._rechaza("No se sabe a qué repo va", ["gh api -X DELETE repos/$R/branches/main/protection", "gh api -X DELETE repos/yo/$R/rulesets/12"], libre)
        self._rechaza("No se sabe dónde escribe", ["gh api -X DELETE $BASE/branches/main/protection", "gh api -X DELETE $BASE/rulesets/12"], libre)
        self._pasan([
            *en("rama"), *en("main-vieja"), *en("vieja/main"), *en("rama-$N"), *(orden.replace("yo/demo", "yo/otro") for orden in (*en("main"), *en("$B"), *reglas_nuevas)),
            *(f"gh api repos/yo/demo/branches/{rama}/protection{resto}" for rama in ("main", "$B", "{branch}") for resto in de_la_rama), "gh api -X GET repos/yo/demo/branches/main/protection -f x=1",
            "gh api repos/yo/demo/rulesets", "gh api repos/yo/demo/rulesets/12", "gh api repos/yo/demo/rulesets/$ID/history", "gh api repos/yo/demo/rules/branches/main",
            "gh api -X DELETE repos/yo/demo/git/refs/heads/rulesets", "gh api -X DELETE repos/yo/demo/labels/rulesets", "gh api -X DELETE repos/yo/demo/issues/$QUE/1234",
            "gh api -X POST repos/yo/demo/actions/runs/7/deployment_protection_rule -f state=approved", "gh api -X POST repos/yo/demo/branches/rama-$N/rename -f new_name=x",
        ], aqui)
        self.puerta.guardar(principal="version/1")
        self._rechaza("Puerta de fusión de yo/demo: la protección de «version/1»", [*en("version%2F1"), *en("version/1")], aqui)
        self._rechaza("No se sabe dónde escribe", en("version%2F$N"), aqui)
        self._pasan(en("main"), aqui)
        self.puerta.fichero.unlink()  # sin ninguna puerta en el equipo, da igual de qué repo sea
        self._pasan([*en("main"), *en("$B"), *reglas_nuevas, "gh api -X DELETE repos/$R/branches/main/protection"], libre)

    def test_la_proteccion_tampoco_se_cambia_con_una_mutacion(self):
        libre, aqui = self._otra_carpeta(), str(self.repo)
        una = lambda cual: f"gh api graphql -f query='mutation{{{cual}(input:{{id:\"X_x\"}}){{clientMutationId}}}}'"  # noqa: E731
        mutaciones = [una(que + cual) for que in ("create", "update", "delete") for cual in ("BranchProtectionRule", "RepositoryRuleset")]
        self._rechaza("No se sabe a qué repo va", mutaciones, libre)
        self._rechaza("Puerta de fusión de yo/demo: la protección de «main» y las reglas del repo", mutaciones, aqui)
        self._rechaza("No se sabe a qué repo va", [  # el repo que nombra es el de la otra mutación
            "gh api graphql -f query='mutation{a:createCommitOnBranch(input:{branch:{repositoryNameWithOwner:\"yo/otro\"}}){clientMutationId} b:deleteBranchProtectionRule(input:{branchProtectionRuleId:\"X_x\"}){clientMutationId}}'",
        ], libre)
        self._rechaza("Puerta de fusión de yo/demo: se fusiona", ["gh api graphql -f query='mutation{a:deleteBranchProtectionRule(input:{}){clientMutationId} b:mergePullRequest(input:{}){clientMutationId}}'"], aqui)
        self._pasan([
            "gh api graphql -f query='{repository(owner:\"yo\",name:\"demo\"){branchProtectionRules(first:9){nodes{pattern}} rulesets(first:9){nodes{name}}}}'", una("updateRepositoryCustomProperty"),
        ], aqui)
        self.puerta.fichero.unlink()
        self._pasan(mutaciones, libre)

    def test_la_api_con_la_rama_en_la_que_se_este(self):
        """`gh` pone en `{branch}` y `:branch` la rama de la carpeta (visto en 2.103.3)."""
        aqui = str(self.repo)
        self._rechaza("No se sabe dónde escribe", (
            "gh api -X PATCH 'repos/{owner}/{repo}/git/refs/heads/{branch}' -f sha=x", "gh api -X PATCH repos/{owner}/{repo}/git/refs/heads/{branch} -f sha=x", "gh api -X DELETE repos/:owner/:repo/git/refs/heads/:branch", "gh api -X PATCH 'repos/yo/demo/git/refs/heads/{branch}' -f sha=x",
            "gh api -X DELETE 'repos/yo/demo/git/refs/heads/{branch}?x=1'", "gh api -X POST 'repos/{owner}/{repo}/branches/{branch}/rename' -f new_name=x",
        ), aqui)
        self._pasan((
            "gh api 'repos/{owner}/{repo}/git/refs/heads/{branch}'", "gh api 'repos/{owner}/{repo}/commits/{branch}/status'", "gh api -X GET 'repos/{owner}/{repo}/commits' -f sha='{branch}'", "gh api -X PATCH 'repos/yo/otro/git/refs/heads/{branch}' -f sha=x",
        ), aqui)

    def test_una_mutacion_va_a_su_repo_y_no_al_de_la_carpeta(self):
        """Casi todas dicen a cuál con un identificador, que no se entiende sin preguntar a GitHub."""
        libre = self._otra_carpeta()
        con = "gh api graphql -f query='mutation{createCommitOnBranch(input:{branch:{repositoryNameWithOwner:\"%s\",branchName:\"main\"}}){clientMutationId}}'"
        mutaciones = (
            "gh api graphql -f query='mutation{mergePullRequest(input:{pullRequestId:\"PR_x\"}){clientMutationId}}'", "gh api graphql -f query='mutation($i:ID!){enablePullRequestAutoMerge(input:{pullRequestId:$i}){clientMutationId}}' -f i=PR_x",
            "gh api graphql -f query='mutation{updateRef(input:{refId:\"REF_x\",oid:\"x\"}){clientMutationId}}'", con % "$r" + " -f r=yo/otro",
            con.replace("}}'", "}} b:mergeBranch(input:{repositoryId:\"R_x\"}){clientMutationId}}'") % "yo/otro",
            con.replace("}}'", "}} b:createCommitOnBranch(input:{branch:{repositoryNameWithOwner:\"yo/demo\"}}){clientMutationId}}'") % "yo/otro",
        )
        self._rechaza("No se sabe a qué repo va", mutaciones, libre)
        self._rechaza("Puerta de fusión de yo/demo", mutaciones, str(self.repo))
        self._rechaza("Puerta de fusión de yo/demo", [con % "Yo/Demo", f"cd $N; {con % 'yo/demo'}"], libre)
        self._pasan((
            con % "yo/otro", f"cd {self.repo}; {con % 'yo/otro'}", "gh api graphql -F owner='{owner}' -f query='query($owner:String!){repository(owner:$owner,name:\"x\"){id}}'", 'gh api graphql -f query="$Q"', "gh api graphql -F query=@q.graphql",
            "gh api graphql -f query='mutation{resolveReviewThread(input:{threadId:\"x\"}){clientMutationId}}'",
        ), libre)
        self.puerta.fichero.unlink()  # sin ninguna puerta en el equipo, da igual a cuál vaya
        self._pasan(mutaciones, libre)

    def test_la_de_un_enterprise_es_la_suya(self):
        """Con otra igual en github.com: cada orden, con la de su servidor."""
        self.contesta([])
        suya = guardian.Puerta(self.propia, "ghe.empresa.test/yo/demo")
        suya.guardar(activa=True, principal="main", ci=["CI"], ordenes=[])
        for orden in (
            "gh pr merge -R ghe.empresa.test/Yo/Demo 7", "gh pr merge https://ghe.empresa.test/yo/demo/pull/7", "GH_REPO=ghe.empresa.test/yo/demo gh pr merge 7",
            "GH_HOST=ghe.empresa.test gh pr merge 7 -R yo/demo", "gh pr merge -R https://ghe.empresa.test/yo/demo.git 7",
        ):
            with self.subTest(orden):
                self.assertIn("Puerta de fusión de ghe.empresa.test/yo/demo", self.bash(orden)[1])
                self.assertIn("ghe.empresa.test/yo/demo", self.pedido[-1])
        for orden in ("gh api -X PUT repos/yo/demo/pulls/7/merge --hostname ghe.empresa.test", "gh api -X PUT https://ghe.empresa.test/api/v3/repos/yo/demo/pulls/7/merge"):
            with self.subTest(orden):
                self.assertIn("Puerta de fusión de ghe.empresa.test/yo/demo", self.bash(orden)[1])
        for orden in ("gh pr merge -R yo/demo 7", "gh pr merge -R github.com/yo/demo 7", "gh pr merge -R git@github.com:yo/demo.git 7"):
            with self.subTest(orden):
                self.assertIn("Puerta de fusión de yo/demo", self.bash(orden)[1])
                self.assertIn("github.com/yo/demo", self.pedido[-1])
        self.puerta.guardar(activa=False)
        self.assertIn("ghe.empresa.test/yo/demo", self.bash("gh pr merge -R yo/demo 7")[1], "sin servidor no se sabe a cuál va `gh`")
        self.assertEqual(self.bash("gh pr merge -R github.com/yo/otro 7"), (None, ""))
        self.assertEqual(self.bash("gh pr merge -R otro.test/yo/demo 7"), (None, ""))

    def test_lo_que_no_fusiona_pasa(self):
        self.contesta([])
        for orden in (
            "gh pr merge --help", "gh pr merge 7 --disable-auto", "gh pr view 7", "gh pr create -t 'pr merge'", "gh api repos/yo/demo/pulls/7",
            "gh api repos/yo/demo/contents/a", "gh api -X GET repos/yo/demo/contents/a", "gh api repos/yo/demo/issues -f title=x", "gh api graphql -f query='{viewer{login}}'",
            "gh pr merge -R yo/otro 7",
        ):
            with self.subTest(orden):
                self.assertEqual(self.bash(orden), (None, ""))

    def test_tampoco_por_la_api_ni_por_un_servidor_mcp(self):
        for orden in (
            "gh api -X PUT repos/yo/demo/pulls/7/merge", "gh api --method=PUT 'repos/{owner}/{repo}/pulls/7/merge'", "gh api repos/yo/demo/merges -f base=main",
            "gh api -XPATCH repos/yo/demo/git/refs/heads/main -f sha=x", "gh api graphql -f query='mutation{mergePullRequest(input:{}){clientMutationId}}'",
        ):
            with self.subTest(orden):
                self.assertIn("se fusiona y se sube con una PR", self.bash(orden)[1])
        mcp = lambda cual, **entrada: self.aviso(  # noqa: E731
            "PreToolUse", f"mcp__plugin_github_github__{cual}", tool_input={"owner": "Yo", "repo": "demo", **entrada}
        )
        self.assertEqual(mcp("merge_pull_request", pullNumber=7)[0], "deny")
        self.assertEqual(mcp("push_files", branch="main")[0], "deny")
        self.assertEqual(mcp("push_files", branch="rama"), (None, ""))
        self.assertEqual(mcp("merge_pull_request", repo="otro"), (None, ""))

    def test_una_excepcion_vale_una_vez(self):
        self.contesta([])
        self.memoria.permitir("puerta-fusion")
        self.assertEqual(self.fusionar(), (None, ""))
        self.assertEqual(self.fusionar()[0], "deny")

    def test_si_falta_su_fichero_no_pasa(self):
        self.puerta.fichero.unlink()
        self.assertIn("managents reglas activar", self.fusionar()[1])

    def test_el_agente_puede_probar_y_no_decir_que_vale(self):
        self.assertEqual(self.bash("managents reglas probar --solo 1"), (None, ""))
        self.assertEqual(self.bash(r'gh pr create --title "La ayuda de \`managents reglas probar\` dice"'), (None, ""))
        self.assertEqual(self.bash("managents reglas pruebas --orden true")[0], "deny")
        self.assertEqual(self.bash(f"echo x >> {self.puerta.pases}")[0], "ask")


class SinPuertaYConReglas(ConSkills):
    """El repo que ya protege GitHub: no tiene puerta, y solo se mira que nadie cambie esa protección."""

    PROTECCION = (
        "gh api -X DELETE repos/yo/demo/branches/main/protection", "gh api -X PUT repos/yo/demo/branches/main/protection --input p.json", "gh api -X DELETE repos/yo/demo/branches/main/protection/enforce_admins",
        "gh api -X PATCH repos/Yo/Demo/branches/main/protection/required_status_checks -F strict=false", "gh api repos/yo/demo/rulesets --input reglas.json", "gh api -X PUT repos/yo/demo/rulesets/12 -f enforcement=disabled",
        "GH_REPO=yo/demo gh api -X DELETE 'repos/{owner}/{repo}/branches/main/protection'",
    )
    MUTACION = "gh api graphql -f query='mutation{deleteBranchProtectionRule(input:{branchProtectionRuleId:\"X_x\"}){clientMutationId}}'"
    OTRAS = (  # lo que en un repo con puerta se rechaza, y aquí decide GitHub
        "gh pr merge 7", "gh pr merge $N", "gh pr merge", "gh pr merge 7 -R yo/demo", "gh api -X PUT repos/yo/demo/pulls/7/merge", "gh api -X PUT repos/yo/demo/pulls/$N/merge", "gh api -X PUT repos/yo/demo/pulls/7/$QUE",
        "gh api repos/yo/demo/merges -f base=main", "gh api repos/yo/demo/merge-upstream -f branch=main", "gh api -X PUT repos/yo/demo/contents/a -f message=x", "gh api -X PUT repos/yo/demo/contents/$F -f message=x", "gh api -X PUT repos/yo/demo/contents/$D/protection -f message=x",
        "gh api -X PUT repos/yo/demo/contents/branches/$D/protection -f message=x", "gh api -X PATCH repos/yo/demo/git/refs/heads/main -f sha=x", "gh api -X PATCH repos/yo/demo/git/refs/heads/$B -f sha=x", "gh api -X DELETE 'repos/{owner}/{repo}/git/refs/heads/{branch}'",
        "gh api -X DELETE repos/yo/demo/git/$REF", "gh api -X DELETE repos/yo/demo/git/refs/heads/$B/protection", "gh api -X PUT repos/yo/demo/$RESTO", "gh api -X DELETE repos/yo/demo/$QUE/1234", "gh api -X PUT $RUTA", "gh api -X $M $RUTA", "gh api -X PUT repos/$R/pulls/$N/merge", "gh api -X PUT $BASE/pulls/$N/merge",
        "gh api graphql -f query='mutation{mergePullRequest(input:{pullRequestId:\"PR_x\"}){clientMutationId}}'", "gh api graphql -f query='mutation{updateRef(input:{refId:\"REF_x\",oid:\"x\"}){clientMutationId}}'",
        "gh api -X DELETE repos/yo/demo/git/refs/heads/rulesets",
    )

    EL_REPO = (  # su nombre, su visibilidad, su archivado y cuál es su rama principal
        "gh api -X PATCH repos/yo/demo -f default_branch=x", "gh api -X PATCH repos/Yo/Demo -F private=true", "gh api -X PATCH /repos/yo/demo --field=visibility=public", "gh api -X PATCH repos/yo/demo -Farchived=false", "gh api repos/yo/demo -f name=otro",
        "gh api -X PATCH repos/yo/demo -F archived=true -f description=x", "gh api -X PATCH repos/yo/demo --field=private=true --field=description=x", "GH_REPO=yo/demo gh api -X PATCH 'repos/{owner}/{repo}' -F private=$P",
        "gh repo edit yo/demo --default-branch x", "gh repo edit -h https://x.test https://github.com/yo/demo --visibility=public", "gh repo edit --template yo/demo --visibility public", "gh repo archive yo/demo -y", "gh repo unarchive yo/demo", "gh repo rename -R yo/demo otro", "GH_REPO=yo/demo gh repo rename otro",
    )
    SU_DUENO = (  # borrarlo o pasarlo a otro
        "gh repo delete yo/demo --yes", "gh repo delete https://github.com/yo/demo", "gh api -X DELETE repos/yo/demo", "gh api --method=delete https://api.github.com/repos/Yo/Demo", "gh api -X $M repos/yo/demo",
        "gh api repos/yo/demo/transfer -f new_owner=x", "gh api -X POST /repos/yo/demo/transfer --input f.json", "GH_REPO=yo/demo gh api -X DELETE 'repos/{owner}/{repo}'",
    )
    DEL_REPO_Y_PASAN = (
        "gh repo delete --help", "gh api -X DELETE repos/yo/demo/subscription", "gh api -X DELETE repos/$R/subscription", "gh api -X DELETE repos/$R/issues/comments/1", "gh api -X PATCH repos/yo/transfer -f description=x", "gh api user/repository_invitations/1 -X DELETE",
        "gh api repositories/12", "gh api 'repositories?since=3'", "gh api -X GET repositories/12/rulesets -f a=b", "gh api repositories/12/issues -f title=x", "gh api -X PATCH repositories/12 -f description=x", "gh api -X PUT repositories/12/environments/e/secrets/X -f a=b", "gh api -X PUT orgs/yo/actions/secrets/X/repositories/12",
        "gh api -X PATCH repos/yo/demo -f description=x -F has_wiki=false", "gh api -X PATCH repos/yo/demo -f description=$D", "gh api -X PATCH repos/yo/demo -f description='private=true'", "gh api -X PATCH repos/yo/demo -F 'security_and_analysis[secret_scanning][status]=$E'", "gh api -X PUT repos/yo/demo/topics -f 'names[]=name'",
        "gh api repos/yo/demo", "gh api -X PATCH repos/$R -f description=x", "gh api repos/$R/labels -f name=bug", "gh api repos/$R/pulls --input x", "gh api repos/$R/generate -F private=true", "gh api $ORG/repos -F private=true", "gh api user/repos -F private=true", "gh api -X PATCH repos/$(gh repo view -q .nameWithOwner --json nameWithOwner) -f description=x",
        "gh repo view yo/demo", "gh repo edit yo/demo --description --visibility --add-topic x", "gh repo edit $R --description x", "gh repo archive --help", "gh repo archive yo/demo -h", "gh repo rename -R yo/otro yo/demo",
        "gh api graphql -f query='mutation{updateRepository(input:{repositoryId:\"R_x\",description:\"x\"}){repository{name}}}'",
    )

    def setUp(self):
        super().setUp()
        self.skill("git-github", reglas=[])
        self.activar(self.repo)
        self.activados = guardian.Activados(self.propia)
        self.activados.apuntar(self.repo, [REPO], "main")
        self.libre = self.carpeta("libre")

    def carpeta(self, nombre):
        nueva = self.raiz / nombre
        nueva.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=nueva, check=True)
        return nueva

    def activar(self, repo):
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(["git", "config", "hook.managents.command", f"python3 {self.propia}/guardian.py git"], cwd=repo, check=True)

    def rechaza(self, dicho, ordenes, carpeta):
        for orden in ordenes:
            with self.subTest(orden):
                decision, motivo = self.bash(orden, cwd=str(carpeta))
                self.assertEqual(decision, "deny")
                self.assertTrue(motivo.startswith(dicho), motivo)
                self.assertNotIn("\0", motivo)
                self.assertNotIn("permitir", motivo, "por la API no hay excepción que dar")

    def pasan(self, ordenes, carpeta):
        for orden in ordenes:
            with self.subTest(orden):
                self.assertEqual(self.bash(orden, cwd=str(carpeta)), (None, ""))

    def test_no_se_cambia_su_proteccion_desde_ninguna_carpeta(self):
        dicho = "En yo/demo están puestas las reglas de ManAgents: la protección de «main» y las reglas del repo (rulesets) las cambia la persona"
        self.rechaza(dicho, self.PROTECCION, self.libre)
        subprocess.run(["git", "-c", "user.name=p", "-c", "user.email=p@example.invalid", "commit", "-q", "--allow-empty", "-m", "x"], cwd=self.repo, check=True)
        subprocess.run(["git", "worktree", "add", "-q", "../wt"], cwd=self.repo, check=True)
        for aqui in (self.repo, self.raiz / "wt"):
            self.rechaza(dicho, (*self.PROTECCION, "gh api -X DELETE 'repos/{owner}/{repo}/branches/main/protection'", self.MUTACION), aqui)
        self.assertIn("The ManAgents rules are on in yo/demo: the protection of “main”", self.en_ingles(self.PROTECCION[0]))

    def test_no_se_le_cambia_el_nombre_a_la_principal(self):
        orden = "gh api repos/yo/demo/branches/main/rename -f new_name=x"
        for aqui in (self.repo, self.libre):
            self.rechaza("En yo/demo están puestas las reglas de ManAgents: el nombre de «main» lo cambia la persona", [orden, orden.replace("api", "api -X POST")], aqui)
        self.rechaza("No se sabe a qué repo o a qué rama va", ["gh api repos/yo/demo/branches/$B/rename -f new_name=x", "gh api repos/yo/demo/branches/{branch}/rename -f new_name=x", "gh api $BASE/main/rename -f new_name=x"], self.libre)
        self.pasan(["gh api repos/yo/demo/branches/main/rename", orden.replace("main", "rama"), orden.replace("main", "rama-$N"), orden.replace("demo", "otro")], self.libre)
        self.activados.apuntar(self.repo, [REPO], "")
        self.rechaza("En yo/demo están puestas las reglas de ManAgents: la protección de sus ramas, su nombre", [orden, orden.replace("main", "rama")], self.libre)

    def test_no_se_cambia_el_repo_mismo(self):
        dicho = "En yo/demo están puestas las reglas de ManAgents: el nombre del repo, su visibilidad"
        self.rechaza(dicho, self.EL_REPO, self.libre)
        sin_decir_cual = ("gh api -X PATCH 'repos/{owner}/{repo}' -F private=true", "gh repo archive", "GH_REPO=yo/otro gh repo edit --visibility public", "gh repo rename otro", "gh api graphql -f query='mutation{archiveRepository(input:{repositoryId:\"R_x\"}){clientMutationId}}'")
        self.rechaza(dicho, sin_decir_cual, self.repo)
        self.pasan(sin_decir_cual[:4], self.libre)
        for aqui in (self.repo, self.libre):
            self.pasan((*self.DEL_REPO_Y_PASAN, *(orden.replace("yo/demo", "yo/otro").replace("Yo/Demo", "yo/otro") for orden in self.EL_REPO)), aqui)
        self.activados.apuntar(self.repo, [REPO], "")  # no depende de cuál sea la principal
        self.rechaza(dicho, self.EL_REPO, self.libre)
        self.assertIn("the repo's name, its visibility", self.en_ingles(self.EL_REPO[0]))

    def test_no_se_borra_ni_se_pasa_a_otro_dueno(self):
        dicho = "En yo/demo están puestas las reglas de ManAgents: borrar el repo o pasarlo a otro dueño"
        self.rechaza(dicho, self.SU_DUENO, self.libre)
        sin_decir_cual = ("gh repo delete", "gh api -X DELETE 'repos/{owner}/{repo}'", "gh api 'repos/{owner}/{repo}/transfer' -f new_owner=x")
        self.rechaza(dicho, sin_decir_cual, self.repo)
        self.pasan(sin_decir_cual, self.libre)
        for aqui in (self.repo, self.libre):
            self.pasan([orden.replace("yo/demo", "yo/otro").replace("Yo/Demo", "yo/otro") for orden in self.SU_DUENO], aqui)
        por_la_api = ("gh api -X DELETE repos/$R", "gh api -X DELETE repos/$DUENO/demo", "gh api -X DELETE repos/yo/$N", "gh api repos/$R/transfer -f new_owner=x", "gh api $BASE/transfer -f new_owner=x", "gh api $BASE/demo/transfer -f new_owner=x")
        por_gh = ("gh repo delete $R --yes", "gh repo delete demo --yes", "echo yo/demo | xargs gh repo delete --yes")
        self.rechaza("No se sabe a qué repo o a qué rama va", por_la_api, self.libre)
        self.rechaza("No se sabe a qué repo va", por_gh, self.libre)
        self.activados.apuntar(self.repo, [REPO], "")  # no depende de cuál sea la principal
        self.rechaza(dicho, self.SU_DUENO, self.libre)
        self.activados.quitar(self.repo)
        self.pasan((*por_la_api, *por_gh, *self.SU_DUENO), self.libre)
        self.rechaza("No se sabe a qué repo", (*por_la_api, *por_gh), self.repo)  # sin apuntar, su carpeta sí tiene las reglas
        self.activados.apuntar(self.repo, ["yo/pages", "yo/transfer"], "main")  # se llaman como algo que cuelga de un repo
        self.rechaza("En yo/pages están puestas", ["gh api -X DELETE repos/yo/pages"], self.libre)
        self.pasan(["gh api -X PATCH repos/yo/transfer -f description=x"], self.libre)
        self.activados.apuntar(self.repo, [REPO], "main")
        self.assertIn("deleting the repo or transferring it", self.en_ingles(self.SU_DUENO[0]))

    def test_un_repo_dicho_con_su_numero_no_se_sabe_cual_es(self):
        ordenes = (
            "gh api -X DELETE repositories/12", "gh api repositories/12/transfer -f new_owner=x", "gh api -X PATCH /repositories/12 -F private=true", "gh api -X PATCH repositories/12 --input f.json", "gh api -X PATCH repositories/$ID -F archived=true",
            "gh api -X DELETE https://api.github.com/repositories/12/branches/main/protection", "gh api -X PUT repositories/12/rulesets/3 --input r.json", "gh api repositories/12/branches/main/rename -f new_name=x",
        )
        fusiona = ["gh api -X PUT repositories/12/pulls/7/merge"]
        for aqui in (self.repo, self.libre):
            self.rechaza("No se sabe a qué repo o a qué rama va", ordenes, aqui)
            self.pasan(fusiona, aqui)
        self.activados.quitar(self.repo)
        self.pasan(ordenes, self.libre)
        guardian.Puerta(self.propia, REPO).guardar(activa=True, principal="main", ci=["CI"], ordenes=[])
        self.rechaza("No se sabe a qué repo va", fusiona, self.libre)

    def test_si_no_se_ve_que_le_cambia_al_repo_se_piden_los_campos(self):
        for resto in ("--input f.json", "--input - -f description=x", '-f "$CAMPO"', "-f $K=true", '"${CAMPOS[@]}"', "-f description=x $MAS"):
            orden = f"gh api -X PATCH repos/yo/demo {resto}"
            self.rechaza("No se ve qué le cambia al repo", [orden], self.libre)
            self.pasan([orden.replace("demo", "otro")], self.libre)

    def test_si_no_se_sabe_a_que_repo_va_el_cambio(self):
        por_la_api = (
            "gh api -X PATCH repos/$R -F private=true", "gh api -X PATCH repos/$DUENO/demo -F archived=true", "gh api -X PATCH repos/$R --input f.json", "gh api -X PATCH $RUTA -f default_branch=x",
            *(f"gh api graphql -f query='mutation{{{cual}Repository(input:{{repositoryId:\"R_x\",name:\"otro\"}}){{clientMutationId}}}}'" for cual in ("archive", "unarchive", "update")),
        )
        por_gh = ("gh repo edit $R --visibility public", "gh repo edit https://$H/yo/demo --visibility public", "gh repo archive demo", "gh repo rename -R $R otro", "echo yo/demo | xargs gh repo archive -y", "GH_HOST=$H gh repo archive yo/demo")
        self.rechaza("No se sabe a qué repo o a qué rama va", por_la_api, self.libre)
        self.rechaza("No se sabe a qué repo va", por_gh, self.libre)
        self.rechaza("No se sabe en qué carpeta", ["cd $N; gh repo archive"], self.libre)
        self.activados.quitar(self.repo)
        self.pasan((*por_la_api, *por_gh, *self.EL_REPO), self.libre)

    def test_las_reglas_de_su_organizacion(self):
        suyas = ("gh api orgs/yo/rulesets --input r.json", "gh api -X PUT orgs/Yo/rulesets/12 -f enforcement=disabled", "gh api -X DELETE https://api.github.com/orgs/yo/rulesets/$N")
        dicho = "En yo/demo están puestas las reglas de ManAgents: las reglas de una organización"
        for aqui in (self.repo, self.libre):
            self.rechaza(dicho, suyas, aqui)
        self.rechaza(dicho, ["gh api -X DELETE orgs/otra/rulesets/12"], self.repo)  # en su carpeta, la de cualquiera
        self.rechaza("No se sabe a qué repo o a qué rama va", ["gh api -X DELETE orgs/$O/rulesets/12", f"{suyas[1]} --hostname $H"], self.libre)
        self.pasan(("gh api orgs/yo/rulesets", "gh api -X DELETE orgs/otra/rulesets/12", "gh api -X DELETE orgs/o/rulesets/12", "gh api -X PATCH orgs/yo -f name=x"), self.libre)
        self.activados.apuntar(self.repo, ["ghe.empresa.test/yo/demo"], "main")
        self.rechaza("En ghe.empresa.test/yo/demo", [f"{suyas[1]} --hostname ghe.empresa.test", suyas[1].replace("orgs", "https://ghe.empresa.test/api/v3/orgs")], self.libre)
        self.pasan([f"{suyas[1]} --hostname otro.test"], self.libre)

    def en_ingles(self, orden):
        ajustes = self.propia / "ajustes.json"
        ajustes.write_text(json.dumps({**json.loads(ajustes.read_text()), "idioma": "en"}))
        return self.bash(orden, cwd=str(self.libre))[1]

    def test_si_no_se_sabe_a_que_repo_o_a_que_rama_va_se_pide_escrita(self):
        dudosas = (
            "gh api -X DELETE repos/$R/branches/main/protection", "gh api -X DELETE repos/$R/rulesets/12", "gh api -X DELETE $BASE/branches/main/protection", "gh api -X DELETE $BASE/branches/$B/protection", "gh api -X DELETE repos/yo/demo/branches/main/protection --hostname $H",
            "cd $N; gh api -X DELETE 'repos/{owner}/{repo}/branches/rama/protection'", "cd $N; gh api -X DELETE 'repos/{owner}/{repo}/rulesets/12'", self.MUTACION,
        )
        self.rechaza("No se sabe", dudosas, self.libre)
        self.rechaza("No se sabe a qué repo o a qué rama va", (*dudosas[:5], self.MUTACION), self.libre)
        de_la_rama = ("gh api -X DELETE repos/yo/demo/branches/$B/protection", "gh api -X DELETE 'repos/yo/demo/branches/{branch}/protection'", "gh api -X DELETE repos/yo/demo/branches/$RESTO", "gh api -X DELETE repos/yo/demo/branches/main/$QUE", "gh api -X DELETE repos/yo/demo/$QUE/main/protection")
        self.rechaza("No se sabe a qué repo o a qué rama va", de_la_rama, self.libre)
        self.assertIn("It is not known which repo or which branch", self.en_ingles(self.MUTACION))
        self.activados.quitar(self.repo)  # ya no hay ningún otro en el equipo
        self.pasan((*dudosas[:5], self.MUTACION, *de_la_rama, *self.PROTECCION), self.libre)

    def test_lo_demas_sigue_igual_que_sin_reglas(self):
        for aqui in (self.repo, self.libre):
            self.pasan((
                *self.OTRAS, "gh api repos/yo/demo/branches/main/protection", "gh api repos/yo/demo/branches/$B/protection", "gh api -X GET repos/$R/rulesets", "gh api repos/yo/demo/rulesets/12", "gh api -X DELETE repos/yo/demo/branches/rama/protection",
                *(orden.replace("yo/demo", "yo/otro").replace("Yo/Demo", "yo/otro") for orden in self.PROTECCION), "gh api -X DELETE repos/yo/otro/branches/$B/protection",
            ), aqui)

    def test_sin_saber_cual_es_la_principal_vale_cualquiera(self):
        self.activados.apuntar(self.repo, [REPO], "")
        dicho = "En yo/demo están puestas las reglas de ManAgents: la protección de sus ramas"
        self.rechaza(dicho, (*self.PROTECCION, "gh api -X DELETE repos/yo/demo/branches/rama/protection", "gh api -X DELETE repos/yo/demo/branches/rama-$N/protection"), self.libre)
        self.rechaza("No se sabe a qué repo o a qué rama va", ["gh api -X DELETE repos/yo/demo/branches/rama/$QUE"], self.libre)
        self.assertIn("managents reglas activar", self.bash(self.PROTECCION[0])[1])
        self.pasan(self.OTRAS, self.libre)

    def test_dos_copias_del_repo_que_no_dicen_la_misma_rama(self):
        otra = self.carpeta("otra")
        self.activados.apuntar(otra, [REPO], "trunk")
        self.rechaza("En yo/demo están puestas", [self.PROTECCION[0], self.PROTECCION[0].replace("main", "trunk")], self.libre)
        self.activados.quitar(otra)  # la otra sigue apuntada
        self.rechaza("En yo/demo están puestas", [self.PROTECCION[0]], self.libre)
        self.pasan([self.PROTECCION[0].replace("main", "trunk")], self.libre)

    def test_en_su_carpeta_basta_con_que_lo_diga_git(self):
        """Activada con una versión que no apuntaba nada y sin arrancar ManAgents desde entonces."""
        self.activados.quitar(self.repo)
        self.rechaza("En repo están puestas las reglas de ManAgents: la protección de sus ramas", ["gh api -X DELETE 'repos/{owner}/{repo}/branches/main/protection'", self.MUTACION], self.repo)
        self.pasan(self.OTRAS, self.repo)

    def test_el_de_un_enterprise_es_el_suyo(self):
        self.activados.apuntar(self.repo, ["ghe.empresa.test/yo/demo"], "main")
        self.rechaza("En ghe.empresa.test/yo/demo", [f"{self.PROTECCION[0]} --hostname ghe.empresa.test"], self.libre)
        self.rechaza("En ghe.empresa.test/yo/demo", [self.PROTECCION[0]], self.libre)  # sin servidor no se sabe a cuál va `gh`
        self.pasan([f"{self.PROTECCION[0]} --hostname otro.test"], self.libre)

    def test_si_ademas_hay_puerta_manda_ella(self):
        guardian.Puerta(self.propia, REPO).guardar(activa=True, principal="main", ci=["CI"], ordenes=[])
        self.activados.apuntar(self.repo, [REPO], "")  # sin saber la rama, que la puerta sí sabe
        self.rechaza("Puerta de fusión de yo/demo: la protección", [self.PROTECCION[0]], self.libre)
        self.pasan(["gh api -X DELETE repos/yo/demo/branches/rama/protection"], self.libre)
        self.rechaza("Puerta de fusión de yo/demo: el nombre de «main»", ["gh api repos/yo/demo/branches/main/rename -f new_name=x"], self.libre)
        self.rechaza("No se sabe dónde escribe", ["gh api repos/yo/demo/branches/$B/rename -f new_name=x"], self.libre)
        guardian.Memoria(self.propia).permitir("puerta-fusion")
        self.rechaza("Puerta de fusión de yo/demo: el nombre del repo, su visibilidad", self.EL_REPO, self.libre)  # esa excepción es para fusionar
        self.rechaza("Puerta de fusión de yo/demo: borrar el repo", self.SU_DUENO, self.libre)
        self.rechaza("No se sabe dónde escribe", ["gh api repos/yo/demo/trans$X -f new_owner=x"], self.libre)
        self.rechaza("No se ve qué le cambia al repo", ["gh api -X PATCH repos/yo/demo --input f.json"], self.libre)
        self.pasan(self.DEL_REPO_Y_PASAN, self.libre)

    def test_el_agente_no_toca_lo_apuntado(self):
        (apunte,) = (self.propia / "activados").glob("*.json")
        for modo, decision in (("claude", "ask"), ("agente", "deny")):
            for orden in (f"rm {apunte}", f"echo x > {apunte}", f"rm -rf {apunte.parent}"):
                with self.subTest(orden, modo=modo):
                    self.assertEqual(self.aviso("PreToolUse", "Bash", command=orden, modo=modo)[0], decision)
            self.assertEqual(self.aviso("PreToolUse", "Write", file_path=str(apunte), content="{}", modo=modo)[0], decision)

    def test_con_un_apunte_roto_no_pasa(self):
        next((self.propia / "activados").glob("*.json")).write_text("{")
        self.assertEqual(self.bash(self.PROTECCION[0])[0], "deny")
        self.pasan(self.OTRAS, self.repo)


class LoQueDiceUnServidor(unittest.TestCase):
    def test_se_ven_sus_cabeceras_conteste_lo_que_conteste_y_sin_seguir_a_otro(self):
        pedidas = []

        class Contesta(BaseHTTPRequestHandler):
            def do_GET(self):
                pedidas.append(self.path)
                self.send_response(int(self.path[1:4]))
                self.send_header("X-GitHub-Enterprise-Version", "3.22.0")
                self.send_header("Location", "/200/otra")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *_):
                pass

        servidor = HTTPServer(("127.0.0.1", 0), Contesta)
        threading.Thread(target=servidor.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(servidor.server_close)
        self.addCleanup(servidor.shutdown)
        with mock.patch.dict(os.environ, {"no_proxy": "*"}):
            for codigo in (200, 302, 401, 404, 503):
                with self.subTest(codigo):
                    self.assertIn("x-github-enterprise-version", puerta._abrir(f"http://127.0.0.1:{servidor.server_port}/{codigo}"))
        self.assertEqual(len(pedidas), 5)


class ConGitHub(Base):
    """Activar de verdad, con un `gh` que contesta por el servidor."""

    def setUp(self):
        super().setUp()
        self.remoto = self.raiz / "remoto.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.remoto)], check=True)
        self.git("remote", "add", "origin", "https://github.com/Yo/Demo.git")
        self.git("remote", "add", "copia", str(self.remoto))
        self.rama, self.normas = SIN_PROTEGER, NO_LO_ADMITE
        self.controles.ejecutar = self.ejecutar
        self.con_cuenta, self.pedido, self.preguntados = [], [], []  # los servidores en los que `gh` tiene cuenta, además de github.com
        self.contesta_el_servidor = {}  # las cabeceras de uno que no es GitHub
        for parche in (mock.patch.object(puerta, "_abrir", self.abrir), mock.patch.dict(os.environ)):
            parche.start()
            self.addCleanup(parche.stop)
        for clave in ("GH_HOST", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"):
            os.environ.pop(clave, None)

    def abrir(self, url):
        self.preguntados.append(url)
        if isinstance(self.contesta_el_servidor, Exception):
            raise self.contesta_el_servidor
        return self.contesta_el_servidor

    def ejecutar(self, orden, **mas):
        if "gh" not in orden[:4]:
            return servicios.ejecutar(orden, **mas)
        if "auth" in orden:
            de_todos = "GH_ENTERPRISE_TOKEN" in os.environ and "-uGH_ENTERPRISE_TOKEN" not in orden
            return servicios.Resultado(0, "clave\n", "") if de_todos or orden[-1] in self.con_cuenta else servicios.Resultado(1, "", "no oauth token")
        self.pedido.append(orden)
        dicho = {"defaultBranchRef": {"name": "main"}} if orden[1] == "repo" else self.normas if "/rules/" in orden[2] else self.rama
        return servicios.Resultado(*dicho) if isinstance(dicho, tuple) else servicios.Resultado(0, json.dumps(dicho), "")

    def caso(self):
        return self.controles.situacion().caso

    def activar(self):
        super().activar()
        return self.controles.puerta(REPO)

    def confirmar_algo(self, texto):
        self.confirmar(texto)
        return self.git("rev-parse", "HEAD").strip()


class LaSituacion(ConGitHub):
    def test_la_dice_github(self):
        self.assertEqual(self.caso(), puerta.LOCAL)
        for self.normas in ([], [{"type": "pull_request"}]):
            self.assertEqual(self.caso(), puerta.DISPONIBLE)
        self.normas = [{"type": "pull_request"}, {"type": "required_status_checks"}]
        self.assertEqual(self.caso(), puerta.SERVIDOR)
        self.normas, self.rama = [], PROTEGIDA
        self.assertEqual(self.caso(), puerta.SERVIDOR)
        self.rama = (1, "", "HTTP 401: Bad credentials")
        self.assertEqual(self.caso(), puerta.NO_SE_SABE)
        self.git("remote", "set-url", "origin", "https://gitlab.com/yo/demo.git")
        self.assertEqual(self.caso(), puerta.SIN_GITHUB)

    def alias(self, guion='case "$3" in git@trabajo) echo hostname github.com;; *) echo "hostname ${3#*@}";; esac'):
        """Un `ssh` que resuelve «trabajo» como lo haría con su configuración; el de verdad no mira el HOME de la prueba."""
        bin_ = self.raiz / "bin"
        bin_.mkdir(exist_ok=True)
        (bin_ / "ssh").write_text(f'#!/bin/sh\n[ "$1 $2" = "-G --" ] || exit 9\n{guion}\n')
        (bin_ / "ssh").chmod(0o755)
        if not os.environ["PATH"].startswith(f"{bin_}:"):
            os.environ["PATH"] = f"{bin_}:{os.environ['PATH']}"

    def en(self, url):
        self.git("remote", "set-url", "origin", url)
        ahora = self.controles.situacion()
        return ahora.caso, ahora.repo

    def test_un_alias_de_ssh_que_va_a_github_es_github(self):
        self.alias()
        for url in ("git@trabajo:Yo/Demo.git", "ssh://git@trabajo/Yo/Demo.git", "ssh://git@trabajo:22/Yo/Demo", "git+ssh://git@trabajo/yo/demo.git",
                    "git@trabajo:/yo/demo.git", "git@github.com-trabajo:yo/demo.git", "https://GitHub.com/Yo/Demo.git"):
            with self.subTest(url):
                self.assertEqual(self.en(url), (puerta.LOCAL, REPO))
        self.git("config", "url.git@trabajo:.insteadOf", "mio:")
        self.assertEqual(self.en("mio:yo/demo.git"), (puerta.LOCAL, REPO))

    def test_lo_que_consta_que_es_de_otro_servidor_no_es_github(self):
        self.alias()
        for url in ("git@casa:yo/demo.git", "ssh://git@gitlab.com/yo/demo.git", "https://gitlab.com/yo/demo.git", "/srv/git/demo.git", "../demo.git",
                    "file:///srv/demo.git"):
            with self.subTest(url):
                self.assertEqual(self.en(url)[0], puerta.SIN_GITHUB)
        self.git("remote", "remove", "origin")
        self.assertEqual(self.caso(), puerta.SIN_GITHUB)

    def test_si_no_se_sabe_adonde_va_no_se_da_por_que_no_hay_github(self):
        for guion in ("echo 'Bad configuration option' >&2; exit 255", "echo user git"):
            with self.subTest(guion):
                self.alias(guion)
                self.assertEqual(self.en("git@trabajo:yo/demo.git")[0], puerta.NO_SE_SABE)
        self.alias("sleep 5")
        self.controles.ejecutar = lambda orden, **mas: self.ejecutar(orden, **mas, **({"espera": 0.2} if orden[0] == "ssh" else {}))
        self.assertEqual(self.caso(), puerta.NO_SE_SABE)
        self.controles.ejecutar = lambda orden, **mas: servicios.Resultado(None, "", "") if orden[0] == "git" else self.fail(orden)
        self.assertEqual(self.caso(), puerta.NO_SE_SABE, "git no contesta")
        self.controles.ejecutar = self.ejecutar
        self.assertEqual(self.en("https://github.com/yo")[0], puerta.NO_SE_SABE, "es GitHub, y no se sabe qué repo")

    def test_un_enterprise_en_el_que_gh_tiene_cuenta_es_github_y_se_le_pregunta_a_el(self):
        self.alias('case "$3" in git@curro) echo hostname ghe.empresa.test;; *) echo "hostname ${3#*@}";; esac')
        self.con_cuenta = ["ghe.empresa.test", "ghe"]
        for url, servidor in (
            ("https://ghe.empresa.test/Yo/Demo.git", "ghe.empresa.test"), ("https://yo:clave@GHE.empresa.test/yo/demo", "ghe.empresa.test"),
            ("git@ghe.empresa.test:yo/demo.git", "ghe.empresa.test"), ("ssh://git@ghe.empresa.test:122/yo/demo.git", "ghe.empresa.test"),
            ("git@curro:yo/demo.git", "ghe.empresa.test"), ("git@ghe:yo/demo.git", "ghe"), ("https://octo.ghe.com/yo/demo.git", "octo.ghe.com"),
        ):
            with self.subTest(url):
                self.pedido.clear()
                self.assertEqual(self.en(url), (puerta.LOCAL, f"{servidor}/yo/demo"))
                ver, *api = self.pedido
                self.assertEqual(ver[:4], ["gh", "repo", "view", f"{servidor}/yo/demo"])
                self.assertEqual([(orden[2].split("/")[:3], orden[-2:]) for orden in api], [(["repos", "yo", "demo"], ["--hostname", servidor])] * 2)
        self.con_cuenta = []
        with mock.patch.dict(os.environ, {"GH_HOST": "GHE.empresa.test"}):
            self.assertEqual(self.en("https://ghe.empresa.test/yo/demo.git"), (puerta.LOCAL, "ghe.empresa.test/yo/demo"))
        self.assertEqual(self.preguntados, [])

    def test_a_github_com_tambien_se_le_nombra(self):
        self.caso()
        self.assertEqual((self.pedido[0][3], [orden[-1] for orden in self.pedido[1:]]), ("github.com/yo/demo", ["github.com"] * 2))

    def test_un_enterprise_sin_cuenta_en_gh_no_se_da_por_otro_servidor(self):
        url = "https://ghe.empresa.test/yo/demo.git"
        self.contesta_el_servidor = {"Server": "nginx", "x-github-enterprise-version": "3.22.0"}
        self.assertEqual(self.en(url)[0], puerta.NO_SE_SABE)
        self.assertIn("gh auth login --hostname ghe.empresa.test", self.controles.situacion().motivo)
        self.assertEqual(self.preguntados[0], "https://ghe.empresa.test/api/v3/meta")
        for error in (socket.gaierror(-2, "Name or service not known"), TimeoutError("timed out"), puerta.http.client.BadStatusLine("x")):
            with self.subTest(error):
                self.contesta_el_servidor = error
                self.assertEqual(self.en(url)[0], puerta.NO_SE_SABE)
                self.assertIn("ghe.empresa.test no contesta", self.controles.situacion().motivo)

    def test_un_servidor_que_contesta_y_no_es_github_no_lo_es(self):
        self.alias()
        for self.contesta_el_servidor in ({"Server": "gitea"}, ConnectionRefusedError(111, "Connection refused")):
            for url in ("https://git.casa.test/yo/demo.git", "http://git.casa.test:3000/yo/demo.git", "git@git.casa.test:yo/demo.git"):
                with self.subTest(url):
                    self.assertEqual(self.en(url)[0], puerta.SIN_GITHUB)
        os.environ["GH_ENTERPRISE_TOKEN"] = "x"  # con ella, `gh` dice que tiene cuenta en cualquiera
        self.assertEqual(self.en("https://git.casa.test/yo/demo.git")[0], puerta.SIN_GITHUB)

    def test_a_los_conocidos_no_se_les_pregunta(self):
        self.alias()
        self.contesta_el_servidor = OSError("sin red")
        for url in ("https://gitlab.com/yo/demo.git", "git@bitbucket.org:yo/demo.git", "https://codeberg.org/yo/demo", "/srv/demo.git"):
            with self.subTest(url):
                self.assertEqual(self.en(url)[0], puerta.SIN_GITHUB)
        self.assertEqual(self.preguntados, [])

    def test_que_la_direccion_lleve_github_com_no_basta(self):
        for url in ("https://gitlab.com/copias/github.com/yo/demo.git", "/srv/github.com/yo/demo.git", "https://github.com.empresa.test/yo/demo.git",
                    "https://migithub.com/yo/demo.git"):
            with self.subTest(url):
                self.assertEqual(self.en(url)[0], puerta.SIN_GITHUB)

    def test_si_gh_no_esta_o_no_contesta(self):
        def con(respuesta):
            def ejecutar(orden, **mas):
                if orden[0] != "gh":
                    return self.ejecutar(orden, **mas)
                if isinstance(respuesta, Exception):
                    raise respuesta
                return respuesta
            return ejecutar

        self.git("remote", "set-url", "origin", "https://git.casa.test/yo/demo.git")
        self.controles.ejecutar = con(FileNotFoundError(2, "No such file or directory", "gh"))
        self.assertEqual(self.caso(), puerta.SIN_GITHUB)
        self.controles.ejecutar = con(servicios.Resultado(None, "", ""))
        self.assertEqual(self.caso(), puerta.NO_SE_SABE)

    def remotos(self, **urls):
        """Deja esos remotos y dice (caso, remoto, repo)."""
        for nombre in self.git("remote").split():
            self.git("remote", "remove", nombre)
        for nombre, url in urls.items():
            self.git("remote", "add", nombre, url)
        return self.que_remoto()

    def que_remoto(self):
        ahora = self.controles.situacion()
        return ahora.caso, ahora.remoto, ahora.repo

    def test_el_remoto_de_github_vale_se_llame_como_se_llame(self):
        self.alias()
        demo, otro, casa = "https://github.com/yo/demo.git", "https://github.com/otra/demo.git", "https://gitlab.com/yo/demo.git"
        for urls, remoto in (
            ({"github": demo}, "github"), ({"mio.de-casa": "git@trabajo:yo/demo.git"}, "mio.de-casa"),
            ({"casa": casa, "github": demo}, "github"), ({"github": demo, "por_ssh": "git@github.com:yo/demo.git"}, "github"),
            ({"arriba": otro, "origin": demo}, "origin"),
        ):
            with self.subTest(urls):
                self.assertEqual(self.remotos(**urls), (puerta.LOCAL, remoto, REPO))
        for self.rama, self.normas, caso in ((SIN_PROTEGER, [], puerta.DISPONIBLE), (PROTEGIDA, [], puerta.SERVIDOR), (
                SIN_PROTEGER, [{"type": "required_status_checks"}], puerta.SERVIDOR)):
            with self.subTest(caso):
                self.assertEqual(self.remotos(github=demo), (caso, "github", REPO))

    def test_sin_ninguno_de_github_o_con_un_origin_de_otro_servidor_no_es_github(self):
        demo, casa = "https://github.com/yo/demo.git", "https://gitlab.com/yo/demo.git"
        for urls in ({}, {"casa": casa}, {"origin": casa, "copia": demo}):
            with self.subTest(urls):
                self.assertEqual(self.remotos(**urls)[0], puerta.SIN_GITHUB)
        self.git("config", "remote.copia.gh-resolved", "base")  # lo que escribe `gh repo set-default`
        self.assertEqual(self.que_remoto(), (puerta.LOCAL, "copia", REPO))

    def test_con_varios_repos_de_github_y_ninguno_elegido_no_se_adivina(self):
        self.assertEqual(self.remotos(uno="https://github.com/yo/demo.git", dos="https://github.com/otra/demo.git")[0], puerta.NO_SE_SABE)
        motivo = self.controles.situacion().motivo
        self.assertTrue("dos, uno" in motivo and "gh repo set-default" in motivo, motivo)
        self.git("config", "remote.uno.gh-resolved", "base")
        self.assertEqual(self.que_remoto(), (puerta.LOCAL, "uno", REPO))
        self.git("config", "remote.dos.gh-resolved", "base")
        self.assertEqual(self.que_remoto()[0], puerta.NO_SE_SABE, "`gh` deja elegidos los dos")

    def test_si_de_uno_no_se_sabe_vale_el_que_si_y_si_no_hay_no_se_sabe(self):
        self.alias("exit 255")
        self.assertEqual(self.remotos(raro="git@trabajo:yo/x.git", suyo="https://github.com/yo/demo.git"), (puerta.LOCAL, "suyo", REPO))
        self.assertEqual(self.remotos(casa="https://gitlab.com/yo/demo.git", raro="git@trabajo:yo/x.git")[0], puerta.NO_SE_SABE)

    def test_si_git_no_dice_su_configuracion_no_se_sabe(self):
        self.alias()
        for url, clave in (("https://gitlab.com/yo/demo.git", "gh-resolved"), ("git@casa:yo/demo.git", "sshCommand")):
            with self.subTest(clave):
                self.controles.ejecutar = self.ejecutar
                self.assertEqual(self.remotos(origin=url)[0], puerta.SIN_GITHUB)
                self.controles.ejecutar = lambda orden, clave=clave, **mas: (
                    servicios.Resultado(None, "", "") if clave in orden[-1] else self.ejecutar(orden, **mas))
                self.assertEqual(self.que_remoto()[0], puerta.NO_SE_SABE)

    def test_un_remoto_que_git_tomaria_por_una_opcion_no_vale(self):
        self.remotos()
        for nombre in ("--upload-pack=x", "--push", "-q"):
            with self.subTest(nombre):
                self.git("config", f"remote.{nombre}.url", "https://github.com/yo/demo.git")
                self.assertEqual(self.que_remoto()[0], puerta.NO_SE_SABE)
                self.git("config", "--remove-section", f"remote.{nombre}")

    def test_sin_ssh_instalado_tampoco_se_sabe(self):
        self.git("remote", "set-url", "origin", "git@trabajo:yo/demo.git")

        def ejecutar(orden, **mas):
            if orden[0] == "ssh":
                raise FileNotFoundError(2, "No such file or directory", "ssh")
            return self.ejecutar(orden, **mas)

        self.controles.ejecutar = ejecutar
        self.assertEqual(self.caso(), puerta.NO_SE_SABE)

    def test_con_otra_orden_de_ssh_el_alias_sin_resolver_no_se_sabe_y_no_se_ejecuta(self):
        self.alias()
        self.git("config", "core.sshCommand", f"touch '{self.raiz}/ejecutado'; ssh -F otra")
        self.assertEqual(self.en("git@casa:yo/demo.git")[0], puerta.NO_SE_SABE)
        self.assertEqual(self.en("git@gitlab.com:yo/demo.git")[0], puerta.SIN_GITHUB)
        self.git("config", "--unset", "core.sshCommand")
        self.assertEqual(self.en("git@casa:yo/demo.git")[0], puerta.SIN_GITHUB)
        for variable in ("GIT_SSH_COMMAND", "GIT_SSH"):
            with self.subTest(variable), mock.patch.dict(os.environ, {variable: "ssh -F otra"}):
                self.assertEqual(self.caso(), puerta.NO_SE_SABE)
        self.assertFalse((self.raiz / "ejecutado").exists())

    def test_con_un_alias_activar_no_quita_la_puerta(self):
        self.alias()
        self.activar()
        self.git("remote", "set-url", "origin", "git@trabajo:yo/demo.git")
        self.activar()
        self.assertTrue(self.controles.con_puerta(REPO))
        self.alias("exit 255")
        self.activar()
        self.assertTrue(self.controles.con_puerta(REPO), "si no se sabe adónde va, se queda como estaba")

    def test_solo_se_pone_donde_github_no_puede(self):
        self.activar()
        self.assertTrue(self.controles.con_puerta(REPO))
        self.rama = (1, "", "HTTP 401")
        self.activar()
        self.assertTrue(self.controles.con_puerta(REPO), "si no contesta, se queda como estaba")
        self.rama = PROTEGIDA
        self.activar()
        self.assertFalse(self.controles.con_puerta(REPO))
        self.assertTrue(self.controles.en_git())

    def test_al_quitarla_no_queda_nada_en_git_y_recuerda_las_pruebas(self):
        antes = (self.repo / ".git" / "config").read_text()
        self.activar().guardar(ordenes=["true"])
        self.controles.desactivar()
        self.assertEqual((self.repo / ".git" / "config").read_text(), antes)
        self.assertFalse(self.controles.puerta(REPO).activa)
        self.assertEqual(self.activar().ordenes, ["true"])


class LoApuntadoAlActivar(ConGitHub):
    """A qué repo va cada proyecto con las reglas puestas, para que nadie le cambie la protección desde otra carpeta."""

    def apuntado(self):
        return [(uno["repos"], uno["principal"]) for uno in guardian.Activados(reglas.carpeta(self.conf)).todos()]

    def como_antes(self):
        """Lo que dejaba una versión que no apuntaba nada."""
        self.activar()
        for fichero in (reglas.carpeta(self.conf) / "activados").glob("*.json"):
            fichero.unlink()
        self.pedido.clear()

    def test_se_apunta_tenga_puerta_o_no_y_desactivar_lo_quita(self):
        for self.rama, con_puerta in ((SIN_PROTEGER, True), (PROTEGIDA, False)):
            with self.subTest(con_puerta=con_puerta):
                self.activar()
                self.assertEqual(self.controles.con_puerta(REPO), con_puerta)
                self.assertEqual(self.apuntado(), [([REPO], "main")])
                self.controles.desactivar()
                self.assertEqual(self.apuntado(), [])

    def test_no_es_una_puerta(self):
        self.rama = PROTEGIDA
        self.activar()
        propia = reglas.carpeta(self.conf)
        self.assertIsNone(guardian.puerta_de_repo(propia, REPO))
        self.assertIsNone(guardian.puerta_de_carpeta(propia, self.repo))
        self.assertFalse((propia / "puertas").exists())
        dicho = reglas.revisar(self.controles)
        self.assertEqual((dicho["falta"], dicho["controles"][-1]["detalle"]), (False, "GitHub exige las pruebas en «main»"))

    def test_si_git_falla_en_uno_se_apuntan_los_demas(self):
        self.como_antes()
        otro = self.raiz / "Projects" / "Averiado"
        otro.mkdir()
        de_verdad = guardian.activado

        def activado(guion, carpeta):
            if Path(carpeta) == otro:
                raise subprocess.TimeoutExpired("git", 15)
            return de_verdad(guion, carpeta)

        with mock.patch.object(guardian, "activado", activado):
            reglas.refrescar(self.conf)
        self.assertEqual(self.apuntado(), [([REPO], "")])
        with mock.patch.object(guardian, "activado", side_effect=FileNotFoundError(2, "No such file or directory", "git")):
            reglas.refrescar(self.conf)
        self.assertEqual(self.apuntado(), [([REPO], "")], "sin saberlo no se quita")

    def test_uno_que_no_esta_en_github_no_se_apunta(self):
        self.git("remote", "set-url", "origin", "https://gitlab.com/yo/demo.git")
        self.activar()
        self.assertEqual(self.apuntado(), [])

    def test_si_al_activar_github_no_contesta_se_apunta_sin_la_rama_y_no_se_olvida_la_sabida(self):
        self.rama = (1, "", "HTTP 401")
        self.activar()
        self.assertEqual(self.apuntado(), [([REPO], "")])
        self.rama = PROTEGIDA
        self.activar()
        self.rama = (1, "", "HTTP 401")
        self.activar()
        self.assertEqual(self.apuntado(), [([REPO], "main")])

    def test_los_activados_antes_se_apuntan_al_arrancar_sin_preguntar_a_github(self):
        self.rama = PROTEGIDA
        self.como_antes()
        (self.raiz / "Projects" / "SinReglas").mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.raiz / "Projects" / "SinReglas", check=True)
        reglas.refrescar(self.conf)
        self.assertEqual(self.apuntado(), [([REPO], "")])
        self.assertEqual((self.pedido, self.preguntados), ([], []))
        self.activar()
        self.assertEqual(self.apuntado(), [([REPO], "main")])
        reglas.refrescar(self.conf)
        self.assertEqual(self.apuntado(), [([REPO], "main")], "arrancar no olvida la rama")

    def test_tambien_al_activar_otro(self):
        self.como_antes()
        otro = self.raiz / "Projects" / "Otro"
        otro.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=otro, check=True)
        reglas.Controles(config.Proyecto("Otro", otro, self.raiz / "notas", {}, True), self.conf, claude=str(self.claude)).activar()
        self.assertEqual(self.apuntado(), [([REPO], "")])

    def test_si_no_se_sabe_cual_es_su_repo_valen_los_de_todos_sus_remotos(self):
        self.como_antes()
        self.git("remote", "remove", "origin")
        self.git("remote", "add", "uno", "https://github.com/yo/demo.git")
        self.git("remote", "add", "dos", "git@github.com:otra/demo.git")
        reglas.refrescar(self.conf)
        self.assertEqual(self.apuntado(), [(["otra/demo", REPO], "")])

    def test_al_arrancar_no_se_pregunta_a_un_servidor_desconocido(self):
        self.como_antes()
        self.git("remote", "set-url", "origin", "https://git.casa.test/yo/demo.git")
        reglas.refrescar(self.conf)
        self.assertEqual((self.preguntados, self.apuntado()), ([], [(["git.casa.test/yo/demo"], "")]))

    def test_cambiar_el_remoto_no_quita_el_que_habia(self):
        self.activar()
        self.git("remote", "set-url", "origin", "https://github.com/yo/nuevo.git")
        reglas.refrescar(self.conf)
        self.assertEqual(self.apuntado(), [([REPO, "yo/nuevo"], "")])

    def test_al_arrancar_se_quita_el_que_ya_no_tiene_reglas(self):
        self.activar()
        self.git("config", "--remove-section", "hook.managents")
        reglas.refrescar(self.conf)
        self.assertEqual(self.apuntado(), [])
        self.activar()
        self.repo.rename(self.raiz / "Projects" / "Mudado")
        reglas.refrescar(self.conf)
        self.assertEqual(self.apuntado(), [([REPO], "")], "queda el de la carpeta nueva")

    def test_un_apunte_roto_se_rehace_al_arrancar(self):
        self.activar()
        next((reglas.carpeta(self.conf) / "activados").glob("*.json")).write_text("{")
        reglas.refrescar(self.conf)
        self.assertEqual(self.apuntado(), [([REPO], "")])

    def test_el_gancho_instalado_lo_rechaza_desde_otra_carpeta(self):
        self.rama = PROTEGIDA
        self.como_antes()
        reglas.refrescar(self.conf)
        gancho = json.loads(self.local.read_text())["hooks"]["PreToolUse"][-1]["hooks"][0]["command"]
        for orden, decision in (("gh api -X DELETE repos/yo/demo/branches/main/protection", "deny"), ("gh api -X PUT repos/yo/demo/pulls/7/merge", None), ("gh api repos/yo/demo/branches/main/protection", None)):
            with self.subTest(orden):
                aviso = {"hook_event_name": "PreToolUse", "session_id": "s", "cwd": str(self.raiz), "tool_name": "Bash", "tool_input": {"command": orden}}
                hecho = subprocess.run(gancho, shell=True, cwd=self.raiz, input=json.dumps(aviso), capture_output=True, text=True)
                self.assertEqual(json.loads(hecho.stdout)["hookSpecificOutput"]["permissionDecision"] if hecho.stdout else None, decision, hecho.stdout)


class AlSubir(ConGitHub):
    """Con el guion instalado y git lanzándolo; sube a una copia local, nunca a GitHub."""

    def setUp(self):
        super().setUp()
        self.confirmar_algo("uno")
        self.git("push", "-q", "copia", "main")
        self.activar()
        self.confirmar_algo("dos")

    def subir(self, *orden, bien=False):
        hecho = subprocess.run(["git", "push", "-q", "copia", *orden], cwd=self.repo, capture_output=True, text=True)
        self.assertEqual(hecho.returncode == 0, bien, hecho.stderr)
        return hecho.stderr

    def test_a_la_principal_no_y_a_otra_rama_si(self):
        for orden in (["main"], ["HEAD:refs/heads/main"], ["+HEAD:main"], [":main"], ["--all"]):
            with self.subTest(orden):
                self.assertIn("«main» no se sube directamente", self.subir(*orden))
        self.subir("HEAD:rama", bien=True)
        self.confirmar_algo("tres")
        self.subir("HEAD:rama", bien=True)

    def test_desde_un_worktree_tampoco_y_convive_con_el_gancho_del_proyecto(self):
        propio = self.repo / ".githooks" / "pre-push"
        propio.parent.mkdir()
        propio.write_text(f"#!/bin/sh\ntouch '{self.raiz}/propio'\n")
        propio.chmod(0o755)
        self.git("config", "core.hooksPath", str(propio.parent))
        self.subir("HEAD:rama", bien=True)
        self.assertTrue((self.raiz / "propio").exists())
        self.git("worktree", "add", "-q", "../wt")
        hecho = subprocess.run(["git", "push", "copia", "HEAD:main"], cwd=self.repo.parent / "wt", capture_output=True, text=True)
        self.assertIn("no se sube directamente", hecho.stderr)

    def test_estrenar_la_principal_en_un_remoto_vacio_si(self):
        subprocess.run(["git", "init", "-q", "--bare", str(self.raiz / "vacio.git")], check=True)
        self.git("push", "-q", str(self.raiz / "vacio.git"), "main")

    def test_una_excepcion_vale_una_vez(self):
        guardian.Memoria(reglas.carpeta(self.conf)).permitir("puerta-subida")
        self.subir("main", bien=True)
        self.confirmar_algo("tres")
        self.subir("main")

    def test_si_falta_su_fichero_no_se_sube_nada(self):
        self.controles.puerta(REPO).fichero.unlink()
        self.assertIn("managents reglas activar", self.subir("HEAD:rama"))


class ElPaseLocal(ConGitHub):
    def setUp(self):
        super().setUp()
        self.puerta = self.activar()
        self.commit = self.confirmar_algo("uno")
        self.dicho = []

    def probar(self, *ordenes, **mas):
        if ordenes:
            self.puerta.guardar(ordenes=list(ordenes))
        return puerta.probar(self.puerta, self.repo, decir=self.dicho.append, **mas)

    def test_apunta_el_commit_cuando_todas_acaban_con_cero(self):
        self.assertTrue(self.probar("test -f a.txt", "true"))
        self.assertEqual(self.puerta.faltan(self.commit), [])
        otro = self.confirmar_algo("dos")
        self.assertEqual(len(self.puerta.faltan(otro)), 2)

    def test_se_para_en_la_que_falla_y_luego_sigue_por_ella(self):
        marca = self.raiz / "marca"
        cuenta = f"echo x >> '{self.raiz}/veces'"
        self.assertFalse(self.probar(cuenta, f"test -f '{marca}'", "true"))
        self.assertIn("código 1", self.dicho[-1])
        self.assertEqual(len(self.puerta.faltan(self.commit)), 2)
        marca.touch()
        self.assertTrue(self.probar())
        self.assertEqual((self.raiz / "veces").read_text(), "x\n", "la que ya pasó no se repite")

    def test_por_tandas_cuenta_la_suya_y_el_pase_sigue_incompleto(self):
        self.assertTrue(self.probar("true", ":", solo=2))
        self.assertEqual(self.puerta.faltan(self.commit), ["true"], "la puerta sigue pidiendo la otra")
        self.assertTrue(self.probar(solo=2), "la suya ya consta, aunque no se repita")
        self.assertTrue(self.probar(solo=1))
        self.assertEqual(self.puerta.faltan(self.commit), [])

    def test_por_tandas_si_la_suya_falla_no_vale_aunque_la_otra_pasara(self):
        self.assertTrue(self.probar("true", "false", solo=1))
        self.assertFalse(self.probar(solo=2))
        self.assertEqual(self.puerta.faltan(self.commit), ["false"])

    def test_con_cambios_sin_confirmar_ni_se_lanza(self):
        (self.repo / "nuevo.txt").touch()
        self.assertFalse(self.probar("true", lanzar=lambda *_: self.fail("se lanzó")))
        self.assertEqual(self.puerta.faltan(self.commit), ["true"])

    def test_si_la_prueba_cambia_los_ficheros_no_se_apunta(self):
        self.assertFalse(self.probar("echo x > a.txt"))
        self.assertIn("han cambiado", self.dicho[-1])
        self.assertEqual(len(self.puerta.faltan(self.commit)), 1)


class LaOrden(ConGitHub):
    def correr(self, *argumentos):
        with contextlib.redirect_stdout(io.StringIO()) as salida, contextlib.redirect_stderr(io.StringIO()) as error:
            with mock.patch.object(reglas.Controles.__init__, "__defaults__", (self.ejecutar, "claude")):
                codigo = reglas.main(list(argumentos), self.conf, claude=str(self.claude))
        return codigo, salida.getvalue() + error.getvalue()

    def desde(self, carpeta):
        antes = Path.cwd()
        self.addCleanup(os.chdir, antes)
        os.chdir(carpeta)

    def test_el_camino_entero(self):
        self.confirmar_algo("uno")
        self.assertIn("cerrada hasta que digas qué pruebas valen", self.correr("activar", "Demo")[1])
        self.assertEqual(self.correr("estado", "Demo")[0], 1)
        self.assertEqual(self.correr("pruebas", "Demo", "--ci", "CI", "--orden", "true", "--orden", ":")[0], 0)
        codigo, dicho = self.correr("estado", "Demo")
        self.assertEqual(codigo, 0, dicho)
        self.assertIn("Vale: el flujo «CI» de GitHub o 2 órdenes de prueba aquí", dicho)
        self.git("worktree", "add", "-q", "../wt")
        self.desde(self.repo.parent / "wt")
        self.assertEqual(self.correr("probar", "--solo", "3")[0], 1)
        self.assertEqual(self.correr("probar")[0], 0)
        self.correr("pruebas", "Demo", "--orden", "true")
        self.assertEqual(self.controles.puerta(REPO).ci, [])

    def test_por_tandas_sale_con_0_si_pasa_la_suya(self):
        self.confirmar_algo("uno")
        self.correr("activar", "Demo")
        self.correr("pruebas", "Demo", "--orden", "true", "--orden", "false")
        self.desde(self.repo)
        codigo, dicho = self.correr("probar", "--solo", "1")
        self.assertEqual(codigo, 0)
        self.assertIn("faltan 1 de 2", dicho, "el 0 no esconde que falta la otra")
        self.assertEqual(self.correr("probar", "--solo", "2")[0], 1)
        self.assertEqual(self.correr("probar")[0], 1, "sin --solo cuentan todas")

    def test_la_ayuda_de_probar_dice_con_que_codigo_sale(self):
        with contextlib.redirect_stdout(io.StringIO()) as salida, self.assertRaises(SystemExit):
            reglas.main(["probar", "--help"], self.conf)
        self.assertIn("Con --solo N, si esa ha pasado, aunque falten otras", " ".join(salida.getvalue().split()))

    def test_el_estado_ve_que_la_han_apagado(self):
        self.activar().guardar(ci=["CI"])
        self.git("config", f"{guardian.PUERTA}.enabled", "false")
        codigo, dicho = self.correr("estado", "Demo")
        self.assertEqual(codigo, 1)
        self.assertIn("falta la puerta local", dicho)

    def test_sin_puerta_no_hay_pruebas_que_decir(self):
        self.rama = PROTEGIDA
        self.activar()
        self.assertEqual(self.correr("pruebas", "Demo", "--ci", "CI")[0], 1)
        self.assertIn("GitHub exige las pruebas en «main»", self.correr("estado", "Demo")[1])
        self.desde(self.repo)
        self.assertEqual(self.correr("probar")[0], 1)


if __name__ == "__main__":
    unittest.main()
