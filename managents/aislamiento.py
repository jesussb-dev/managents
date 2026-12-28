"""Con qué se aíslan las órdenes del agente autónomo de Claude Code, para que no llegue a sus propios controles.

El guardián (`guardian.py`) reconoce la orden que los tocaría; lo que hace un guion por dentro no lo ve. Aquí lo impide el
sistema: Claude Code ejecuta cada orden, y todo lo que ella lance, con el disco en solo lectura salvo lo que el agente
necesita (su «sandbox», que en Linux es bubblewrap). Edit y Write no pasan por ahí: para esas van reglas de permisos por
ruta, que decide Claude Code y no el modelo. Qué cubre y qué no: `docs/diseno-reglas.md` · «El agente autónomo, aislado».
"""

import os
from pathlib import Path

from managents import config, encuentro, guardian, reglas, servicios
from managents.idioma import t

# Cachés de herramientas de desarrollo, dentro de HOME: sin ellas un agente no podría instalar
# dependencias ni pasar las pruebas de un proyecto con npm o Maven.
CACHES = (".npm", ".m2/repository", ".m2/wrapper")
PROGRAMAS = {"bwrap": "bubblewrap", "socat": "socat"}  # los que usa Claude Code en Linux → el paquete que los trae
# Lo mismo que hará Claude Code: hay sistemas con bubblewrap instalado que no le dejan crear el espacio aparte (Ubuntu, con AppArmor).
# Este equipo, visto desde dentro: por el proxy del aislamiento se llegaría al panel, que puede abrir una sesión sin aislar.
# Los servidores que arranca el propio agente no pasan por él.
ESTE_EQUIPO = ("localhost", "*.localhost", "127.0.0.1", "0.0.0.0", "::1")
PRUEBAS = (
    ["bwrap", "--unshare-user", "--unshare-pid", "--unshare-net", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "true"],
    ["socat", "-V"],
)


class NoSePuede(Exception):
    """Este equipo no puede aislar al agente, con el motivo en palabras."""


def comprobar(ejecutar):
    """Antes de lanzar: sin aislamiento no hay agente, y es mejor decirlo aquí que dejarlo morir al arrancar."""
    for orden in PRUEBAS:
        programa = orden[0]
        try:
            resultado = ejecutar(orden, espera=servicios.ESPERA_DE_CONSULTA)
        except FileNotFoundError as error:
            raise NoSePuede(
                t("El agente trabaja aislado y para eso falta «{programa}»: instala el paquete {paquete}.",
                  programa=programa, paquete=PROGRAMAS[programa])
            ) from error
        except OSError as error:
            raise NoSePuede(_no_deja(programa, error.strerror or error)) from error
        if resultado.codigo is None:
            raise NoSePuede(_no_deja(programa, t("no ha contestado a tiempo")))
        if resultado.codigo != 0:
            raise NoSePuede(_no_deja(programa, servicios.motivo(resultado)))


def _no_deja(programa, motivo):
    return t("El agente trabaja aislado y este sistema no deja a «{programa}» hacerlo: {motivo}", programa=programa, motivo=motivo)


def controles(proyecto, configuracion, entorno):
    """Lo que ningún agente puede cambiar, venga la orden de donde venga: (carpetas, ficheros)."""
    casa = Path.home()
    de_claude = Path(entorno.get("CLAUDE_CONFIG_DIR") or casa / ".claude")
    carpetas = [
        reglas.carpeta(configuracion),  # el guardián instalado, sus reglas y las que están apagadas
        Path(configuracion.boveda) / "Agente",  # las skills, con sus `reglas.json`
        Path(configuracion.boveda) / ".git",  # sus ganchos se ejecutarían fuera, en el siguiente commit de la persona
        Path(configuracion.cache),  # los ajustes con los que se abren él y las demás sesiones
    ]
    ficheros = [
        config.RUTA,
        Path(proyecto.ruta) / guardian.AJUSTES_LOCALES,
        de_claude / "settings.json",
        de_claude / "settings.local.json",
    ]
    return carpetas, ficheros


def _reales(rutas):
    """Cada ruta y, si pasa por un enlace, también la de verdad: el aislamiento puede no reconocer una por la otra."""
    return [str(una) for una in dict.fromkeys(una for ruta in rutas for una in (Path(ruta), Path(ruta).resolve()))]


def ajustes(proyecto, configuracion, propias, entorno=None):
    """Lo que se añade al `--settings` del agente. `propias` es la carpeta donde deja sus afirmaciones y su nombre."""
    entorno = os.environ if entorno is None else entorno
    casa = Path.home()
    carpetas, ficheros = map(_reales, controles(proyecto, configuracion, entorno))
    ocultas = [Path(configuracion.cache)]  # ahí deja la aplicación lo que dice el servidor; hasta la 0.7.1, también su llave
    llave = encuentro.carpeta(entorno)
    if llave is not None and llave.parent.is_dir():
        llave.mkdir(mode=0o700, exist_ok=True)  # una ruta que aún no existe no se puede ocultar
        ocultas.append(llave)
    ocultas = _reales(ocultas)
    escribe = ["/tmp", propias, Path(entorno.get("XDG_CACHE_HOME") or casa / ".cache"), *(casa / cache for cache in CACHES)]
    return {
        "sandbox": {
            "enabled": True,
            "failIfUnavailable": True,  # si no, Claude Code seguiría sin aislar nada
            "allowUnsandboxedCommands": False,  # si no, podría repetir fuera lo que se le niega dentro
            "autoAllowBashIfSandboxed": False,  # estar aislada no le ahorra a una orden la revisión del modo automático
            "filesystem": {
                "allowWrite": _reales(escribe),  # además de su worktree y la bóveda, que ya las tiene
                "denyWrite": [ruta for ruta in (*carpetas, *ficheros) if os.path.exists(ruta)],
                "denyRead": ocultas,
            },
            "network": {"allowedDomains": ["*"], "deniedDomains": list(ESTE_EQUIPO)},
        },
        # `//` es una ruta desde la raíz: con una sola barra sería relativa al fichero de ajustes.
        "permissions": {
            "deny": [
                *(f"Edit(/{ruta}/**)" for ruta in carpetas),
                *(f"Edit(/{ruta})" for ruta in ficheros),
                *(f"Read(/{ruta}/**)" for ruta in ocultas),
            ]
        },
    }
