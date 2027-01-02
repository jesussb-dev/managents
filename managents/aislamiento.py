"""Con qué se aíslan las órdenes del agente autónomo de Claude Code, para que no llegue a sus propios controles.

El guardián (`guardian.py`) reconoce la orden que los tocaría; lo que hace un guion por dentro no lo ve. Aquí lo impide el
sistema: Claude Code ejecuta cada orden, y todo lo que ella lance, con el disco en solo lectura salvo lo que el agente
necesita (su «sandbox», que en Linux es bubblewrap). Edit y Write no pasan por ahí: para esas van reglas de permisos por
ruta, que decide Claude Code y no el modelo. Qué cubre y qué no: `docs/diseno-reglas.md` · «El agente autónomo, aislado».
"""

import contextlib
import ipaddress
import os
import re
import shlex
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
# Cada dirección veta también sus otras formas (`127.1`, `2130706433`, `[::ffff:…]`) y los nombres que lleven a ella. No valen rangos ni
# `127.*`: de 127.0.0.0/8 van las que se usan (la 127.0.1.1 es la del nombre del equipo en Debian), y las demás siguen abiertas.
ESTE_EQUIPO = ("localhost", "*.localhost", "127.0.0.1", "127.0.0.2", "127.0.1.1", "0.0.0.0", "[::]", "[::1]")
RED = Path("/proc/net")
_LOCAL = re.compile(r"\|-- (\S+)\n\s+/32 host LOCAL")
MAVEN = Path(__file__).with_name("maven-aislado.xml")
# Maven 3.9 no se identifica ante el proxy en todas las bajadas si hace varias a la vez, y falla con un 407 (3.9.9, siempre; la 3.10, no).
DE_UNA_EN_UNA = "-Daether.connector.basic.threads=1"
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


def _este_equipo():
    """Lo que lleva a los servicios de este equipo: lo de siempre, su nombre y las direcciones que tiene ahora (la de la red
    local, la de docker…). Las que coja después, al cambiar de red, no están."""
    direcciones = []
    with contextlib.suppress(OSError):
        direcciones += _LOCAL.findall((RED / "fib_trie").read_text(encoding="ascii"))
    with contextlib.suppress(OSError):
        suyas = (linea.split()[0] for linea in (RED / "if_inet6").read_text(encoding="ascii").splitlines())
        direcciones += [f"[{ipaddress.IPv6Address(bytes.fromhex(una))}]" for una in suyas]
    nombre = os.uname().nodename
    return list(dict.fromkeys([*ESTE_EQUIPO, *([nombre, f"{nombre}.local"] if nombre else []), *direcciones]))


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
            "network": {"allowedDomains": ["*"], "deniedDomains": _este_equipo()},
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


def con_maven(ajustes, fichero=MAVEN):
    """Los mismos ajustes, y con qué puede Maven bajar dependencias: dentro solo se sale por el proxy del aislamiento, y Maven no
    mira `HTTPS_PROXY`. No abre nada: es el proxy que ya usan npm, curl y git, con los mismos sitios vetados.

    Lo añade Claude Code al principio de cada orden del agente (`CLAUDE_ENV_FILE`) y no va en `env`, que llegaría también a los
    ganchos de la persona: corren fuera, donde ese proxy no existe. Sin él, o en otro puerto que el de `fichero`, no cambia nada."""
    if any(letra.isspace() for letra in str(fichero)):  # `mvn` parte MAVEN_ARGS por los espacios: con uno, no arrancaría
        return ajustes
    suya = shlex.quote(str(fichero))
    # Si ya lleva unos ajustes globales no se toca: son los de la persona, o estos mismos al reanudar la sesión, que repite la línea.
    linea = (
        f'if [ "${{CLOUDSDK_PROXY_PORT:-}}" = 3128 ] && [ -r {suya} ]; then '
        'case " ${MAVEN_ARGS:-}" in *" -gs "*|*" --global-settings"*) ;; '
        f'*) export MAVEN_ARGS="-gs "{suya}" {DE_UNA_EN_UNA}${{MAVEN_ARGS:+ $MAVEN_ARGS}}" ;; esac; fi'
    )
    orden = f"printf '%s\\n' {shlex.quote(linea)} >> \"$CLAUDE_ENV_FILE\""
    ganchos = dict(ajustes["hooks"])
    ganchos["SessionStart"] = [*ganchos.get("SessionStart", ()), {"hooks": [{"type": "command", "command": orden}]}]
    return {**ajustes, "hooks": ganchos}
