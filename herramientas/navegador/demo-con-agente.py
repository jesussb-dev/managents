#!/usr/bin/env python3
"""`managents --demo` con un agente autónomo simulado, para grabar las animaciones del README.

El modelo es de mentira; lo demás es de verdad, en la carpeta temporal de la demostración: el
worktree, los ficheros, las pruebas que pasa, el commit y las notas que deja. Así el registro y el
informe que se graban los escribe ManAgents con lo que encuentra. Sin argumentos, o con los que le pasa la
aplicación de escritorio, arranca el panel; con otros hace de `claude`.
"""

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
GITHUB = Path(os.environ["MANAGENTS_DEMO_GITHUB"]) if os.environ.get("MANAGENTS_DEMO_GITHUB") else None
PASO = Path(os.environ["MANAGENTS_DEMO_PASO"]) if os.environ.get("MANAGENTS_DEMO_PASO") else None
RAIZ = Path(os.environ.get("MANAGENTS_DEMO_RAIZ", "/no-existe"))
# Lo que dice y escribe el agente, en el idioma de las reglas que recibe.
TEXTOS = {
    "es": {
        "patrones": (r"escribe en `([^`]+)`", r"en\s+`([^`]+)`\s+cambia"),
        "nombre": "Hora de la última lectura",
        "miro": "Miro la página y escribo primero la prueba.",
        "falla": "Falla, como debe: la hora aún no está. La añado.",
        "lectura": "Última lectura",
        "commit": "Página: hora de la última lectura",
        "afirmaciones": ("La página enseña la hora de la última lectura", "El cambio y su prueba están en la rama", "La hora se lee bien en el móvil"),
        "pendiente": "Tomar la hora de la lectura real: ahora es fija",
        "entrada": "La página enseña la hora de la última lectura, con su prueba",
        "hecho": "Hecho: la prueba pasa y el cambio está en mi rama.",
    },
    "en": {
        "patrones": (r"achieved in `([^`]+)`", r"in\s+`([^`]+)`\s+change"),
        "nombre": "Latest reading time",
        "miro": "I look at the page and write the test first.",
        "falla": "It fails, as it should: the time is not there yet. I add it.",
        "lectura": "Latest reading",
        "commit": "Page: time of the latest reading",
        "afirmaciones": ("The page shows the time of the latest reading", "The change and its test are on the branch", "The time reads well on a phone"),
        "pendiente": "Take the time from the real reading: it is fixed for now",
        "entrada": "The page shows the time of the latest reading, with its test",
        "hecho": "Done: the test passes and the change is on my branch.",
    },
}
PRUEBA = '''import pathlib
import unittest


class Pagina(unittest.TestCase):
    def test_ensena_la_hora_de_la_ultima_lectura(self):
        pagina = pathlib.Path("index.html").read_text(encoding="utf-8")
        self.assertIn('<time datetime="08:40">08:40</time>', pagina)
'''


def arrancar(argumentos):
    from managents import agentes, demo, fusion, servicios, servidor

    preparar = demo.preparar

    def con_agente(raiz, ahora):
        configuracion, claude = preparar(raiz, ahora)
        repo = configuracion.proyectos / "Faro"
        (repo / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
        for orden in (["init", "-q", "-b", "main"], ["config", "user.name", "Demo"], ["config", "user.email", "demo@example.com"],
                      ["add", "."], ["commit", "-q", "-m", "Faro"]):
            subprocess.run(["git", "-C", str(repo), *orden], check=True)
        if GITHUB:
            con_github(repo)
        if PASO:
            PASO.write_text("lanzar", encoding="utf-8")
        ruta = Path(raiz) / "claude-con-agente"
        ruta.write_text(
            f"#!/bin/sh\nexport MANAGENTS_DEMO_RAIZ={shlex.quote(str(raiz))} MANAGENTS_DEMO_CLAUDE={shlex.quote(claude)}"
            f" MANAGENTS_DEMO_PID={os.getpid()}\n"
            f'exec {shlex.join([sys.executable, str(Path(__file__).resolve())])} "$@"\n', encoding="utf-8")
        ruta.chmod(0o755)
        return configuracion, str(ruta)

    demo.preparar = con_agente
    fusion.CADA = 1
    agentes.orden_de_tope = agentes.orden_de_tope_provisional = lambda *_: ["true"]  # el agente simulado acaba solo: sin temporizador de systemd
    # El diario de systemd guarda lo de las grabaciones anteriores con el mismo nombre de unidad: solo lo de esta.
    consultar, desde = servicios.Operador._consultar, f"--since=@{int(time.time())}"
    servicios.Operador._consultar = lambda self, orden, *mas: consultar(self, [*orden, desde] if orden[0] == "journalctl" else orden, *mas)
    servidor.main(argumentos)


def con_github(repo):
    """Un remoto en `MANAGENTS_DEMO_GITHUB` y un `gh` de mentira. Su CI está como diga el fichero `ci` de esa carpeta:
    `espera` (al empezar), `mal` o `bien`."""
    remoto = GITHUB / "github.com" / "yo" / "faro.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remoto)], check=True)
    # La dirección tiene que ser la de GitHub: una carpeta, aunque lo lleve en el nombre, no cuenta como tal. Quien hace de
    # `ssh` ejecuta aquí lo que git le pide al servidor, que es lo último que recibe.
    ssh = GITHUB / "bin" / "ssh"
    ssh.parent.mkdir()
    ssh.write_text(f'#!/bin/sh\ncd {shlex.quote(str(remoto.parent.parent))} || exit 1\nfor pedido; do :; done\nexec sh -c "$pedido"\n', encoding="utf-8")
    ssh.chmod(0o755)
    flujo = repo / ".github" / "workflows" / "ci.yml"
    flujo.parent.mkdir(parents=True)
    flujo.write_text("on: pull_request\n", encoding="utf-8")
    for orden in (["add", "."], ["commit", "-q", "-m", "CI"], ["config", "core.sshCommand", shlex.quote(str(ssh))],
                  ["remote", "add", "origin", "git@github.com:yo/faro.git"], ["push", "-q", "origin", "main"]):
        subprocess.run(["git", "-C", str(repo), *orden], check=True)
    (GITHUB / "ci").write_text("espera", encoding="utf-8")
    gh = GITHUB / "bin" / "gh"
    gh.write_text(f'#!/bin/sh\nexec {shlex.join([sys.executable, str(Path(__file__).resolve())])} gh "$@"\n', encoding="utf-8")
    gh.chmod(0o755)
    os.environ["PATH"] = f"{gh.parent}:{os.environ['PATH']}"


def hacer_de_gh(orden):
    """Lo que `managents/fusion.py` y `managents/puerta.py` le piden, con la forma en que contesta el de verdad."""
    remoto, ficha = GITHUB / "github.com" / "yo" / "faro.git", GITHUB / "pr.json"
    pr = json.loads(ficha.read_text(encoding="utf-8")) if ficha.exists() else None

    def git(*que):
        return subprocess.run(["git", "-C", str(remoto), *que], capture_output=True, text=True, check=True).stdout.strip()

    def valor(nombre):
        return orden[orden.index(nombre) + 1]

    que = " ".join(orden[:2])
    if pr:
        pr["headRefOid"] = git("rev-parse", pr["rama"])
    if que == "repo view":
        dicho = {"defaultBranchRef": {"name": "main"}, "mergeCommitAllowed": True}
    elif orden[0] == "api":
        dicho = [{"type": "required_status_checks"}] if "/rules/" in orden[1] else {}
    elif que == "run list":
        dicho = []
    elif que == "pr list":
        dicho = [pr] if pr else []
    elif que == "pr create":
        pr = {"number": 7, "state": "OPEN", "url": "https://github.com/yo/faro/pull/7", "rama": valor("--head")}
        ficha.write_text(json.dumps(pr), encoding="utf-8")
        print(pr["url"])
        return
    elif que == "pr view":
        ci = (GITHUB / "ci").read_text(encoding="utf-8").strip()
        fin = {"bien": "SUCCESS", "mal": "FAILURE"}.get(ci, "")
        dicho = {**pr, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN" if ci == "bien" else "BLOCKED", "statusCheckRollup": [
            {"name": "Pruebas", "workflowName": "CI", "status": "COMPLETED" if fin else "IN_PROGRESS", "conclusion": fin},
            {"name": "Lint", "workflowName": "CI", "status": "COMPLETED", "conclusion": "SUCCESS"}]}
    elif que == "pr merge" and valor("--match-head-commit") == pr["headRefOid"]:
        arbol = git("merge-tree", "--write-tree", "main", pr["rama"])
        git("update-ref", "refs/heads/main", git(
            "-c", "user.name=Demo", "-c", "user.email=demo@example.com", "commit-tree", arbol, "-p", "main", "-p", pr["rama"], "-m", "Merge"))
        ficha.write_text(json.dumps({**pr, "state": "MERGED"}), encoding="utf-8")
        return
    else:
        sys.exit(f"gh de mentira: no sé hacer {orden}")
    print(json.dumps(dicho))


def apuntar(agente):
    provisional = RAIZ / "agente.tmp"
    provisional.write_text(json.dumps([agente], ensure_ascii=False), encoding="utf-8")
    provisional.replace(RAIZ / "agente.json")


def esperar_paso(punto):
    """Con `MANAGENTS_DEMO_PASO`, se queda en `punto` mientras ese fichero lo diga: `lanzar` (al empezar: `claude --bg` no
    vuelve) o `trabajar` (lanzado, sin avanzar). Lo cambia el guion cuando ya ha mirado lo que quería; con un tiempo fijo,
    en un equipo lento el agente acababa antes. Vacío es que lo está escribiendo."""
    while PASO and PASO.read_text(encoding="utf-8") in (punto, ""):
        os.kill(int(os.environ["MANAGENTS_DEMO_PID"]), 0)  # si la demostración ya no está, falla y no se queda esperando
        time.sleep(0.05)


def lanzar(argumentos):
    def valor(nombre):
        return argumentos[argumentos.index(nombre) + 1]

    agente = {
        "id": uuid.uuid4().hex[:8], "kind": "background", "state": "working", "pid": 1, "startedAt": int(time.time() * 1000),
        "sessionId": str(uuid.uuid4()), "name": valor("-n"), "cwd": str(Path.cwd() / ".claude" / "worktrees" / valor("-w")),
    }
    esperar_paso("lanzar")
    apuntar(agente)
    trabaja = subprocess.Popen(
        [sys.executable, __file__, "trabajar", valor("--append-system-prompt-file"), valor("--settings"), argumentos[-1]],
        start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    (RAIZ / "agente.pid").write_text(str(trabaja.pid), encoding="utf-8")
    print(f"backgrounded · {agente['id']} · {agente['name']}")


def parar(borrar=False):
    """`claude stop` y `claude rm`: lo deja a medias donde esté y, con `borrar`, quita su worktree y su rama."""
    agente = json.loads((RAIZ / "agente.json").read_text(encoding="utf-8"))[0]
    if agente["state"] == "working":
        try:
            os.killpg(int((RAIZ / "agente.pid").read_text(encoding="utf-8")), signal.SIGKILL)
        except ProcessLookupError:
            pass  # acaba de terminar
        agente.pop("pid")
        apuntar({**agente, "state": "stopped"})
    if borrar:
        worktree, repo = Path(agente["cwd"]), Path(agente["cwd"]).parents[2]
        shutil.rmtree(worktree, ignore_errors=True)
        for orden in (["worktree", "prune"], ["branch", "-q", "-D", f"worktree-{worktree.name}"]):
            subprocess.run(["git", "-C", str(repo), *orden], check=False, stderr=subprocess.DEVNULL)
        (RAIZ / "agente.json").unlink()


def trabajar(instrucciones, ajustes, encargo):
    agente = json.loads((RAIZ / "agente.json").read_text(encoding="utf-8"))[0]
    worktree, repo = Path(agente["cwd"]), Path.cwd()
    reglas = Path(instrucciones).read_text(encoding="utf-8")
    textos = TEXTOS["en" if "## Autonomous agent" in reglas else "es"]
    afirmaciones, tareas = (Path(re.search(patron, reglas)[1]) for patron in textos["patrones"])
    base = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    rama = f"worktree-{worktree.name}"
    subprocess.run(["git", "worktree", "add", "-q", "-b", rama, str(worktree)], check=True)
    transcripcion = RAIZ / "claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(worktree)) / f"{agente['sessionId']}.jsonl"
    transcripcion.parent.mkdir(parents=True, exist_ok=True)
    inicio = time.time()

    def apunta(tipo, **mas):
        ahora = time.time()
        marca = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ahora)) + f".{int(ahora % 1 * 1000):03d}Z"
        with transcripcion.open("a", encoding="utf-8") as fichero:
            fichero.write(json.dumps({"type": tipo, "timestamp": marca, **mas}, ensure_ascii=False) + "\n")

    def dice(texto):
        apunta("assistant", message={"content": [{"type": "text", "text": texto}]})
        time.sleep(0.9)

    def usa(nombre, entrada, hacer=lambda: ""):
        clave = uuid.uuid4().hex
        apunta("assistant", message={"content": [{"type": "tool_use", "id": clave, "name": nombre, "input": entrada}]})
        time.sleep(0.9)
        salida = hacer()
        codigo, texto = salida if isinstance(salida, tuple) else (0, salida)
        apunta("user", toolUseResult={"stdout": texto}, message={"content": [{
            "type": "tool_result", "tool_use_id": clave, "is_error": codigo != 0, "content": f"Exit code {codigo}\n{texto}" if codigo else texto}]})

    def ejecuta(orden):
        def hacer():
            r = subprocess.run(orden, shell=True, cwd=worktree, capture_output=True, text=True, check=False)
            return r.returncode, r.stdout + r.stderr
        usa("Bash", {"command": orden}, hacer)

    def escribe(herramienta, relativa, texto):
        ruta = worktree / relativa
        ruta.parent.mkdir(exist_ok=True)
        usa(herramienta, {"file_path": str(ruta)}, lambda: ruta.write_text(texto, encoding="utf-8") and "")

    apunta("worktree-state", worktreeSession={"originalHeadCommit": base, "worktreeBranch": rama, "worktreePath": str(worktree), "originalBranch": "main"})
    apunta("user", message={"content": encargo})
    Path(json.loads(Path(ajustes).read_text(encoding="utf-8"))["env"]["MANAGENTS_NOMBRE"]).write_text(textos["nombre"], encoding="utf-8")
    dice(textos["miro"])
    esperar_paso("trabajar")
    usa("Read", {"file_path": str(worktree / "index.html")})
    escribe("Write", "tests/test_pagina.py", PRUEBA)
    probar = "python3 -m unittest tests/test_pagina.py"
    ejecuta(probar)
    dice(textos["falla"])
    pagina = (worktree / "index.html").read_text(encoding="utf-8")
    escribe("Edit", "index.html", pagina.replace("</p></html>", f'</p><p>{textos["lectura"]}: <time datetime="08:40">08:40</time></p></html>'))
    ejecuta(probar)
    ejecuta(f"git add index.html tests/test_pagina.py && git commit -q -m '{textos['commit']}'")
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=worktree, capture_output=True, text=True, check=True).stdout.strip()
    afirmaciones.write_text(json.dumps({"afirmaciones": [
        {"afirmacion": textos["afirmaciones"][0], "orden": probar},
        {"afirmacion": textos["afirmaciones"][1], "commit": commit},
        {"afirmacion": textos["afirmaciones"][2]},
    ], "pendiente": [textos["pendiente"]], "hecho": textos["entrada"]}, ensure_ascii=False), encoding="utf-8")
    titulo = agente["name"].split(" · ")[-1]
    tareas.write_text("".join(
        linea.replace("#auto", "#revisar") if titulo in linea else linea
        for linea in tareas.read_text(encoding="utf-8").splitlines(keepends=True)), encoding="utf-8")
    dice(textos["hecho"])
    apunta("cost-state", totalCostUSD=0.18, totalDuration=int((time.time() - inicio) * 1000))
    apunta("system", subtype="turn_duration")
    agente.pop("pid")
    apuntar({**agente, "state": "done"})


if len(sys.argv) == 1:
    arrancar(["--demo", "--no-abrir"])
elif sys.argv[1] == "--escritorio":  # la arranca la aplicación, con `MANAGENTS_ORDEN`
    arrancar(sys.argv[1:])
elif sys.argv[1] == "trabajar":
    trabajar(*sys.argv[2:])
elif sys.argv[1] == "gh":
    hacer_de_gh(sys.argv[2:])
elif sys.argv[1] == "agents":
    lista = RAIZ / "agente.json"
    print(lista.read_text(encoding="utf-8") if lista.exists() else "[]")
elif sys.argv[1] in ("stop", "rm"):
    parar(borrar=sys.argv[1] == "rm")
elif "--bg" in sys.argv:
    lanzar(sys.argv[1:])
else:
    os.execv(os.environ["MANAGENTS_DEMO_CLAUDE"], [os.environ["MANAGENTS_DEMO_CLAUDE"], *sys.argv[1:]])
