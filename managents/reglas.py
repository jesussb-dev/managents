"""Pone y quita, proyecto a proyecto, los controles que hacen cumplir las reglas de las skills.

Lo que decide es `guardian.py`. Aquí se copia a los datos de ManAgents, a una ruta que no cambia al
actualizar, y se engancha en dos sitios del proyecto: sus ajustes locales de Claude Code y la
configuración local de su git. Ninguno de los dos se sube al repo.

`managents reglas activar|desactivar|estado [proyecto]`, `managents reglas apagar|encender <regla> [proyecto]`,
`managents reglas permitir <regla>` y, donde GitHub no puede proteger la rama principal, `managents reglas pruebas` y
`managents reglas probar` (ver `puerta.py`).
"""

import argparse
import contextlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from managents import boveda, config, guardian, idioma, puerta, servicios
from managents.idioma import marca, t

GUION = Path(guardian.__file__)
VERSION_MINIMA = (2, 1, 295)  # de Claude Code: la primera con `onFailure`
ESPERA_DE_GANCHO = 60  # segundos; al pasarse, la acción se rechaza
_AJUSTES = guardian.AJUSTES_LOCALES
_APUNTE = "# ManAgents: los controles de las reglas son de este equipo"


class NoSePuede(Exception):
    pass


def carpeta(configuracion):
    return Path(configuracion.datos) / "reglas"


def skills(configuracion):
    return Path(configuracion.boveda) / "Agente" / "Skills"


def _python():
    """Un Python que siga ahí tras actualizar ManAgents: el del entorno de pipx puede desaparecer."""
    del_sistema = Path("/usr/bin/python3")
    return str(del_sistema if del_sistema.exists() else Path(sys.executable).resolve())


def _orden(configuracion, *modo):
    return shlex.join([_python(), "-I", "-S", str(carpeta(configuracion) / "guardian.py"), *modo])


def instalar(configuracion):
    """Copia el guardián y le dice dónde están las skills. Se repite sin daño."""
    donde = carpeta(configuracion)
    donde.mkdir(parents=True, exist_ok=True)
    datos = {"skills": str(skills(configuracion)), "idioma": idioma.actual(), "ganchos": ganchos(configuracion)}
    boveda._escribir(donde / "ajustes.json", json.dumps(datos, ensure_ascii=False))
    boveda._escribir(donde / "guardian.py", GUION.read_text(encoding="utf-8"))
    _poner_al_dia_los_activados(configuracion)


def _poner_al_dia_los_activados(configuracion):
    """Apunta los proyectos que ya tenían las reglas, también los de una versión que no apuntaba nada, y quita los que ya no."""
    activados = guardian.Activados(carpeta(configuracion))
    # Lo que falle en uno se queda en él: desde su propia carpeta, el guardián no necesita el apunte.
    fallos = contextlib.suppress(OSError, subprocess.SubprocessError)
    with fallos:
        activados.limpiar()
    for proyecto in config.descubrir(configuracion):
        with fallos:
            if proyecto.existe and guardian.activado(_guion(configuracion), proyecto.ruta):
                activados.anadir(proyecto.ruta, puerta.repos_sin_preguntar(proyecto.ruta))


def refrescar(configuracion):
    """Al arrancar ManAgents: si hay algún proyecto con reglas, que usen el guardián de esta versión."""
    if (carpeta(configuracion) / "guardian.py").exists():
        instalar(configuracion)


def ganchos(configuracion, modo="claude"):
    """La parte `hooks` de unos ajustes de Claude Code."""
    orden = {"type": "command", "command": _orden(configuracion, modo), "timeout": ESPERA_DE_GANCHO}
    return {
        # Sin `matcher`: también las herramientas que lleguen mañana, si traen una orden o un fichero.
        "PreToolUse": [{"hooks": [{**orden, "onFailure": "block"}]}],
        "PostToolUse": [{"matcher": "Skill|Read", "hooks": [orden]}],
        "UserPromptExpansion": [{"hooks": [orden]}],
        "SessionStart": [{"hooks": [orden]}],
        # Claude Code relee sus ajustes a media sesión: sin esto, quitarlos del disco bastaría para que dejara de llamarnos.
        "ConfigChange": [{"matcher": "user_settings|project_settings|local_settings", "hooks": [{**orden, "onFailure": "block"}]}],
    }


def _guion(configuracion):
    return carpeta(configuracion) / "guardian.py"


def _leer_ajustes(ruta):
    try:
        ajustes = json.loads(ruta.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError as error:
        raise NoSePuede(t("{ruta} no es JSON válido: {error}", ruta=ruta, error=error)) from error
    if not isinstance(ajustes, dict) or not isinstance(ajustes.get("hooks") or {}, dict):
        raise NoSePuede(t("{ruta} debe contener un objeto JSON", ruta=ruta))
    return ajustes


def _leer_exclude(ruta):
    """No es una nota: lleva nombres de ficheros, que en Linux son bytes. Los que no son UTF-8 se guardan como estaban."""
    try:
        return ruta.read_text(encoding="utf-8", errors="surrogateescape")
    except FileNotFoundError:
        return ""


def _cambiar_exclude(ruta, texto):
    boveda._escribir(ruta, texto, errores="surrogateescape")


class Controles:
    def __init__(self, proyecto, configuracion, ejecutar=servicios.ejecutar, claude="claude"):
        self.ruta, self.configuracion = Path(proyecto.ruta), configuracion
        self.nombre = proyecto.nombre
        self.ejecutar, self.claude = ejecutar, claude
        self.ajustes = self.ruta / _AJUSTES

    def _correr(self, *orden, bien=(0,)):
        try:
            resultado = self.ejecutar(list(orden), directorio=self.ruta)
        except OSError as error:
            raise NoSePuede(t("No se pudo ejecutar «{orden}»: {error}.", orden=orden[0], error=error.strerror or error)) from error
        if resultado.codigo not in bien:
            raise NoSePuede(servicios.motivo(resultado))
        return resultado

    def _git(self, *orden, **mas):
        return self._correr("git", *orden, **mas)

    def _exigir_version(self):
        dicho = self._correr(self.claude, "--version").salida
        hallada = re.match(r"(\d+)\.(\d+)\.(\d+)", dicho.strip())
        if not hallada or tuple(map(int, hallada.groups())) < VERSION_MINIMA:
            raise NoSePuede(
                t(
                    "Hace falta Claude Code {version} o posterior: en los anteriores, si un control falla la acción pasa.",
                    version=".".join(map(str, VERSION_MINIMA)))
            )

    # -------------------------------------------------- estado

    def en_claude(self):
        """Si sus ajustes llevan nuestros ganchos tal como se pondrían ahora y nada los apaga."""
        return guardian.lleva_los_nuestros(_leer_ajustes(self.ajustes), ganchos(self.configuracion))

    def en_git(self):
        """Lo dice git, no lo que se escribió: así cuenta también si se ha apagado o si ese git no los admite."""
        lista = self.ejecutar(["git", "hook", "list", "reference-transaction"], directorio=self.ruta)
        orden = self.ejecutar(["git", "config", "--get", "hook.managents.command"], directorio=self.ruta)
        # Uno apagado sale en la lista como «disabled	managents»: tiene que ser la línea entera.
        return "managents" in lista.salida.splitlines() and orden.salida.strip() == _orden(self.configuracion, "git")

    def estado(self):
        donde = carpeta(self.configuracion)
        guion = donde / "guardian.py"
        entero = guion.exists() and guion.read_bytes() == GUION.read_bytes() and (donde / "ajustes.json").exists()
        return {"guardian": entero, "claude": self.en_claude(), "git": self.en_git()}

    # -------------------------------------------------- las reglas, una a una

    def reglas(self):
        """(todas, ids de las apagadas aquí)."""
        todas = guardian.cargar(skills(self.configuracion))
        return todas, guardian.Apagadas(carpeta(self.configuracion), self.ruta).leer() & set(todas.ids())

    def poner_regla(self, regla, puesta):
        """Enciende o apaga una en este proyecto, estén o no puestos los controles."""
        todas = guardian.cargar(skills(self.configuracion))
        if regla not in todas.ids():
            raise NoSePuede(_no_hay(regla, todas.ids()))
        suyas = guardian.Apagadas(carpeta(self.configuracion), self.ruta)
        if suyas.fichero is None:
            raise NoSePuede(t("Este proyecto no es un repo de git."))
        refrescar(self.configuracion)  # un guardián de una versión anterior no sabría que hay reglas apagadas
        suyas.poner(regla, puesta, todas.ids())

    # -------------------------------------------------- la puerta local de fusión

    def situacion(self):
        return puerta.situacion(self.ruta, self.ejecutar)

    def puerta(self, repo):
        return guardian.Puerta(carpeta(self.configuracion), repo)

    def con_puerta(self, repo):
        """Si está puesta de verdad: git la lanza al subir y su fichero dice qué exige."""
        lista = self.ejecutar(["git", "hook", "list", "pre-push"], directorio=self.ruta)
        orden = self.ejecutar(["git", "config", "--get", f"{guardian.PUERTA}.command"], directorio=self.ruta)
        return (
            guardian.PUERTA.removeprefix("hook.") in lista.salida.splitlines()
            and orden.salida.strip() == _orden(self.configuracion, "subida", repo) and self.puerta(repo).activa
        )

    def ajustar_puerta(self):
        """La pone donde GitHub no puede proteger la rama y la quita donde sí. Si GitHub no contesta, la deja como estaba."""
        ahora = self.situacion()
        if ahora.caso == puerta.LOCAL:
            self.puerta(ahora.repo).guardar(activa=True, principal=ahora.principal)
            self._git("config", "--local", "--replace-all", f"{guardian.PUERTA}.command", _orden(self.configuracion, "subida", ahora.repo))
            self._git("config", "--local", "--replace-all", f"{guardian.PUERTA}.event", "pre-push")
        elif ahora.caso != puerta.NO_SE_SABE:
            self._quitar_puerta()
        self._apuntar_activado(ahora)
        return ahora

    def _apuntar_activado(self, ahora):
        """Con puerta o sin ella: la protección que tenga en GitHub no la cambia el agente."""
        activados = guardian.Activados(carpeta(self.configuracion))
        if ahora.caso == puerta.SIN_GITHUB:
            activados.quitar(self.ruta)
        elif ahora.caso == puerta.NO_SE_SABE:
            activados.anadir(self.ruta, puerta.repos_sin_preguntar(self.ruta, self.ejecutar))
        else:
            activados.apuntar(self.ruta, [ahora.repo], ahora.principal)

    def _quitar_puerta(self):
        puesta = self._git("config", "--local", "--get", f"{guardian.PUERTA}.command", bien=(0, 1)).salida.split()
        if puesta:
            # Se guarda qué pruebas valían, por si se vuelve a activar.
            suya = self.puerta(puesta[-1])
            if suya.datos:
                suya.guardar(activa=False)
            self._git("config", "--local", "--remove-section", guardian.PUERTA)

    # -------------------------------------------------- activar y desactivar

    def activar(self):
        try:
            guardian.cargar(skills(self.configuracion))
        except guardian.ReglaRota as error:
            raise NoSePuede(t("Hay una regla mal escrita y no se activa nada. {error}", error=error)) from error
        self._git("rev-parse", "--git-dir")
        self._exigir_version()
        if self._git("ls-files", "--", _AJUSTES).salida.strip():
            raise NoSePuede(t("{ruta} está en el repo y los controles son solo de este equipo.", ruta=_AJUSTES))
        ajustes = _leer_ajustes(self.ajustes)
        if ajustes.get("disableAllHooks"):
            raise NoSePuede(t("{ruta} apaga todos los ganchos («disableAllHooks»). Quítalo antes.", ruta=self.ajustes))
        instalar(self.configuracion)
        try:
            self._enganchar_claude(ajustes)
            self._git("config", "--local", "--replace-all", "hook.managents.command", _orden(self.configuracion, "git"))
            self._git("config", "--local", "--replace-all", "hook.managents.event", "reference-transaction")
            if not self.en_git():
                raise NoSePuede(t("Este git no admite ganchos en su configuración: hace falta uno más nuevo."))
            self.ajustar_puerta()
        except BaseException:
            self.desactivar()
            raise

    def _enganchar_claude(self, ajustes):
        juntos = guardian.con_los_nuestros(ajustes, ganchos(self.configuracion), _guion(self.configuracion))
        self.ajustes.parent.mkdir(exist_ok=True)
        boveda._escribir(self.ajustes, json.dumps(juntos, ensure_ascii=False, indent=2) + "\n")
        if self._git("check-ignore", "-q", _AJUSTES, bien=(0, 1)).codigo == 1:
            exclude = self._exclude()
            exclude.parent.mkdir(exist_ok=True)
            _cambiar_exclude(exclude, f"{_leer_exclude(exclude).rstrip()}\n{_APUNTE}\n/{_AJUSTES}\n".lstrip("\n"))

    def _exclude(self):
        return self.ruta / self._git("rev-parse", "--git-path", "info/exclude").salida.strip()

    def desactivar(self):
        ajustes = _leer_ajustes(self.ajustes)
        # Primero en git, que es donde el guardián mira si los quita la persona. 5 y 128: no estaba.
        self._git("config", "--local", "--remove-section", "hook.managents", bien=(0, 5, 128))
        limpios = guardian.sin_los_nuestros(ajustes, _guion(self.configuracion))
        if limpios:
            if limpios != ajustes:
                boveda._escribir(self.ajustes, json.dumps(limpios, ensure_ascii=False, indent=2) + "\n")
        else:
            self.ajustes.unlink(missing_ok=True)
        self._quitar_puerta()
        guardian.Activados(carpeta(self.configuracion)).quitar(self.ruta)
        exclude = self._exclude()
        texto = _leer_exclude(exclude)
        if _APUNTE in texto:
            _cambiar_exclude(exclude, texto.replace(f"{_APUNTE}\n/{_AJUSTES}\n", ""))


def ganchos_del_agente(proyecto, configuracion):
    """Los ganchos para el agente autónomo, o None si el proyecto no tiene las reglas activadas.

    Trabaja en un worktree, donde los ajustes locales del proyecto pueden no estar, y sin nadie delante."""
    ajustes, guion = _leer_ajustes(Path(proyecto.ruta) / _AJUSTES), _guion(configuracion)
    # Con uno de los dos basta: si alguien los quitó de los ajustes, siguen en git.
    if guardian.sin_los_nuestros(ajustes, guion) == ajustes and not guardian.activado(guion, proyecto.ruta):
        return None
    return ganchos(configuracion, "agente")


def reponer(proyecto, configuracion):
    """Antes de abrir una sesión: si el proyecto tiene los controles y en sus ajustes de Claude Code faltan, o son los de una
    versión anterior, se ponen. Lo que `activar` no toca (apagados a mano, o un JSON roto) se deja, y «Reglas…» lo enseña."""
    if not Path(proyecto.ruta).is_dir() or not guardian.activado(_guion(configuracion), proyecto.ruta):
        return
    controles = Controles(proyecto, configuracion)
    try:
        ajustes = _leer_ajustes(controles.ajustes)
    except NoSePuede:
        return
    if not ajustes.get("disableAllHooks") and not controles.en_claude():
        controles._enganchar_claude(ajustes)


# ---------------------------------------------------------------- la orden

def _proyecto(configuracion, nombre):
    proyectos = config.descubrir(configuracion)
    if nombre:
        hallado = next((p for p in proyectos if p.nombre == nombre), None)
    else:
        aqui = Path.cwd().resolve()
        hallado = next((p for p in proyectos if Path(p.ruta).resolve() in (aqui, *aqui.parents)), None)
    if hallado is not None and hallado.fallo:
        raise NoSePuede(hallado.fallo)
    if hallado is None or not hallado.existe:
        raise NoSePuede(t("No hay ningún proyecto «{nombre}».", nombre=nombre or os.getcwd()))
    return hallado


def main(argumentos, configuracion=None, claude=None):
    """`managents reglas …`. Devuelve el código de salida."""
    if configuracion is None:
        configuracion = config.cargar()
    analizador = argparse.ArgumentParser(prog="managents reglas", description=t("Los controles que hacen cumplir las reglas de las skills."))
    acciones = analizador.add_subparsers(dest="accion", required=True)
    for accion, ayuda in (
        ("activar", t("ponerlos en un proyecto")), ("desactivar", t("quitarlos")), ("estado", t("ver cuáles están puestos de verdad")),
    ):
        acciones.add_parser(accion, help=ayuda).add_argument("proyecto", nargs="?", help=t("por defecto, el de esta carpeta"))
    for accion, ayuda in (("apagar", t("dejar de aplicar una regla en un proyecto")), ("encender", t("volver a aplicarla"))):
        una = acciones.add_parser(accion, help=ayuda)
        una.add_argument("regla")
        una.add_argument("proyecto", nargs="?", help=t("por defecto, el de esta carpeta"))
    acciones.add_parser("permitir", help=t("dar una excepción a una regla, para una sola vez")).add_argument("regla")
    pruebas = acciones.add_parser("pruebas", help=t("decir qué pruebas valen para fusionar, donde GitHub no protege la rama"))
    pruebas.add_argument("proyecto", nargs="?", help=t("por defecto, el de esta carpeta"))
    pruebas.add_argument("--ci", action="append", metavar="FLUJO", help=t("un flujo de GitHub Actions, por su nombre; se puede repetir"))
    pruebas.add_argument("--orden", action="append", metavar="ORDEN", help=t("una orden que se ejecuta aquí; se puede repetir, y valen todas juntas"))
    probar = acciones.add_parser(
        "probar", help=t("ejecutar aquí las órdenes de prueba sobre el commit puesto"),
        epilog=t("Sale con 0 si ya no falta ninguna orden por pasar. Con --solo N, si esa ha pasado, aunque falten otras: para fusionar hacen falta todas."),
    )
    probar.add_argument("--solo", type=int, metavar="N", help=t("solo la orden número N"))
    opciones = analizador.parse_args(argumentos)
    try:
        if opciones.accion == "permitir":
            return _permitir(opciones.regla, configuracion)
        if opciones.accion == "probar":
            return _probar(opciones.solo, configuracion)
        proyecto = _proyecto(configuracion, opciones.proyecto)
        controles = Controles(proyecto, configuracion, claude=claude or shutil.which("claude") or "claude")
        if opciones.accion == "pruebas":
            return _pruebas(controles, opciones.ci, opciones.orden)
        if opciones.accion == "activar":
            controles.activar()
            print("\n".join(al_activar(controles)))
        elif opciones.accion in ("apagar", "encender"):
            controles.poner_regla(opciones.regla, opciones.accion == "encender")
            print(_cuantas(controles))
            return 0
        elif opciones.accion == "desactivar":
            controles.desactivar()
        puestos = _de_aqui(controles) if opciones.accion == "desactivar" else revisar(controles)["controles"]
    except (NoSePuede, guardian.ReglaRota) as error:
        print(f"managents: {error}", file=sys.stderr)
        return 1
    for control in puestos:
        detalle = f": {control['detalle']}" if control["detalle"] else ""
        print(f"  {_MARCAS[control['puesto']]} {control['nombre']}{detalle}")
    if opciones.accion == "estado":
        try:
            print(f"  {_cuantas(controles)}")
        except guardian.ReglaRota as error:
            print(f"managents: {error}", file=sys.stderr)
            return 1
    return 1 if opciones.accion == "estado" and any(control["puesto"] is False for control in puestos) else 0


_MARCAS = {True: "✓", False: "✗", None: "–"}  # None: no hay nada que exigir


def _cuantas(controles):
    todas, apagadas = controles.reglas()
    total = len(todas.ids())
    dicho = t("Reglas puestas en {proyecto}: {puestas} de {total}.", proyecto=controles.nombre, puestas=total - len(apagadas), total=total)
    return f"{dicho} {t('Apagadas: {cuales}', cuales=', '.join(sorted(apagadas)))}" if apagadas else dicho


def al_activar(controles):
    return [
        _cuantas(controles),
        t("Las sesiones que ya estén abiertas no lo notan hasta que se abran de nuevo."),
    ]


def _de_aqui(controles):
    estado = controles.estado()
    nombres = (("guardian", t("Guardián al día")), ("claude", t("Claude Code")), ("git", t("Git")))
    return [{"nombre": nombre, "puesto": estado[clave], "detalle": ""} for clave, nombre in nombres]


def revisar(controles):
    """Los controles puestos de verdad, para la terminal y para el panel. Pregunta a GitHub.

    `falta`: activar pondría algo. Lo que no arregla activar (proteger la rama en GitHub, decir qué pruebas valen)
    sale sin poner, pero no cuenta."""
    aqui, ahora = _de_aqui(controles), controles.situacion()
    puesto, frase = _fusion(controles, ahora)
    return {
        "controles": [*aqui, {"nombre": t("Fusión"), "puesto": puesto, "detalle": frase}],
        "activas": any(control["puesto"] for control in aqui[1:]),
        "falta": not all(control["puesto"] for control in aqui) or (ahora.caso == puerta.LOCAL and not controles.con_puerta(ahora.repo)),
    }


def lista(controles):
    """Cada regla de las skills, con lo que hace y si está puesta en este proyecto."""
    todas, apagadas = controles.reglas()
    hechas = [_de_lectura(skill, patrones) for skill, patrones in todas.lecturas.items()]
    hechas += [_de_regla(regla) for regla in (*todas.de_orden, *todas.de_contenido)]
    return [
        {**una, "puesta": una["id"] not in apagadas, "apagar": shlex.join(["managents", "reglas", "apagar", una["id"], controles.nombre])}
        for una in hechas
    ]


def _de_lectura(skill, patrones):
    return {
        "id": guardian.DE_LECTURA + skill, "skill": skill, "tipo": "lectura", "ficheros": patrones,
        "motivo": t("Hay que cargar la skill «{skill}» antes de tocar sus ficheros.", skill=skill),
        "cuando": t("Al ir a cambiar uno de esos ficheros sin haber cargado la skill en esa conversación. Una vez cargada no vuelve a saltar, salvo que la conversación se compacte. Cada subagente tiene que cargarla."),
        "quien": t("Claude Code, antes de escribir."),
        "patron": "", "salta": [], "no_salta": [],
    }


def _de_regla(regla):
    if regla.tipo == "orden":
        cuando, quien = t("Al ir a ejecutar una orden de terminal que casa con el patrón."), t("Claude Code, antes de ejecutarla.")
    else:
        cuando = t("Al añadir a uno de esos ficheros una línea que casa con el patrón. Lo que ya estaba escrito no salta.")
        quien = t("Claude Code, antes de escribir, y git, al crear el commit.")
    if regla.comprobacion:
        cuando = f"{cuando} {t(_COMPROBACIONES[regla.comprobacion])}"
    return {
        "id": regla.id, "skill": regla.skill, "tipo": regla.tipo, "ficheros": regla.ficheros, "motivo": regla.motivo,
        "cuando": cuando, "quien": quien, "patron": regla.patron.pattern, "salta": regla.salta, "no_salta": regla.no_salta,
    }


# Lo que mira cada comprobación de `guardian.COMPROBACIONES`, además del patrón.
_COMPROBACIONES = {
    "worktree_con_ignorados": marca("Además, el worktree tiene que guardar ficheros que git ignora y que no se vuelven a generar solos."),
    "npx_sin_dependencia": marca("Además, la herramienta no puede estar instalada en el proyecto ni en su package.json."),
    "rama_ya_fusionada": marca("Además, la PR de la rama tiene que estar ya fusionada, o GitHub no contestar."),
}


def _no_hay(regla, conocidas):
    return t("No hay ninguna regla «{regla}». Hay: {conocidas}", regla=regla, conocidas=", ".join(sorted(conocidas)))


def _fusion(controles, ahora):
    """(puesto, frase) de quién exige las pruebas en verde para fusionar."""
    if ahora.caso == puerta.SIN_GITHUB:
        return None, t("sin GitHub, nadie exige las pruebas")
    if ahora.caso == puerta.SERVIDOR:
        return True, t("GitHub exige las pruebas en «{rama}»", rama=ahora.principal)
    if ahora.caso == puerta.DISPONIBLE:
        return False, t("GitHub puede proteger «{rama}» y no exige pruebas: actívalo en los ajustes del repo", rama=ahora.principal)
    if ahora.caso == puerta.NO_SE_SABE:
        return False, t("no se sabe, no se pudo preguntar a GitHub ({motivo})", motivo=ahora.motivo)
    if not controles.con_puerta(ahora.repo):
        return False, t("GitHub no puede proteger «{rama}» y falta la puerta local: managents reglas activar", rama=ahora.principal)
    suya = controles.puerta(ahora.repo)
    if not suya.ci and not suya.ordenes:
        return False, t("puerta local cerrada hasta que digas qué pruebas valen: managents reglas pruebas --help")
    return True, t("puerta local; no cubre la web. Vale: {pruebas}", pruebas=_que_vale(suya))


def _que_vale(suya):
    partes = [t("el flujo «{flujo}» de GitHub", flujo=" + ".join(suya.ci))] if suya.ci else []
    partes += [t("{cuantas} órdenes de prueba aquí", cuantas=len(suya.ordenes))] if suya.ordenes else []
    return t(" o ").join(partes)


def _pruebas(controles, ci, ordenes):
    """Sin opciones, las enseña; con ellas, valen esas y ninguna más."""
    ahora = controles.situacion()
    if ahora.caso != puerta.LOCAL or not controles.con_puerta(ahora.repo):
        raise NoSePuede(t("Este proyecto no tiene la puerta local de fusión: managents reglas estado dice por qué."))
    suya = controles.puerta(ahora.repo)
    if ci is not None or ordenes is not None:
        if any(not prueba.strip() for prueba in (*(ci or []), *(ordenes or []))):
            raise NoSePuede(t("Hay una prueba vacía."))
        suya.guardar(ci=ci or [], ordenes=ordenes or [])
    for flujo in suya.ci:
        print(f"  GitHub · {flujo}")
    for numero, orden in enumerate(suya.ordenes, 1):
        print(f"  {numero} · {orden}")
    if not suya.ci and not suya.ordenes:
        print(t("Ninguna: no se puede fusionar."))
    return 0


def _probar(solo, configuracion):
    """En el repo de esta carpeta, que puede ser un worktree."""
    try:
        suya = guardian.puerta_de_carpeta(carpeta(configuracion), Path.cwd())
        if suya is None:
            raise NoSePuede(t("Este proyecto no tiene la puerta local de fusión: managents reglas estado dice por qué."))
        if solo is not None and not 1 <= solo <= len(suya.ordenes):
            raise NoSePuede(t("No hay orden número {numero}.", numero=solo))
        return 0 if puerta.probar(suya, Path.cwd(), solo) else 1
    except guardian.SinPuerta as error:
        raise NoSePuede(t("Falta {ruta}. Repite: managents reglas activar", ruta=error)) from error
    except RuntimeError as error:  # git no puede decir qué commit hay
        raise NoSePuede(str(error)) from error


def _permitir(regla, configuracion):
    reglas = guardian.cargar(skills(configuracion))
    conocidas = [*(r.id for r in (*reglas.de_orden, *reglas.de_contenido)), *guardian.DE_LA_PUERTA]
    if regla not in conocidas:
        raise NoSePuede(_no_hay(regla, conocidas))
    guardian.Memoria(carpeta(configuracion)).permitir(regla)
    print(t("Permitida una vez: «{regla}».", regla=regla))
    return 0
