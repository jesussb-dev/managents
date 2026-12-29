"""La puerta local de fusión: para los repos en los que GitHub no puede proteger la rama principal.

Con ella, `gh pr merge` solo pasa si las pruebas del commit exacto constan en verde, y a la rama principal no se
sube directamente. Lo decide `guardian.py`; aquí se mira en qué caso está el proyecto, se pone y se quita, y se
ejecutan las pruebas que valen como pase local.

Es local: no cubre un clic en la web ni lo que se haga desde otro equipo.
"""

import http.client
import json
import ssl
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

from managents import guardian, servicios
from managents.idioma import t

SIN_GITHUB, SERVIDOR, DISPONIBLE, LOCAL, NO_SE_SABE = "sin_github", "servidor", "disponible", "local", "no_se_sabe"
ESPERA = 20  # segundos para cada consulta a GitHub
DEL_SERVIDOR = 5  # segundos para que un servidor diga qué es


class NoContesta(Exception):
    pass


class Situacion:
    def __init__(self, caso, repo="", principal="", motivo="", remoto="origin"):
        self.caso, self.repo, self.principal, self.motivo, self.remoto = caso, repo, principal, motivo, remoto


def _consultar(ejecutar, ruta, *orden):
    """Lo que contesta `gh`, o None si dice que el plan no lo admite."""
    try:
        resultado = ejecutar(["gh", *orden], directorio=ruta, espera=ESPERA)
    except OSError as error:
        raise NoContesta(t("No se pudo ejecutar «{orden}»: {error}.", orden="gh", error=error.strerror or error)) from error
    if resultado.codigo != 0:
        if "Upgrade to GitHub" in resultado.error + resultado.salida:
            return None
        raise NoContesta(servicios.motivo(resultado))
    try:
        return json.loads(resultado.salida)
    except ValueError as error:
        raise NoContesta(str(error)) from error


class _SinSeguir(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_, **__):
        return None


def _abrir(url):
    """Las cabeceras de lo que conteste, sea lo que sea."""
    # Sin mirar el certificado, que en una empresa suele ser propio: no se le manda nada, solo se ve qué servidor es.
    contexto = ssl.create_default_context()
    contexto.check_hostname, contexto.verify_mode = False, ssl.CERT_NONE
    abridor = urllib.request.build_opener(_SinSeguir, urllib.request.HTTPSHandler(context=contexto))
    try:
        with abridor.open(urllib.request.Request(url, headers={"User-Agent": "managents"}), timeout=DEL_SERVIDOR) as respuesta:
            return respuesta.headers
    except urllib.error.HTTPError as error:
        with error:
            return error.headers


def que_no_sea_enterprise(servidor):
    """`RemotoDesconocido` si ese servidor, en el que `gh` no tiene cuenta, es un GitHub Enterprise o no se puede saber.
    Se lo pregunta a él: en su API, GitHub contesta con cabeceras `X-GitHub-…`, también cuando rechaza."""
    try:
        cabeceras = _abrir(f"https://{servidor}/api/v3/meta")
    except (OSError, ValueError, http.client.HTTPException) as error:
        motivo = getattr(error, "reason", None) or error
        if isinstance(motivo, ConnectionRefusedError):  # está y no tiene web: no es GitHub
            return
        raise guardian.RemotoDesconocido(t("{servidor} no contesta y podría ser un GitHub Enterprise ({motivo})", servidor=servidor, motivo=motivo)) from error
    if any(nombre.lower().startswith("x-github-") for nombre in cabeceras):
        raise guardian.RemotoDesconocido(t("{servidor} es un GitHub Enterprise y «gh» no tiene cuenta en él: gh auth login --hostname {servidor}", servidor=servidor))


def remoto_de_github(ruta, ejecutar=servicios.ejecutar, comprobar=que_no_sea_enterprise):
    """(nombre, repo) del remoto de GitHub del proyecto, o None si consta que no está allí. Si no se puede saber, `NoContesta`."""
    def pedir(orden):
        hecho = ejecutar(orden, directorio=ruta)
        return hecho.codigo, hecho.salida, hecho.error

    try:
        return guardian.remoto_de_github(pedir, comprobar)
    except guardian.VariosEnGitHub as error:
        raise NoContesta(t("hay varios remotos de GitHub ({cuales}) y no se sabe cuál es el del proyecto: llama «origin» al suyo o elígelo con «gh repo set-default»", cuales=error)) from error
    except guardian.RemotoDesconocido as error:
        raise NoContesta(t("no se sabe si el proyecto está en GitHub: {motivo}", motivo=error)) from error


def repos_sin_preguntar(ruta, ejecutar=servicios.ejecutar):
    """El repo de GitHub del proyecto, sin salir a la red; si no se sabe cuál es, los de todos sus remotos. Vacío si no está allí."""
    def no_se_pregunta(servidor):
        raise guardian.RemotoDesconocido(servidor)

    try:
        suyo = remoto_de_github(ruta, ejecutar, no_se_pregunta)
        return [suyo[1]] if suyo else []
    except NoContesta:
        nombres = ejecutar(["git", "remote"], directorio=ruta).salida.splitlines()
        direcciones = [ejecutar(["git", "remote", "get-url", nombre], directorio=ruta).salida.strip() for nombre in nombres]
        return [repo for repo in map(guardian.repo_de, direcciones) if repo]


def situacion(ruta, ejecutar=servicios.ejecutar):
    """Quién exige las pruebas al fusionar en este proyecto, preguntándoselo a GitHub."""
    repo = ""
    try:
        suyo = remoto_de_github(ruta, ejecutar)
        if suyo is None:
            return Situacion(SIN_GITHUB)
        remoto, repo = suyo
        servidor, en_el = guardian.servidor_y_repo(repo)
        datos = _consultar(ejecutar, ruta, "repo", "view", guardian.para_gh(repo), "--json", "defaultBranchRef") or {}
        principal = (datos.get("defaultBranchRef") or {}).get("name")
        if not principal:
            raise NoContesta(t("el repo aún no tiene rama principal"))
        rama = quote(principal, safe="")
        clasica = (_consultar(ejecutar, ruta, "api", f"repos/{en_el}/branches/{rama}", "--hostname", servidor) or {}).get("protection") or {}
        exigidas = clasica.get("required_status_checks") or {}
        if clasica.get("enabled") and exigidas.get("contexts") and exigidas.get("enforcement_level") == "everyone":
            return Situacion(SERVIDOR, repo, principal, remoto=remoto)
        normas = _consultar(ejecutar, ruta, "api", f"repos/{en_el}/rules/branches/{rama}", "--hostname", servidor)
    except NoContesta as error:
        return Situacion(NO_SE_SABE, repo, motivo=str(error))
    if normas is None:
        return Situacion(LOCAL, repo, principal, remoto=remoto)
    exige = any(norma.get("type") == "required_status_checks" for norma in normas)
    return Situacion(SERVIDOR if exige else DISPONIBLE, repo, principal, remoto=remoto)


def _limpio_en(ruta):
    """El commit puesto, o None si hay algo sin confirmar: entonces las pruebas no dirían nada de él."""
    cabeza = guardian._git(["rev-parse", "HEAD"], ruta).strip()
    return None if guardian._git(["status", "--porcelain"], ruta).strip() else cabeza


def _lanzar(orden, ruta):
    return subprocess.run(["bash", "-c", orden], cwd=ruta, stdin=subprocess.DEVNULL).returncode


def probar(puerta, ruta, solo=None, decir=print, lanzar=_lanzar):
    """Ejecuta, una detrás de otra, las órdenes que faltan sobre el commit puesto y apunta las que acaban con 0.

    Se para en la primera que falla. Devuelve si ha pasado lo pedido: todas o, con `solo`, esa."""
    ruta = Path(guardian._git(["rev-parse", "--show-toplevel"], ruta).strip())
    if not puerta.ordenes:
        decir(t("Este proyecto no tiene órdenes de prueba. Las dice la persona: managents reglas pruebas --help"))
        return False
    commit = _limpio_en(ruta)
    if commit is None:
        decir(t("Hay cambios sin confirmar: el pase es de un commit exacto. Confírmalos o apártalos y repite."))
        return False
    faltan = puerta.faltan(commit)
    for numero, orden in enumerate(puerta.ordenes, 1):
        if solo not in (None, numero) or orden not in faltan:
            continue
        decir(f"[{numero}/{len(puerta.ordenes)}] {orden}")
        codigo = lanzar(orden, ruta)
        if codigo != 0:
            decir(t("Acabó con el código {codigo}: no se apunta.", codigo=codigo))
            return False
        if _limpio_en(ruta) != commit:
            decir(t("El commit o los ficheros han cambiado durante la prueba: no se apunta."))
            return False
        puerta.apuntar(commit, orden)
    quedan = len(puerta.faltan(commit))
    if quedan:
        decir(t("{commit}: faltan {quedan} de {total} órdenes de prueba.", commit=commit[:8], quedan=quedan, total=len(puerta.ordenes)))
    else:
        decir(t("{commit}: todas las órdenes de prueba han acabado con código 0. Ya se puede fusionar.", commit=commit[:8]))
    return True  # lo que falla sale antes; con `solo` pueden faltar otras, y ya se ha dicho cuántas
