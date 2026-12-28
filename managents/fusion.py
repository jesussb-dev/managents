"""Fusionar la rama de un agente cuando la persona la aprueba: una sola aprobación, y nada entra hasta que pasa la CI.

Con GitHub: sube el commit aprobado, abre su PR, espera a que pasen todas sus comprobaciones y fusiona ese commit. Si la
rama principal avanza, pide a GitHub que la ponga al día y vuelve a esperar. Si algo no pasa, no fusiona: lo dice y para.
Sin GitHub: una mezcla en la carpeta del proyecto, que tiene que estar en su rama principal y limpia.

Cada fusión es un fichero (`<datos>/fusiones/<agente>.json`), así que al volver a abrir el panel sigue por donde iba.
`Fusiones.paso` hace lo que toque ahora y vuelve, sin esperar a nada; un hilo lo repite. Lo que no avanza no se repite sin
fin: a la hora se para, y la persona puede dejarla antes (`Fusiones.dejar`).
"""

import fcntl
import json
import os
import re
import threading
import time
import traceback
from contextlib import contextmanager
from pathlib import Path

from managents import boveda, guardian, puerta, servicios
from managents.idioma import t

SUBIENDO, PRUEBAS, FUSIONANDO, FUSIONADA, FALLIDA = "subiendo", "pruebas", "fusionando", "fusionada", "fallida"
EN_CURSO = (SUBIENDO, PRUEBAS, FUSIONANDO)
CADA = 15  # segundos entre dos consultas a GitHub
ESPERA = 60  # segundos para cada orden; subir una rama grande tarda
PLAZO = 60 * 60  # sin que la CI de un commit acabe, o sin poder avanzar
HUECO = 5 * 60  # lo más que cuenta entre dos intentos: con el equipo suspendido o ManAgents cerrado no se estaba intentando
HASTA_VER_ALGUNA = 180  # segundos para que aparezca la primera comprobación
BLOQUEADA = 300  # con la CI en verde y GitHub sin dejar fusionar
OTRA_PUESTA_AL_DIA = 120  # antes de volver a pedírsela a GitHub para el mismo commit
INTENTOS = 3  # de fusionar
PRINCIPALES = ("main", "master")  # sin GitHub no hay a quién preguntar cuál es

# Solo lo que se arregla solo. Que git diga «unable to access» no basta: también lo dice si falta permiso (403).
_DE_RED = re.compile(
    r"could not resolve (?:host|proxy)|error connecting|connection (?:refused|reset|timed out|closed by)|proxyconnect|i/o timeout|"
    r"TLS handshake|network is unreachable|no route to host|no such host|failed to connect to|operation timed out|"
    r"empty reply from server|recv failure|send failure|SSL_ERROR_SYSCALL|was not closed cleanly|"
    r"(?:HTTP|returned error:) (?:408|429|5\d\d)|unexpected EOF|context deadline exceeded", re.IGNORECASE)
_RECHAZADA = re.compile(r"non-fast-forward|fetch first|\[rejected\]")
_NUMERO = re.compile(r"/pull/(\d+)\s*$")
_ID = re.compile(r"[0-9A-Za-z_-]{1,64}")
_CAMPOS = "number,state,url,headRefOid,mergeable,mergeStateStatus,statusCheckRollup"


class NoSePuede(Exception):
    """La fusión se para aquí, con el motivo para la persona."""


class YaEnMarcha(Exception):
    pass


class NoEstaEnCurso(Exception):
    pass


class _MasTarde(Exception):
    """No ha contestado, o aún no toca: se repite en la vuelta siguiente. `detalle`, lo que dijo la orden."""

    def __init__(self, aviso="", detalle=""):
        super().__init__(aviso)
        self.detalle = detalle


class _Dejada(Exception):
    """La persona ya no quiere que siga."""


def veredicto(comprobaciones):
    """(«bien», «mal», «cancelada», «pendiente» o «nada», las que lo deciden). «nada»: ninguna ha llegado a correr.
    «cancelada»: es lo único malo, y nadie la ha repetido aún."""
    malas, canceladas, pendientes, bien = [], [], [], False
    for una in guardian.vigentes(comprobaciones):
        # Una `CheckRun` tiene estado y conclusión; un `StatusContext`, solo su estado.
        suelta = "context" in una
        nombre = str(una.get("context") if suelta else una.get("name"))
        dicho = str(una.get("state") if suelta else una.get("conclusion") or "").upper()
        if dicho in ("PENDING", "EXPECTED") or (not suelta and una.get("status") != "COMPLETED"):
            pendientes.append(nombre)
        elif dicho == "CANCELLED":
            canceladas.append(nombre)
        elif dicho not in guardian._BUENAS:
            malas.append(nombre)
        else:
            bien = bien or dicho == "SUCCESS"
    if malas:
        return "mal", malas + canceladas
    if canceladas:
        return "cancelada", canceladas
    if pendientes:
        return "pendiente", pendientes
    return ("bien" if bien else "nada"), []


def _remoto(estado):
    return estado.get("remoto") or "origin"  # las apuntadas por una versión anterior no lo dicen


class Fusiones:
    """`puerta_de(estado)` da la puerta local del proyecto (`guardian.Puerta`), si la tiene puesta. `al_acabar(estado)`
    recibe cada una que acaba, bien o mal, antes de que se vea acabada, y devuelve lo que haya quedado por hacer, si queda algo.
    Es una sola vez, salvo que el panel se cierre justo entonces: al volver a abrirlo se repite."""

    def __init__(self, datos, ejecutar=servicios.ejecutar, puerta_de=lambda estado: None, al_acabar=lambda estado: None, reloj=time.time):
        self._carpeta = Path(datos) / "fusiones"
        self._ejecutar = ejecutar
        self._puerta_de = puerta_de
        self._al_acabar = al_acabar
        self._reloj = reloj
        self._cerrojo = threading.Lock()
        self._novedad = threading.Event()
        self._hilo = None
        self._fin = False

    # ---------- Lo apuntado ----------

    def _fichero(self, agente):
        return self._carpeta / f"{agente}.json"

    def _marca(self, agente):
        """Está si la persona ha pedido dejarla. Aparte de lo apuntado, que lo reescribe quien la lleva."""
        return self._carpeta / f"{agente}.dejar"

    @contextmanager
    def _turno(self, agente):
        """Da si es de uno llevar esa fusión ahora: solo la lleva uno a la vez, también entre dos ManAgents."""
        abierto = os.open(self._carpeta / f"{agente}.turno", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            try:
                fcntl.flock(abierto, fcntl.LOCK_EX | fcntl.LOCK_NB)
                mio = True
            except BlockingIOError:
                mio = False
            except OSError:  # un disco sin turnos no impide fusionar
                mio = True
            yield mio
        finally:
            os.close(abierto)

    def leer(self, agente):
        try:
            return self._leido(agente)
        except OSError:
            return None

    def _leido(self, agente):
        """Como `leer`, pero si está y no se puede leer da `OSError`. Roto es como si no estuviera: nadie lo va a seguir."""
        if not (isinstance(agente, str) and _ID.fullmatch(agente)):
            return None
        try:
            estado = json.loads(self._fichero(agente).read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return None
        return estado if isinstance(estado, dict) and estado.get("paso") else None

    def _guardar(self, estado):
        self._carpeta.mkdir(parents=True, exist_ok=True)
        boveda._escribir(self._fichero(estado["agente"]), json.dumps(estado, ensure_ascii=False, indent=1))

    def para_la_pagina(self, agente):
        estado = self.leer(agente)
        if not estado:
            return None
        dejando = estado["paso"] in EN_CURSO and self._marca(agente).exists()
        dicho = {clave: estado.get(clave) for clave in ("paso", "commit", "pr", "motivo", "aviso", "esperando")}
        return dicho | {"dejando": dejando} | ({"aviso": t("Dejándolo: falta que acabe lo que estaba en marcha.")} if dejando else {})

    def en_curso(self, agente):
        return (self.leer(agente) or {}).get("paso") in EN_CURSO

    def olvidar(self, agente):
        if self.leer(agente):
            for suyo in (self._fichero(agente), self._marca(agente), self._carpeta / f"{agente}.turno"):
                suyo.unlink(missing_ok=True)

    def _apuntadas(self):
        return [ruta.stem for ruta in sorted(self._carpeta.glob("*.json"))] if self._carpeta.is_dir() else []

    def activas(self):
        return [agente for agente in self._apuntadas() if self.en_curso(agente)]

    def de_proyecto(self, nombre, ruta):
        """Las que están en curso en ese proyecto, también las que lleva otro ManAgents. Por su carpeta además de por su nombre,
        que ha podido cambiar. `OSError` si alguna no se puede leer: no se sabe de quién es."""
        estados = [self._leido(agente) for agente in self._apuntadas()]
        return [uno for uno in estados if uno and uno["paso"] in EN_CURSO and (uno.get("proyecto") == nombre or uno.get("ruta") == str(ruta))]

    # ---------- Empezar ----------

    def empezar(self, agente, proyecto, ruta, rama, base, commit, situacion):
        """Apunta la aprobación de ese commit. Repetida tras un fallo, sigue con la misma PR."""
        with self._cerrojo:
            antes = self.leer(agente) or {}
            if antes.get("paso") in (*EN_CURSO, FUSIONADA):
                raise YaEnMarcha()
            self._marca(agente).unlink(missing_ok=True)
            mismo = antes.get("commit") == commit
            self._guardar({
                "agente": agente, "proyecto": proyecto, "ruta": str(ruta), "rama": rama, "base": base, "commit": commit,
                # El que debe tener la PR: el aprobado o, si GitHub la puso al día, la mezcla con la principal.
                "punta": antes.get("punta", commit) if mismo else commit,
                "caso": situacion.caso, "repo": situacion.repo, "principal": situacion.principal, "remoto": situacion.remoto,
                "paso": SUBIENDO, "pr": antes.get("pr") if mismo else None, "motivo": None, "aviso": None,
                "esperando": [], "desde": self._reloj(),
            })
        self.arrancar()

    def dejar(self, agente):
        """La persona ya no quiere que siga. Si ahora mismo hay una orden suya en marcha, la deja quien la lleva en cuanto
        acabe, sin empezar nada más; hasta entonces sigue en curso."""
        if not self.en_curso(agente):
            raise NoEstaEnCurso()
        self._marca(agente).touch()
        with self._turno(agente) as mio:
            if mio:
                self._avanzar(agente)
        self._novedad.set()

    # ---------- Órdenes ----------

    def _orden(self, estado, *orden):
        """Lo que contesta. Si es la red, se repite más tarde; si no, falla con lo que diga la orden."""
        try:
            hecho = self._ejecutar(list(orden), directorio=estado["ruta"], espera=ESPERA)
        except OSError as error:
            raise NoSePuede(t("No se pudo ejecutar «{orden}»: {error}.", orden=orden[0], error=error.strerror or error)) from error
        dicho = f"{hecho.error or ''}\n{hecho.salida or ''}"
        if hecho.codigo is None or (hecho.codigo != 0 and _DE_RED.search(dicho)):
            cual = "git" if "git" in orden else orden[0]
            detalle = servicios.motivo(hecho) if hecho.codigo is not None else t("«{orden}» no ha acabado en {n} segundos", orden=cual, n=ESPERA)
            raise _MasTarde(t("GitHub no contesta: se vuelve a intentar."), detalle)
        return hecho

    def _git(self, estado, *orden):
        # Sin terminal donde preguntar una contraseña: si hace falta, que falle y se diga. A git se le dice con una variable y a
        # `ssh`, que pregunta por su cuenta en la terminal desde la que se abrió ManAgents, con otra: si no, se queda esperando.
        # Y en inglés, que git traduce lo que dice: en otro idioma no se reconocería un corte de red.
        return self._orden(estado, "env", "GIT_TERMINAL_PROMPT=0", "SSH_ASKPASS_REQUIRE=force", "LANGUAGE=", "LC_ALL=C.UTF-8", "git", *orden)

    def _gh(self, estado, *orden):
        return self._orden(estado, "gh", *orden, "-R", guardian.para_gh(estado["repo"]))

    def _json(self, estado, *orden):
        return self._entendido(self._gh(estado, *orden))

    @staticmethod
    def _entendido(hecho):
        if hecho.codigo != 0:
            raise NoSePuede(t("GitHub no lo admite: {motivo}", motivo=servicios.motivo(hecho)))
        try:
            return json.loads(hecho.salida)
        except ValueError:
            raise _MasTarde(t("GitHub no contesta: se vuelve a intentar."), t("ha contestado algo que no se entiende")) from None

    # ---------- Pasos ----------

    def paso(self, agente):
        """Avanza lo que se pueda sin esperar. Devuelve si sigue en curso."""
        if not self.en_curso(agente):
            return False
        with self._turno(agente) as mio:
            return self._avanzar(agente) if mio else True

    def _avanzar(self, agente):
        """Con el turno cogido."""
        if self._marca(agente).exists():
            return self._abandonar(agente, self.leer(agente))
        while True:
            estado = self.leer(agente)
            if not estado or estado["paso"] not in EN_CURSO:
                return False
            antes = estado["paso"]
            try:
                estado["aviso"] = None
                if estado["caso"] == puerta.SIN_GITHUB:
                    self._mezclar_aqui(estado)
                else:
                    {SUBIENDO: self._subir, PRUEBAS: self._esperar, FUSIONANDO: self._confirmar}[antes](estado)
                estado["parada"] = None
            except _Dejada:
                return self._abandonar(agente, estado)
            except _MasTarde as tarde:
                self._sin_avanzar(estado, str(tarde) or None, tarde.detalle or str(tarde))
            except NoSePuede as fallo:
                estado.update(paso=FALLIDA, motivo=str(fallo), esperando=[])
            except Exception as error:  # lo que no se esperaba también se dice, y también tiene tope
                traceback.print_exc()
                self._sin_avanzar(estado, t("Algo ha fallado: se vuelve a intentar."), str(error) or type(error).__name__)
            if estado["paso"] in EN_CURSO:
                if estado["paso"] == antes and self._marca(agente).exists():
                    return self._abandonar(agente, estado)
                self._guardar(estado)
                if estado["paso"] == antes:
                    return True
            else:
                self._acabar(estado)
                return False

    def _sin_avanzar(self, estado, aviso, detalle):
        """Se repite en la vuelta siguiente, salvo que lleve `PLAZO` intentándolo sin que nada salga."""
        ahora = self._reloj()
        antes = estado.get("parada") or {"van": 0, "vista": ahora}
        van = antes["van"] + min(max(ahora - antes["vista"], 0), HUECO)
        estado.update(aviso=aviso, parada={"van": van, "vista": ahora})
        if van > PLAZO:
            motivo = t("Lleva más de una hora sin poder seguir: {motivo}.", motivo=(detalle or "?").rstrip("."))
            estado.update(paso=FALLIDA, motivo=motivo + self._por_si_entra(estado), esperando=[])

    @staticmethod
    def _por_si_entra(estado):
        return " " + t("Ya se le había pedido a GitHub que fusionara la PR, y puede que entre igual: mírala.") if estado.get("pedida") else ""

    def _que_siga(self, estado):
        """Antes de cada cosa que no se deshace."""
        if self._marca(estado["agente"]).exists():
            raise _Dejada()

    def _abandonar(self, agente, estado):
        """Sin avisar: lo acaba de pedir la persona. Se guarda antes de quitar la marca, por si se cierra entre medias."""
        if estado and estado["paso"] in EN_CURSO:
            motivo = t("Lo has dejado: ManAgents ya no lo fusiona.") + self._por_si_entra(estado)
            estado.update(paso=FALLIDA, motivo=motivo, aviso=None, esperando=[])
            self._guardar(estado)
        self._marca(agente).unlink(missing_ok=True)
        return False

    def _acabar(self, estado):
        """Se guarda al final: la web y la aplicación releen las notas una vez, al verla acabada, y la tarea tiene que estar ya
        marcada."""
        estado["aviso"] = None
        if estado["paso"] == FUSIONADA and estado["caso"] != puerta.SIN_GITHUB:
            try:  # que git sepa que esos commits ya están en la principal; la carpeta de la persona no se toca
                self._git(estado, "fetch", "-q", _remoto(estado), estado["principal"])
            except (NoSePuede, _MasTarde):
                pass
        try:
            estado["aviso"] = self._al_acabar(estado) or None
        except Exception:  # fusionada está: que falle lo de después no lo cambia
            traceback.print_exc()
        self._guardar(estado)
        self._marca(estado["agente"]).unlink(missing_ok=True)

    def _exigir_la_aprobada(self, estado):
        cabeza = self._git(estado, "rev-parse", "--verify", "-q", f"refs/heads/{estado['rama']}").salida.strip()
        if cabeza != estado["commit"]:
            raise NoSePuede(t("Su rama ya no está en el commit que aprobaste. Mira sus cambios y vuelve a aprobarlos."))

    def _subir(self, estado):
        self._exigir_la_aprobada(estado)
        rama, commit = estado["rama"], estado["commit"]
        suyas = self._json(estado, "pr", "list", "--head", rama, "--state", "all", "--json", "number,state,headRefOid,url")
        hecha = next((una for una in suyas if una["state"] == "MERGED" and una["headRefOid"] in (commit, estado["punta"])), None)
        if hecha:
            estado.update(paso=FUSIONADA, pr={"numero": hecha["number"], "url": hecha["url"]})
            return
        alli = f"refs/remotes/{_remoto(estado)}/{estado['principal']}"
        leida = self._git(estado, "fetch", "-q", _remoto(estado), f"+refs/heads/{estado['principal']}:{alli}")
        if leida.codigo != 0:  # con lo que hubiera de antes, se culparía a otra cosa
            raise NoSePuede(t("No se pudo leer «{principal}» de GitHub: {motivo}", principal=estado["principal"], motivo=servicios.motivo(leida)))
        # Lo que la persona ha visto empieza en `base`: si eso no está en GitHub, la PR llevaría más de lo que aprobó.
        if self._git(estado, "merge-base", "--is-ancestor", estado["base"], alli).codigo != 0:
            raise NoSePuede(t("La rama sale de commits que aún no están en «{principal}» en GitHub: súbelos antes, o irían en la PR sin que los hayas visto aquí.", principal=estado["principal"]))
        abierta = next((una for una in suyas if una["state"] == "OPEN"), None)
        if not abierta or abierta["headRefOid"] not in (commit, estado["punta"]):
            self._que_siga(estado)
            subida = self._git(estado, "push", _remoto(estado), f"{commit}:refs/heads/{rama}")
            # Si la PR ya va por delante, lo que lleve de más se mira en `_esperar`.
            if subida.codigo != 0 and not (abierta and _RECHAZADA.search(subida.error)):
                raise NoSePuede(t("No se pudo subir la rama: {motivo}", motivo=servicios.motivo(subida)))
        if abierta:
            estado["pr"] = {"numero": abierta["number"], "url": abierta["url"]}
        else:
            estado["pr"] = self._abrir(estado)
        estado.update(paso=PRUEBAS, desde=self._reloj(), bien_desde=None, al_dia=None, atrasada=None, intentos=0)

    def _abrir(self, estado):
        # Solo lo que ya dicen los commits: la bóveda es privada y la PR puede ser pública.
        asuntos = self._git(estado, "log", "--reverse", "--format=%s", f"{estado['base']}..{estado['commit']}").salida.splitlines()
        titulo = asuntos[-1] if asuntos else estado["rama"]
        cuerpo = "\n".join(f"- {asunto}" for asunto in asuntos)
        self._que_siga(estado)
        hecha = self._gh(estado, "pr", "create", "--head", estado["rama"], "--base", estado["principal"], "--title", titulo, "--body", cuerpo)
        numero = _NUMERO.search(hecha.salida.strip())
        if hecha.codigo != 0 or not numero:
            if "already exists" in hecha.error:
                raise _MasTarde()
            raise NoSePuede(t("La rama está subida, pero no se pudo abrir su PR: {motivo}", motivo=servicios.motivo(hecha)))
        return {"numero": int(numero.group(1)), "url": hecha.salida.strip().splitlines()[-1]}

    def _mirar(self, estado):
        """La PR ahora, si sigue abierta y con lo aprobado. Si ya está fusionada, lo apunta y devuelve None."""
        pr = self._json(estado, "pr", "view", str(estado["pr"]["numero"]), "--json", _CAMPOS)
        if pr["headRefOid"] != estado["punta"]:
            self._aceptar(estado, pr["headRefOid"])
        if pr["state"] == "MERGED":
            estado.update(paso=FUSIONADA, esperando=[])
            return None
        if pr["state"] != "OPEN":
            raise NoSePuede(t("Alguien ha cerrado la PR sin fusionarla."))
        return pr

    def _aceptar(self, estado, cabeza):
        """Un commit que no se aprobó solo vale si lo hizo GitHub al poner la PR al día con la rama principal."""
        if self._git(estado, "merge-base", "--is-ancestor", cabeza, estado["punta"]).codigo == 0:
            if self._reloj() - estado["desde"] <= BLOQUEADA:
                raise _MasTarde()  # GitHub aún enseña el de antes de subir
            raise NoSePuede(t("La PR no tiene el commit que aprobaste, sino uno anterior ({commit}).", commit=cabeza[:8]))
        commit = self._api(estado, f"commits/{cabeza}")
        padres = [padre["sha"] for padre in commit.get("parents") or []]
        de_github = (commit.get("committer") or {}).get("login") == "web-flow" and (
            ((commit.get("commit") or {}).get("verification") or {}).get("verified") is True)
        if not (de_github and len(padres) == 2 and padres[0] == estado["punta"] and self._en_la_principal(estado, padres[1])):
            raise NoSePuede(t("La PR tiene commits que no aprobaste ({commit}): no se fusiona.", commit=cabeza[:8]))
        estado.update(punta=cabeza, desde=self._reloj(), bien_desde=None, al_dia=None, atrasada=None, intentos=0)

    def _en_la_principal(self, estado, commit):
        return self._api(estado, f"compare/{commit}...{estado['principal']}").get("status") in ("ahead", "identical")

    def _api(self, estado, que):
        servidor, repo = guardian.servidor_y_repo(estado["repo"])
        return self._entendido(self._orden(estado, "gh", "api", f"repos/{repo}/{que}", "--hostname", servidor))

    def _esperar(self, estado):
        pr = self._mirar(estado)
        if pr is None:
            return
        if pr["mergeable"] == "CONFLICTING" or pr["mergeStateStatus"] == "DIRTY":
            raise NoSePuede(t("Hay conflictos con «{principal}»: hay que resolverlos a mano en la PR.", principal=estado["principal"]))
        ahora = self._reloj()
        lleva = ahora - estado["desde"]
        que, cuales = self._pruebas(estado, pr["statusCheckRollup"] or [], lleva)
        if que == "mal":
            raise NoSePuede(t("La CI no ha pasado: {cuales}.", cuales=", ".join(cuales[:5])))
        estado["esperando"] = cuales
        if pr["mergeStateStatus"] == "BEHIND":  # con la rama atrasada lo que diga su CI ya no vale
            if estado.get("atrasada") and ahora - estado["atrasada"] > PLAZO:  # desde que se le pidió: si lo hace, el commit es otro
                raise NoSePuede(t("Hace más de una hora que se pidió poner la PR al día con «{principal}» y GitHub no la ha puesto.", principal=estado["principal"]))
            if not estado.get("al_dia") or ahora - estado["al_dia"] > OTRA_PUESTA_AL_DIA:
                self._que_siga(estado)
                hecha = self._gh(estado, "pr", "update-branch", str(estado["pr"]["numero"]))
                if hecha.codigo != 0:
                    raise NoSePuede(t("No se pudo poner la PR al día con «{principal}»: {motivo}", principal=estado["principal"], motivo=servicios.motivo(hecha)))
                estado.update(al_dia=ahora, atrasada=estado.get("atrasada") or ahora)
            return
        if que != "bien":
            if lleva > PLAZO:
                raise NoSePuede(t("La CI lleva más de una hora sin acabar: {cuales}.", cuales=", ".join(cuales[:5])))
            return
        if pr["mergeStateStatus"] in ("BLOCKED", "UNKNOWN"):  # recién acabada la CI, GitHub tarda en enterarse
            estado["bien_desde"] = estado.get("bien_desde") or ahora
            if ahora - estado["bien_desde"] > BLOQUEADA:
                raise NoSePuede(t("La CI ha pasado, pero GitHub no deja fusionar la PR: puede que falte una revisión."))
            return
        estado["con_ci"] = bool(pr["statusCheckRollup"])
        self._fusionar(estado)

    def _pruebas(self, estado, comprobaciones, lleva):
        """`veredicto` de lo que cuenta en este proyecto: su puerta local, si la tiene; si no, todas las de la PR."""
        exigida = self._puerta_de(estado) if estado["caso"] == puerta.LOCAL else None
        if exigida:
            if not exigida.ci and not exigida.ordenes:
                raise NoSePuede(t("Falta decir qué pruebas valen para fusionar: managents reglas pruebas --help"))
            faltan = exigida.faltan(estado["punta"])
            if exigida.ordenes and not faltan:  # han pasado aquí, con `managents reglas probar`
                return "bien", []
            if not exigida.ci:
                raise NoSePuede(t("Faltan {n} órdenes de prueba de {commit}: con ese commit puesto, managents reglas probar", n=len(faltan), commit=estado["punta"][:8]))
            suyas = [veredicto([una for una in comprobaciones if una.get("workflowName") == flujo]) for flujo in exigida.ci]
        else:
            suyas = [veredicto(comprobaciones)]
        for clase in ("mal", "cancelada", "pendiente", "nada"):
            if any(que == clase for que, _ in suyas):
                que, cuales = clase, [una for suya, las in suyas if suya == clase for una in las]
                break
        else:
            que, cuales = "bien", []
        if que in ("bien", "nada", "cancelada"):
            # Un trabajo que depende de otro no sale en la PR hasta que el otro acaba, y entre medias todo parece en verde. Y
            # los de la ejecución que repite una cancelada tardan en salir.
            abiertas = [una["workflowName"] for una in self._json(
                estado, "run", "list", "--commit", estado["punta"], "--limit", "50", "--json", "status,workflowName")
                if una["status"] != "completed" and (not exigida or una["workflowName"] in exigida.ci)]
            if abiertas:
                return "pendiente", abiertas
        if que == "cancelada":
            return "mal", cuales
        if que == "nada":
            if lleva <= HASTA_VER_ALGUNA:
                return "pendiente", []
            if exigida or self.hay_flujos(estado["ruta"], estado["commit"]):
                raise NoSePuede(t("Ninguna comprobación de la CI ha llegado a correr en esta PR."))
            return "bien", []
        return que, cuales

    def hay_flujos(self, ruta, commit):
        hecho = self._ejecutar(["git", "ls-tree", "--name-only", commit, ".github/workflows/"], directorio=str(ruta), espera=ESPERA)
        return hecho.codigo == 0 and any(linea.endswith((".yml", ".yaml")) for linea in hecho.salida.splitlines())

    def _fusionar(self, estado):
        formas = self._json_del_repo(estado)
        forma = next((opcion for clave, opcion in formas if clave), "--merge")
        self._que_siga(estado)
        estado["pedida"] = True  # se apunta antes: si no contesta, o se cierra ManAgents, no se sabe si le ha llegado
        self._guardar(estado)
        hecha = self._gh(estado, "pr", "merge", str(estado["pr"]["numero"]), forma, "--match-head-commit", estado["punta"])
        if hecha.codigo != 0:
            estado.update(pedida=False, intentos=estado.get("intentos", 0) + 1)
            if estado["intentos"] >= INTENTOS:
                raise NoSePuede(t("La CI ha pasado, pero GitHub no ha fusionado la PR: {motivo}", motivo=servicios.motivo(hecha)))
            raise _MasTarde()
        # Con una cola de fusión, `gh` acaba bien sin haberla fusionado aún: se confirma mirando la PR.
        estado.update(paso=FUSIONANDO, desde=self._reloj(), esperando=[])

    def _json_del_repo(self, estado):
        hecho = self._orden(estado, "gh", "repo", "view", guardian.para_gh(estado["repo"]), "--json", "mergeCommitAllowed,squashMergeAllowed,rebaseMergeAllowed")
        admite = json.loads(hecho.salida) if hecho.codigo == 0 else {}
        return [(admite.get("mergeCommitAllowed"), "--merge"), (admite.get("squashMergeAllowed"), "--squash"), (admite.get("rebaseMergeAllowed"), "--rebase")]

    def _confirmar(self, estado):
        if self._mirar(estado) is not None and self._reloj() - estado["desde"] > PLAZO:
            raise NoSePuede(t("GitHub aceptó fusionar la PR hace más de una hora, pero sigue abierta."))

    def _mezclar_aqui(self, estado):
        self._exigir_la_aprobada(estado)
        rama = self._git(estado, "symbolic-ref", "--short", "-q", "HEAD").salida.strip()
        if self._git(estado, "merge-base", "--is-ancestor", estado["commit"], "HEAD").codigo == 0 and rama in PRINCIPALES:
            estado["paso"] = FUSIONADA
            return
        if rama not in PRINCIPALES:
            raise NoSePuede(t("La carpeta del proyecto está en la rama «{rama}»: ponla en la principal y vuelve a intentarlo.", rama=rama or "?"))
        if self._git(estado, "status", "--porcelain", "--untracked-files=no").salida.strip():
            raise NoSePuede(t("La carpeta del proyecto tiene cambios sin commit: guárdalos o descártalos y vuelve a intentarlo."))
        self._que_siga(estado)
        try:
            hecha = self._git(estado, "merge", "--no-ff", "-m", f"Merge branch '{estado['rama']}'", estado["commit"])
            motivo = servicios.motivo(hecha) if hecha.codigo != 0 else None
        except _MasTarde as tarde:  # se cortó por tardar (un gancho, una firma que pide contraseña): a medias no se deja
            motivo = tarde.detalle
        if motivo:
            self._git(estado, "merge", "--abort")
            if self._git(estado, "status", "--porcelain", "--untracked-files=no").salida.strip():
                raise NoSePuede(t("No se pudo mezclar y la carpeta del proyecto ha quedado a medias: mírala antes de seguir. {motivo}", motivo=motivo))
            raise NoSePuede(t("No se pudo mezclar y la carpeta se ha dejado como estaba: {motivo}", motivo=motivo))
        estado["paso"] = FUSIONADA

    # ---------- El hilo ----------

    def arrancar(self):
        """Sigue con las que haya a medias. Se puede llamar las veces que haga falta."""
        with self._cerrojo:
            if self._fin or not self.activas():
                return
            self._novedad.set()
            if self._hilo is None:
                self._hilo = threading.Thread(target=self._vigilar, name="fusiones", daemon=True)
                self._hilo.start()

    def _vigilar(self):
        while not self._fin:
            self._novedad.clear()
            siguen = False
            for agente in self.activas():
                try:
                    siguen = self.paso(agente) or siguen
                except Exception:  # que una falle no deja sin seguir a las demás
                    traceback.print_exc()
                    siguen = True
            self._novedad.wait(CADA if siguen else None)

    def parar(self):
        self._fin = True
        self._novedad.set()
