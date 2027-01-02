"""El guardián: decide si una acción incumple una regla, siempre igual y sin que intervenga un modelo.

Lo ejecutan Claude Code, antes de cada herramienta, y git, antes de mover una rama. Corre suelto
(`python3 -I -S guardian.py claude|agente|git|subida`), copiado a los datos de ManAgents junto a un `ajustes.json`
que dice dónde están las skills y qué se apunta: por eso no importa nada del paquete.

- `claude`: una sesión con una persona delante. Cambiar los propios controles se le pregunta.
- `agente`: el agente autónomo. Cambiarlos se rechaza.
  En los dos, si los ajustes cambian a media sesión y dejan de llamar a este guion, Claude Code no los aplica.
- `git`: el suceso `reference-transaction`, que `--no-verify` no se salta.
- `subida`: el suceso `pre-push`, solo en los proyectos con la puerta local de fusión.

Si algo falla aquí dentro, la acción se rechaza: un control que se abre al romperse no es un control.
El diseño, con lo que no garantiza, está en `docs/diseno-reglas.md`.
"""

import fcntl
import fnmatch
import glob
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from contextlib import contextmanager, suppress
from pathlib import Path

ESPERA = 15  # segundos para cada orden de git o de gh que lanza una comprobación
CADUCIDAD = 30 * 86400  # segundos que se guarda qué skills leyó una sesión
CLAVES = {"id", "tipo", "patron", "comprobacion", "ficheros", "motivo", "salta", "no_salta"}

MENSAJES = {
    "es": {
        "lectura": "Antes de tocar {fichero} hay que cargar la skill «{skill}» (herramienta Skill, o leer entero {ruta}). Cárgala y repite.",
        "regla": "Regla «{id}» ({skill}): {motivo}",
        "excepcion": "Si de verdad hace falta una excepción, la da la persona desde su terminal: managents reglas permitir {id}",
        "sin_verificar": "No se saltan los ganchos de git (--no-verify). Arregla lo que rechazan.",
        "ganchos": "Los ganchos de git de este proyecto no se apagan ni se cambian desde una sesión.",
        "mando": "Activar, desactivar o permitir reglas lo hace la persona desde su terminal, no el agente.",
        "controles": "{fichero} es parte de los controles que vigilan esta sesión: cambiarlo lo decide la persona.",
        "fusion": "Puerta de fusión de {repo}: {motivo}",
        "fusion_sin_commit": "pasa --match-head-commit {sha}, el commit entero que se va a fusionar.",
        "fusion_sin_pr": "GitHub no contesta por esa PR y no se sabe qué se fusionaría ({error}).",
        "fusion_sin_pruebas": "falta decir qué pruebas valen. Lo hace la persona desde su terminal: managents reglas pruebas --help",
        "fusion_sin_verde": "las pruebas de {sha} no constan en verde.",
        "fusion_ci": "En GitHub, el flujo «{flujo}»: {estado}.",
        "fusion_local": "Aquí faltan {faltan} de {total} órdenes de prueba. Con ese commit puesto y sin cambios: managents reglas probar",
        "fusion_otra_via": "se fusiona y se sube con una PR y «gh pr merge», que es donde se miran las pruebas.",
        "fusion_proteccion": "la protección de «{principal}» y las reglas del repo (rulesets) las cambia la persona, desde su terminal o en la web de GitHub, no el agente.",
        "fusion_nombre": "el nombre de «{principal}» lo cambia la persona, desde su terminal o en la web de GitHub, no el agente.",
        "fusion_repo": "el nombre del repo, su visibilidad, si está archivado y cuál es su rama principal lo cambia la persona, desde su terminal o en la web de GitHub, no el agente.",
        "fusion_dueno": "borrar el repo o pasarlo a otro dueño lo hace la persona, desde su terminal o en la web de GitHub, no el agente.",
        "fusion_organizacion": "las reglas de una organización (rulesets) valen también para sus repos, y las cambia la persona, desde su terminal o en la web de GitHub, no el agente.",
        "proteccion": "En {repo} están puestas las reglas de ManAgents: {motivo}",
        "proteccion_sin_principal": "la protección de sus ramas, su nombre y las reglas del repo (rulesets) los cambia la persona, desde su terminal o en la web de GitHub, no el agente. No consta cuál es la rama principal, y por eso cuentan todas: lo apunta la persona con «managents reglas activar».",
        "proteccion_sin_saber": "No se sabe a qué repo o a qué rama va «{orden}», y puede cambiar la protección de la rama principal de uno con las reglas de ManAgents puestas, o el repo mismo, que es cosa de la persona. Si no es ese, repítela con la ruta entera escrita, también la rama: «gh api … repos/dueño/repo/…».",
        "ci_nada": "no ha corrido sobre ese commit",
        "ci_mal": "sin acabar o en rojo ({cuales})",
        "ci_saltada": "no ha llegado a probar nada",
        "subida": "A «{principal}» no se sube directamente: abre una rama y una PR.",
        "sin_puerta": "la puerta de fusión está puesta en git, pero falta {ruta}. Que la persona repita: managents reglas activar",
        "averia": "El guardián de ManAgents ha fallado y, por seguridad, rechaza la acción: {error}",
        "carpeta": "No se sabe en qué carpeta actúa «{orden}»: depende de una variable o de otra orden, o esa carpeta aún no existe. Repítela sola y con la ruta entera: «cd /ruta/entera && …» o «git -C /ruta/entera …».",
        "repo": "No se sabe a qué repo va «{orden}». Repítela con el repo escrito y la PR por su número: «gh -R dueño/repo …».",
        "ruta": "No se sabe dónde escribe «{orden}»: la ruta de la API depende de una variable, de otra orden o de la rama en la que estés, y puede ser una fusión, la rama principal o su protección. Repítela con la ruta entera escrita, también la rama: «gh api … repos/dueño/repo/…».",
        "campos": "No se ve qué le cambia al repo «{orden}»: los campos llegan de un fichero, de otra orden o de una variable, y el nombre, la visibilidad, el archivado y la rama principal los cambia la persona. Repítela con cada campo escrito: «gh api -X PATCH repos/dueño/repo -f description=…».",
        "repo_entero": "No se sabe a qué repo va «{orden}», y puede ser uno con las reglas de ManAgents puestas. Repítela con el repo escrito entero: «dueño/repo».",
        "mutacion": "No se sabe a qué repo va «{orden}»: esa mutación lo dice con un identificador, y puede ser uno con puerta de fusión. Fusiona con «gh pr merge N -R dueño/repo --match-head-commit …», y para lo demás usa la API con el repo escrito: «gh api … repos/dueño/repo/…».",
        "rota": "{ruta}: {error}",
    },
    "en": {
        "lectura": "Before touching {fichero} you must load the “{skill}” skill (Skill tool, or read all of {ruta}). Load it and try again.",
        "regla": "Rule “{id}” ({skill}): {motivo}",
        "excepcion": "If an exception is really needed, the person grants it from their terminal: managents reglas permitir {id}",
        "sin_verificar": "Git hooks are not skipped (--no-verify). Fix what they reject.",
        "ganchos": "This project's git hooks are not turned off or changed from a session.",
        "mando": "Enabling, disabling or allowing rules is done by the person from their terminal, not by the agent.",
        "controles": "{fichero} is part of the controls that watch this session: changing it is the person's decision.",
        "fusion": "Merge gate of {repo}: {motivo}",
        "fusion_sin_commit": "pass --match-head-commit {sha}, the full commit that is going to be merged.",
        "fusion_sin_pr": "GitHub does not answer for that PR, so what would be merged is unknown ({error}).",
        "fusion_sin_pruebas": "nobody has said which tests count. The person does it from their terminal: managents reglas pruebas --help",
        "fusion_sin_verde": "the tests of {sha} are not on record as passing.",
        "fusion_ci": "On GitHub, the “{flujo}” workflow: {estado}.",
        "fusion_local": "Here, {faltan} of {total} test commands are missing. With that commit checked out and no changes: managents reglas probar",
        "fusion_otra_via": "merging and uploading go through a PR and “gh pr merge”, which is where the tests are checked.",
        "fusion_proteccion": "the protection of “{principal}” and the repo's rulesets are changed by the person, from their terminal or on GitHub's website, not by the agent.",
        "fusion_nombre": "the name of “{principal}” is changed by the person, from their terminal or on GitHub's website, not by the agent.",
        "fusion_repo": "the repo's name, its visibility, whether it is archived and which branch is the main one are changed by the person, from their terminal or on GitHub's website, not by the agent.",
        "fusion_dueno": "deleting the repo or transferring it to another owner is done by the person, from their terminal or on GitHub's website, not by the agent.",
        "fusion_organizacion": "an organization's rulesets also apply to its repos, and they are changed by the person, from their terminal or on GitHub's website, not by the agent.",
        "proteccion": "The ManAgents rules are on in {repo}: {motivo}",
        "proteccion_sin_principal": "the protection of its branches, their names and the repo's rulesets are changed by the person, from their terminal or on GitHub's website, not by the agent. Its main branch is not on record, so all of them count: the person records it with “managents reglas activar”.",
        "proteccion_sin_saber": "It is not known which repo or which branch “{orden}” goes to, and it may change the protection of the main branch of one with the ManAgents rules on, or the repo itself, which is up to the person. If it is not that one, repeat it with the full path written out, the branch too: “gh api … repos/owner/repo/…”.",
        "ci_nada": "it has not run on that commit",
        "ci_mal": "unfinished or failed ({cuales})",
        "ci_saltada": "it did not get to test anything",
        "subida": "“{principal}” is not pushed to directly: open a branch and a PR.",
        "sin_puerta": "the merge gate is set in git, but {ruta} is missing. The person has to repeat: managents reglas activar",
        "averia": "The ManAgents guardian failed and, to be safe, rejects the action: {error}",
        "carpeta": "It is not known which folder “{orden}” acts on: it depends on a variable or on another command, or that folder does not exist yet. Repeat it on its own and with the full path: “cd /full/path && …” or “git -C /full/path …”.",
        "repo": "It is not known which repo “{orden}” goes to. Repeat it with the repo written out and the PR by its number: “gh -R owner/repo …”.",
        "ruta": "It is not known where “{orden}” writes: the API path depends on a variable, on another command or on the branch you are on, and it may be a merge, the main branch or its protection. Repeat it with the full path written out, the branch too: “gh api … repos/owner/repo/…”.",
        "campos": "It is not visible what “{orden}” changes in the repo: the fields come from a file, another command or a variable, and the name, the visibility, the archiving and the main branch are changed by the person. Repeat it with every field written out: “gh api -X PATCH repos/owner/repo -f description=…”.",
        "repo_entero": "It is not known which repo “{orden}” goes to, and it may be one with the ManAgents rules on. Repeat it with the full repo written out: “owner/repo”.",
        "mutacion": "It is not known which repo “{orden}” goes to: that mutation names it with an identifier, and it may be one with a merge gate. Merge with “gh pr merge N -R owner/repo --match-head-commit …”, and for anything else use the API with the repo written out: “gh api … repos/owner/repo/…”.",
        "rota": "{ruta}: {error}",
    },
}


class ReglaRota(Exception):
    pass


class SinSaber(Exception):
    """No se sabe en qué carpeta, en qué repo o sobre qué ruta de la API actúa una orden, y la decisión depende de ello. Lleva
    la clave del mensaje."""


# ---------------------------------------------------------------- órdenes de una línea de terminal

_SEPARADORES = set(";&|()\n")
_PREVIAS = {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "}", "time", "command", "exec", "builtin", "nohup", "sudo", "env"}
_ASIGNACION = re.compile(r"[A-Za-z_]\w*\+?=")
# Un documento, sin mirar en qué comillas está: como `_SUSTITUCION`, solo para lo que `_recorre` no sabe seguir.
_DOCUMENTO = re.compile(r"(?<!<)<<(?!<)-?[ \t]*(['\"]?)([A-Za-z_][\w.-]*)\1([^\n]*)\n(.*?)(?<=\n)[ \t]*\2[ \t]*(?=\n|\)|$)", re.S)
# Donde sí se abre un documento: su marca, que con cualquier comilla o barra hace texto todo lo de dentro.
_MARCA = re.compile(r"""<<(-?)[ \t]*((?:\\[^\n]|'[^']*'|"(?:[^"\\]|\\.)*"|[^\s;&|()<>'"\\`])+)""", re.S)
_SHELLS = {"sh", "bash", "zsh", "dash"}
# Lo que un shell lee como órdenes con `source`: lo que le llega. Sin nada detrás, es que sigue un `<(…)`.
_ENTRADA = re.compile(r"/dev/(stdin|fd/\d+)|/proc/self/fd/\d+")
_ABREN, _CIERRAN = {"{", "if", "while", "until", "for", "select", "case"}, {"}", "fi", "done", "esac"}
_BUCLES = {"while", "until", "for", "select"}
_MUEVEN = {"cd", "pushd", "popd"}
# De las `_PREVIAS`, las que siguen en este mismo shell: con las demás, un `cd` no mueve nada.
_DE_ESTE_SHELL = {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "}", "time", "command", "builtin"}
# Las que pueden dejar una variable a lo que se ejecute después.
_EXPORTAN = {"export", "declare", "typeset", "readonly", "local"}
# Si la exportan, según sus opciones: None es que la dejan como estaba. De las demás maneras, no se sabe cómo queda.
_EXPORTA = {
    "export": True, "export-n": False, "declare-x": True, "typeset-x": True, "declare+x": False, "typeset+x": False, "declare": None, "typeset": None,
    "unset": False, "unset-v": False,
}
_CAMBIAN_SIN_VERSE = {"eval", "source", ".", "function"}  # con una de estas, no se sabe si una variable sigue como se dejó
# Con una de estas en la línea, una variable puede cambiar sin que se vea su nombre.
_CAMBIAN_VALORES = {"eval", "source", ".", "read", "mapfile", "readarray", "declare", "typeset", "local", "readonly", "getopts", "let", "alias", "trap"}
# `$(…)` o `…`, sin mirar en qué comillas están: solo para lo que `_recorre` no sabe seguir. Una comilla invertida
# escapada es texto: se consume junto a su barra, para no abrir nada con ella.
_SUSTITUCION = re.compile(r"\\[\\`]|\$\(([^()]*)\)|`((?:[^`\\]|\\.)*)`", re.S)
_INVERTIDAS = re.compile(r"`((?:[^`\\]|\\.)*)`", re.S)
_COMILLAS_SIMPLES = re.compile(r"'[^']*'|\$'(?:[^'\\]|\\.)*'", re.S)
# Lo que `_leer` deja en el texto limpio: dónde había un documento, como si se leyera de un fichero, y dónde empieza una
# sustitución. El número dice cuál. En una orden no puede haber un `\0` de verdad.
_ES_DOCUMENTO, _ES_SUSTITUCION = re.compile(r"\0d(\d+)"), re.compile(r"\0s(\d+)\0")
# Lo que vale cada escape de `$'…'`, sin contar los numéricos.
_ESCAPES = {"a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v", "\\": "\\", "'": "'", '"': '"', "?": "?"}
_ESCAPE = re.compile(r"\\(?:([0-7]{1,3})|x(?:\{([0-9a-fA-F]*)\}?|([0-9a-fA-F]{1,2}))|u([0-9a-fA-F]{1,4})|U([0-9a-fA-F]{1,8})|c(\\\\|.)|(.))", re.S)
# Una palabra que puede ser reservada, y las que dejan detrás otra orden: tras cualquier otra, `case` es un argumento.
_ENTERA = re.compile(r"[a-z!{}]+(?=[\s;&|()]|$)")
_SIGUEN = {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "}", "time", "fi", "done", "esac"}
_FIN_DE_CASO = re.compile(r";;&|;;|;&")
# Lo que ejecuta otra orden, con sus opciones que llevan un valor detrás: las letras, y las largas con la suya (la que no
# tiene, con cualquiera de ellas).
_DE_QUIEN_EJECUTA = {
    "env": ("uCSa", {"unset": "u", "chdir": "C", "split-string": "S", "argv0": "a", "env0-from": "a"}),
    "sudo": ("CDghpRrTtUu", {
        "close-from": "C", "chdir": "D", "group": "g", "host": "h", "prompt": "p", "chroot": "R", "role": "r", "command-timeout": "T", "type": "t",
        "other-user": "U", "user": "u",
    }),
    "exec": ("a", {}),
    "time": ("fo", {"format": "f", "output": "o"}),
    "timeout": ("ks", {"kill-after": "k", "signal": "s"}),
    "xargs": ("adEeIiLlnPs", {
        "arg-file": "a", "delimiter": "d", "max-args": "n", "max-procs": "P", "max-chars": "s", "process-slot-var": "s", "max-lines": "l", "replace": "i",
    }),
    "nice": ("n", {"adjustment": "n"}),
    "ionice": ("cnpPu", {"class": "c", "classdata": "n", "pid": "p", "pgid": "P", "uid": "u"}),
    "chrt": ("TPD", {"sched-runtime": "T", "sched-period": "P", "sched-deadline": "D"}),
    "taskset": ("", {}),
    "stdbuf": ("ioe", {"input": "i", "output": "o", "error": "e"}),
    "setsid": ("", {}),
    "flock": ("wE", {"timeout": "w", "wait": "w", "conflict-exit-code": "E", "start": "w", "length": "w"}),
}
_SOLO_PEGADO = {"xargs": "eil"}  # las letras que pueden ir sin valor: lo que sigue ya no es suyo
# Lo que va suelto entre las opciones y la orden: la duración, el fichero, los procesadores o la prioridad, que puede faltar.
_DELANTE = {"timeout": ".*", "flock": ".*", "taskset": ".*", "chrt": r"\d+|\$.*"}
_CAMBIA_DE_CARPETA = {"env": "C", "sudo": "D"}
_ESCRIBE_EN = {"time": "o"}  # el fichero en el que escribe quien ejecuta la orden, y no ella
# Va delante de lo que `xargs -I` cambia por lo que le llega. Se lee como una variable de la que no se sabe el valor, esté entre
# las comillas que esté y también en el texto que se da a otro shell.
_LLEGA = "$\0x"
# Opciones de git y de gh que van antes del subcomando y llevan un valor detrás.
_GLOBALES = {"git": {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--exec-path"}, "gh": {"-R", "--repo"}}


class Orden:
    """Una orden simple: `texto` normalizado para los patrones, y lo que hace falta para mirarla mejor."""

    def __init__(self, partes, asignaciones, salidas):
        self.asignaciones, self.salidas = asignaciones, salidas
        self.todas = partes
        self.programa = os.path.basename(partes[0]) if partes else ""
        self.globales, resto = [], partes[1:]
        con_valor = _GLOBALES.get(self.programa)
        while con_valor and resto and resto[0].startswith("-"):
            cuantas = 2 if resto[0] in con_valor else 1
            self.globales += resto[:cuantas]
            resto = resto[cuantas:]
        self.partes = [self.programa, *resto] if partes else []
        self.texto = " ".join(self.partes).replace("\n", " ")  # en un patrón, `.` no casa con un salto de línea
        self.dentro = ()  # los subshells en los que va, de fuera adentro: un `cd` de dentro no sale de ellos
        self.crudas = partes  # como `todas`, con las marcas de lo que se sustituye y de lo que va entre comillas
        self.valores = {}  # lo que vale aquí cada variable de la que se sabe
        self.rodean = self.bucles = ()  # ver `_Pieza`
        self.asignadas = self.en_otra = ()  # ver `_orden`
        self.anade = False  # si `xargs` le pone detrás lo que le llega, que no se sabe lo que es
        self.leida = False  # si le llega a un shell por su entrada: no se sabe a cuál de los de la línea
        self.git_dir = ""  # el `GIT_DIR` que le llega; None si no se sabe
        self.de_gh = {}  # lo mismo con las variables que dicen a `gh` a qué repo va, si le llega alguna
        self.cadena, self.cierta, self.a_la_vez, self.define, self.de_la_linea = None, True, False, False, False

    def situar(self, pieza, de_la_linea):
        """Lo que hace falta para saber si una asignación o un `cd` suyos valen para las órdenes que siguen."""
        self.dentro, self.rodean, self.bucles, self.define = pieza.dentro, pieza.rodean, pieza.bucles, pieza.define
        self.cadena, self.de_la_linea = pieza.cadena, de_la_linea
        # Si se ejecuta siempre. Si no, solo se sabe que lo ha hecho en lo que sigue con `&&`.
        self.cierta = pieza.primera and not pieza.en_bloque and not self.cadena.de_fondo
        # Si lo que sigue, aunque sea con `&&`, puede ir sin ella.
        self.a_la_vez = self.ajena or pieza.en_tuberia or self.cadena.con_o and not self.cierta

    def meter(self, suyas, otro_shell):
        """Las órdenes que ejecuta ella van donde va ella. En este mismo shell, no se sabe si llegan a hacerse."""
        for suya in suyas:
            if not otro_shell and not suya.dentro:
                suya.a_la_vez, suya.bucles = True, (*self.bucles, *suya.bucles)
            suya.dentro = (*self.dentro, *([self] if otro_shell else []), *suya.dentro)
            suya.rodean = (*self.rodean, *suya.rodean)
        return suyas

    def sabidas(self):
        """`globales` y lo que va detrás del programa, con las variables ya cambiadas; None, lo que no se sabe."""
        return [_lo_que_vale(cruda, self.valores) for cruda in self.crudas[1:]]

    def carpeta(self, base):
        """Dónde actúa: `base`, o la que diga `git -C`. None si no se sabe."""
        for opcion, valor in zip(self.globales, self.sabidas()[1:]):
            if opcion == "-C":
                base = _si_existe(_desde(base, valor))
        return base

    def repo(self, base):
        """La carpeta desde la que git encuentra el repo en el que actúa: la suya, o la de `--git-dir` o `GIT_DIR`. None si
        no se sabe. `--work-tree` no cuenta: no cambia de repo."""
        base, git_dir, sabidas = self.carpeta(base), self.git_dir, self.sabidas()
        for opcion, sabida, siguiente in zip(self.globales, sabidas, [*sabidas[1:], None]):
            if opcion == "--git-dir":
                git_dir = siguiente
            elif opcion.startswith("--git-dir="):
                git_dir = sabida and sabida.partition("=")[2] or None
        if git_dir == "":
            return base
        ruta = _desde(base, git_dir)
        if ruta and os.path.basename(ruta) == ".git" and os.path.isfile(ruta):  # el de un worktree, que dice dónde está el de verdad
            ruta = os.path.dirname(ruta)
        return _si_existe(ruta)


def _si_existe(ruta):
    """Una carpeta que no está puede crearse en la misma línea, o no llegar a entrarse en ella: no se sabe."""
    return ruta if ruta and os.path.isdir(ruta) and os.access(ruta, os.X_OK) else None


def _desde(base, ruta):
    return None if ruta is None or base is None and not os.path.isabs(ruta) else os.path.join(base or "/", ruta)


class _Palabra(str):
    """Una palabra como la da `shlex`, que guarda en `marcada` qué había entre comillas."""


def _cola(palabra, desde):
    """Lo que sigue a los `desde` primeros caracteres de una palabra, con sus marcas."""
    cola, marcada = _Palabra(palabra[desde:]), getattr(palabra, "marcada", None)
    if marcada is not None:
        cola.marcada = marcada[desde:] if marcada[:desde] == palabra[:desde] else "$"
    return cola


_DUDOSO = "\0?"  # a partir de aquí no se sabe qué va entre comillas
# Lo que pone `_con_marcas`: `\0l` delante de lo que es texto, y `\0,` donde empiezan y acaban unas comillas.
_MARCAS = re.compile(r"\0[l,?]")
_COMILLAS = re.compile(r"\\.|\$'(?:[^'\\]|\\.)*'|'[^']*'|\"(?:[^\"\\]|\\.)*\"", re.S)
_EN_PALABRA = re.compile(r"\0l(.)|\0,|\$(\w+)|\$\{(\w+)\}|([$`*?\[{\\\0])", re.S)


def _con_marcas(texto):
    def marcar(hallado):
        entero = hallado[0]
        if entero[0] == "\\":
            return "\0l" + entero
        if entero[0] == '"':
            return '\0,"' + re.sub(r"[~*?\[]|(?<!\$)\{", lambda h: "\0l" + h[0], entero[1:-1]) + '"\0,'
        if entero[0] == "$":
            return "$\0," + entero[1:]
        return "\0,'" + re.sub(r"[$~*?\[{`\\]", lambda h: "\0l" + h[0], entero[1:-1]) + "'\0,"

    return _COMILLAS.sub(marcar, texto)


def _lo_que_vale(palabra, valores):
    """Lo que el shell deja de una palabra, o None si no se ve con certeza: por una variable que no está en `valores`, una
    sustitución, un comodín, o porque no se sabe qué iba entre comillas."""
    texto = getattr(palabra, "marcada", None)
    if texto is None:
        texto = str(palabra)
        if "$" in texto:
            return None
    casa = re.match(r"~[^/]*", texto)
    if casa:
        if re.search(r"[\0$]", casa[0]):
            return None
        suya = valores.get("~") if casa[0] == "~" else os.path.expanduser(casa[0])
        if not suya or suya[0] == "~":
            return None
        texto = texto[casa.end() :]
    valor, copiado = "", 0
    for hallado in _EN_PALABRA.finditer(texto):
        nombre = hallado[2] or hallado[3]
        if hallado[4] or nombre and nombre not in valores:
            return None
        valor += texto[copiado : hallado.start()] + (valores[nombre] if nombre else hallado[1] or "")
        copiado = hallado.end()
    return (suya if casa else "") + valor + texto[copiado:] or None


def _trozos(linea, seguro):
    """Las palabras y los separadores. Desde `seguro` no se sabe qué hay entre comillas: se parte sin mirarlas."""
    linea, resto = (re.sub(r"(?<=\s)\d(?=[<>])", "", parte) for parte in (linea[:seguro], linea[seguro:]))  # el `2` de `2>`
    lector = shlex.shlex(linea, posix=True, punctuation_chars=";&|()<>\n")
    lector.whitespace = " \t\r"
    lector.whitespace_split = True
    lector.commenters = ""
    try:
        trozos = list(lector)
    except ValueError:
        trozos, resto = [], linea + resto
    resto = resto.replace("\\\n", " ").translate(str.maketrans("'\"", "  ", "\\"))
    return trozos + ["\n" if t.isspace() else t for t in re.split(r"(\s+|[;&|()\n]+|<(?=\0))", resto) if t.strip(" \t") or "\n" in t]


class _Cadena:
    """Unas órdenes seguidas con `&&`, `||` o `|`, hasta un `;`, un `&` o un salto de línea."""

    def __init__(self):
        self.empezada = self.espera = self.tubo = False  # `espera`: acaba en un signo tras el que un salto no la corta
        self.con_o = self.de_fondo = False


class _Pieza:
    """Los trozos de una orden simple, y si es un shell quien lee lo que escribe o lo que se le da."""

    def __init__(self, grupos, tras_un_shell=False, arrastra=()):
        self.trozos = []
        shell = next(n for n in range(len(grupos) - 1, -1, -1) if not n or grupos[n].abre.endswith("("))
        self.dentro = tuple(grupo for grupo in grupos if grupo.abre.endswith("("))
        self.rodean = tuple(uno for grupo in grupos for uno in (grupo, grupo.cadena))
        self.bucles = tuple(grupo for grupo in grupos[shell:] if grupo.abre in _BUCLES)  # los de su mismo shell
        self.en_bloque = shell < len(grupos) - 1
        self.cadena = grupos[-1].cadena
        self.primera, self.en_tuberia = not self.cadena.empezada, self.cadena.tubo
        self.cadena.empezada, self.cadena.espera, self.cadena.tubo = True, False, False
        self.define = False  # si es el nombre de una función
        self.al_shell = False  # si lo que escribe le llega a un shell
        self.arrastra = list(arrastra)  # las que escriben por ella: las de su `<(…)`, o las del grupo que redirige
        self.lo_lee = tras_un_shell  # si lo que se le da lo lee un shell: también el de un grupo, `{ bash; } <<FIN`

    def llega_a_un_shell(self):
        faltan = [self]
        while faltan:
            pieza = faltan.pop()
            pieza.al_shell = True
            faltan += pieza.arrastra
            pieza.arrastra = []


class _Grupo:
    """Lo que hay entre paréntesis, entre llaves o en un `for`, y la línea entera."""

    def __init__(self, abre="", fuera=None):
        self.abre, self.fuera = abre, fuera  # `fuera`: la orden que sigue al cerrarlo, en `$(`, `<(` y `>(`
        self.antes = [fuera] if abre == ">(" else []  # las de esta tubería que ya han pasado por un `|`
        self.ahora = []  # las que escriben en el próximo `|`
        self.acabadas = []  # las de las tuberías de antes: salen por donde salga el grupo
        self.con_shell = False
        self.cadena, self.nombre = _Cadena(), None  # `nombre`: lo que va delante de un paréntesis


def _piezas(trozos, al_shell):
    """Las órdenes simples, sabiendo de cada una si lo que escribe le llega a un shell por una tubería, aunque sea tras
    cerrar el grupo en que está. `al_shell`: si a uno le llega lo que escriba todo ello."""
    piezas, grupos, actual, tras_tuberia = [], [_Grupo()], None, False

    def acaba():
        nonlocal actual
        if actual and _lee_ordenes(_orden(actual.trozos)):
            actual.lo_lee = grupos[-1].con_shell = True
            for grupo in grupos:  # lo que entra en un grupo lo puede leer cualquiera de los de dentro
                for pieza in grupo.antes:
                    pieza.llega_a_un_shell()
                grupo.antes = []
        actual = None

    def cierra():
        nonlocal actual
        acaba()
        grupo = grupos.pop()
        grupos[-1].con_shell |= grupo.con_shell
        escriben = [*grupo.acabadas, *grupo.antes, *grupo.ahora]
        actual = grupo.fuera
        if grupo.abre == "<(":
            actual.arrastra += escriben
            if actual.al_shell or _lee_ordenes(_orden(actual.trozos)):
                actual.llega_a_un_shell()
        elif grupo.abre == ">(":
            grupos[-1].ahora += escriben
        elif not actual:  # detrás solo caben redirecciones. Lo de un `$(…)` es parte de la orden, no de lo que escribe
            if grupo.nombre and not escriben:
                grupo.nombre.define = True
            empieza(_Pieza(grupos, grupo.con_shell, escriben))

    def abre(*como):
        grupos.append(_Grupo(*como))

    def empieza(pieza):
        nonlocal actual
        actual = pieza
        piezas.append(pieza)
        grupos[-1].ahora.append(pieza)

    for trozo in trozos:
        vacia = not trozo and actual and actual.trozos  # `git -C '' push`: es una palabra, y sin ella `-C` se come la siguiente
        if not vacia and set(trozo) <= _SEPARADORES or trozo.endswith("(") and set(trozo) <= _SEPARADORES | set("<>"):
            for signo in re.findall(r"\|\||&&|\|&|[<>]\(|[^<>]", trozo):
                if signo in ("<(", ">("):
                    if not actual:
                        empieza(_Pieza(grupos))
                    abre(signo, actual)
                    actual = None
                elif signo == "(" and actual and actual.trozos and actual.trozos[-1].endswith("$"):
                    abre("$(", actual)
                    actual = None
                elif signo == "(":
                    nombre = actual if actual and actual.trozos and not actual.trozos[-1].endswith("=") else None
                    acaba()
                    abre("(")
                    grupos[-1].nombre = nombre
                elif signo == ")" and grupos[-1].abre.endswith("("):
                    cierra()
                elif signo in ("|", "|&"):
                    acaba()
                    for pieza in grupos[-1].ahora:
                        pieza.en_tuberia = True
                    grupos[-1].cadena.espera = grupos[-1].cadena.tubo = True
                    grupos[-1].antes += grupos[-1].ahora
                    grupos[-1].ahora = []
                elif not (signo == "\n" and tras_tuberia):
                    acaba()
                    grupos[-1].acabadas += grupos[-1].antes + grupos[-1].ahora
                    grupos[-1].antes, grupos[-1].ahora = [], []
                    cadena = grupos[-1].cadena
                    if signo in ("&&", "||"):
                        cadena.espera, cadena.con_o = True, cadena.con_o or signo == "||"
                    elif signo != "\n" or not cadena.espera:
                        cadena.de_fondo = signo == "&"
                        grupos[-1].cadena = _Cadena()
                tras_tuberia = signo in ("|", "|&") or signo == "\n" and tras_tuberia
            continue
        tras_tuberia = False
        if not actual or all(t in _PREVIAS for t in actual.trozos):  # aquí empieza una orden
            if trozo in _ABREN:
                acaba()
                grupos.append(_Grupo(trozo))
            elif trozo in _CIERRAN and grupos[-1].abre in _ABREN:
                cierra()
        if not actual:
            empieza(_Pieza(grupos))
        actual.trozos.append(trozo)
    acaba()
    for pieza in piezas if al_shell else []:
        pieza.al_shell = True
    return [pieza for pieza in piezas if pieza.trozos]


def _sin_una_barra(texto):
    """Lo escapado, como le llega al siguiente shell: ahí una comilla invertida que era texto ya ejecuta."""
    return re.sub(r"\\([\\`$])", r"\1", texto)


def ordenes(linea, hondura=0, al_shell=False):
    """Las órdenes simples de una línea, también las de `$(…)`, `bash -c` y un texto que se da a un shell.

    `al_shell`: si lo que escribe la línea le llega a un shell, que lo ejecuta."""
    if hondura > 4:  # tan adentro no se sigue más: se mira a ciegas, sin comillas que escondan nada
        return [_orden(pieza.trozos) for pieza in _piezas(_trozos(linea, 0), al_shell)]
    halladas = []
    lectura = _leer(linea)
    quienes = {}  # qué orden lleva cada sustitución y cada documento
    for pieza in _piezas(_palabras(lectura), al_shell):
        orden = _orden(pieza.trozos)
        orden.situar(pieza, de_la_linea=not hondura)
        halladas.append(orden)
        for trozo in pieza.trozos:
            quienes.update((marca, orden) for marca in re.findall(r"\0([sd]\d+)", trozo))
        for cruda in _ejecuta(orden):  # `eval` es este mismo shell; `bash -c`, otro
            halladas += orden.meter(_de_otro_shell(cruda, lectura, hondura), orden.programa != "eval")
        # Un `cd` de lo que llega a un shell por una tubería se queda en él, pero no se sabe qué lee cada uno.
        if pieza.al_shell:
            for cruda in _escribe(orden):
                halladas += orden.meter(_leidas(_de_otro_shell(cruda, lectura, hondura)), False)
        if pieza.al_shell or pieza.lo_lee:
            for cruda in orden.cadenas:
                halladas += orden.meter(_leidas(_de_otro_shell(cruda, lectura, hondura)), False)
            for cual in orden.documentos:
                lectura.documentos[cual].al_shell = True

    for numero, documento in enumerate(lectura.documentos):
        quien = quienes.get(f"d{numero}")
        if documento.al_shell:
            cuerpo = documento.cuerpo if documento.literal else _sin_una_barra(documento.cuerpo)
            halladas += _aparte(_leidas(ordenes(cuerpo, hondura + 1)), quien)
        if not documento.literal:  # el shell sustituye dentro del documento, lo lea quien lo lea
            halladas += _aparte(_sustituidas(_leer(documento.cuerpo, documento=True), hondura), quien)
    return halladas + _sustituidas(lectura, hondura, quienes)


def _leidas(halladas):
    for orden in halladas:
        orden.leida = True
    return halladas


class _Aparte:
    """El shell de una sustitución o de un documento, que `ordenes` da al final: empieza donde esté la orden que lo lleva."""

    def __init__(self, quien):
        self.quien = quien


def _aparte(halladas, quien):
    shell = _Aparte(quien)
    for orden in halladas:
        orden.dentro = (shell, *orden.dentro)
    return halladas


def _palabras(lectura):
    """Los trozos de una lectura. Los que se entienden enteros llevan, además, qué iba entre comillas."""
    limpio, trozos = lectura.partible, _trozos(lectura.partible, lectura.seguro)
    # Con comillas dentro de un `$(…)` o de un `${…}`, `shlex` puede emparejarlas de otra manera: solo vale lo de antes.
    dudosos = [limpio.find(f"\0s{n}\0") for n, hallada in enumerate(lectura.halladas) if re.search(r"['\"\\]", _leer(hallada).limpio)]
    dudosos += [hallado.start() for hallado in re.finditer(r"\$\{\w*[^\w}]", limpio)]
    hasta = min(dudosos, default=len(limpio)) if lectura.entero else 0
    marcado = _con_marcas(limpio[:hasta]) + (_DUDOSO + limpio[hasta:] if dudosos or not lectura.entero else "")
    marcados = _trozos(marcado, len(marcado))
    if [_MARCAS.sub("", t) for t in marcados if t != _DUDOSO] != trozos:
        marcados = [_DUDOSO]
    seguras = next((n for n, t in enumerate(marcados) if _DUDOSO in t), len(marcados))
    tilde_entre_comillas = re.search(r"['\"\\]~", limpio)
    palabras = [_Palabra(t) for t in trozos]
    for n, palabra in enumerate(palabras):
        if n < seguras:
            palabra.marcada = marcados[n]
        elif palabra.startswith("~") and tilde_entre_comillas:
            palabra.marcada = "$"  # no se sabe si es la suya
    return palabras


class _Documento:
    def __init__(self, antes, literal, marca, con_tabuladores, cuerpo=""):
        self.al_shell = bool(set(re.findall(r"[\w.-]+", antes)) & _SHELLS)  # basta con que lo nombre delante en su línea
        self.literal, self.marca, self.con_tabuladores, self.cuerpo = literal, marca, con_tabuladores, cuerpo


class _Lectura:
    """Lo que `_recorre` va encontrando en un texto."""

    def __init__(self, fuera=None):
        self.en_sustitucion = fuera is not None  # si es lo de dentro de un `$(…)`
        self.halladas = []  # lo que el shell sustituye
        self.documentos = []
        self.pendientes = []  # los que ya se han abierto y empiezan en la línea siguiente, y dónde está su marca
        self.marcas = {}  # lo que se deja en el texto limpio, por su sitio en el original
        self.sobra = fuera.sobra if fuera else []  # de dónde a dónde va lo que no son órdenes de este texto
        self.en_su_lugar = fuera.en_su_lugar if fuera else {}  # lo que se pone donde empieza algo de `sobra`
        self.de_dentro = fuera.de_dentro if fuera else []  # las comillas dobles de un `"$(…)"`: `shlex` las casaría con las de fuera
        self.hasta = 0  # hasta dónde se ha seguido sin perderse


def _de_ansi(texto):
    """Lo que vale lo de dentro de un `$'…'`."""
    def valor(hallado):
        octal, entre_llaves, hexa, corto, largo, control, otro = hallado.groups()
        if octal or hexa or entre_llaves is not None:
            return chr((int(octal, 8) if octal else int(hexa or entre_llaves or "0", 16)) & 0xFF)
        if corto or largo:
            letra = int(corto or largo, 16)
            return (chr(letra) if letra < 0x110000 else "").encode("utf-8", "replace").decode("latin-1")
        if control:
            return "\x7f" if control == "?" else chr(ord(control[0]) & 0x1F)
        return _ESCAPES.get(otro) or hallado[0].encode().decode("latin-1")

    dicho, copiado = "", 0  # en bytes, uno por letra: `\xc3\xa1` es una sola
    for hallado in _ESCAPE.finditer(texto):
        dicho += texto[copiado : hallado.start()].encode("utf-8", "replace").decode("latin-1") + valor(hallado)
        copiado = hallado.end()
    dicho += texto[copiado:].encode("utf-8", "replace").decode("latin-1")
    return dicho.partition("\0")[0].encode("latin-1", "replace").decode("utf-8", "replace")  # un nulo acaba el texto


def _entre_simples(valor, en_sustitucion):
    """Un texto entre comillas simples, para `shlex`. Lo de dentro de un `$(…)` se lee aparte: aquí basta con que no
    descoloque las comillas de fuera."""
    return "'" + (re.sub(r"['\"\\]", "", valor) if en_sustitucion else valor.replace("'", "'\\''")) + "'"


def _es_un_signo(texto, desde, hasta, valor):
    """Si es una palabra entera que, ya sin comillas, se tomaría por un separador: `cut -d $'\\t'`."""
    alrededor = (texto[desde - 1 : desde] or " ") + (texto[hasta : hasta + 1] or " ")
    signos = " \t\r\n;&|()<>"
    return bool(valor) and set(alrededor) <= set(signos) and all(letra in signos or letra.isspace() for letra in valor)


def _recorre(texto, i, fin, lectura, literal=False, aritmetica=False):
    """Desde `i` hasta pasar `fin`, apunta en `lectura` lo que el shell sustituye, los documentos, y lo que sobra: los
    documentos, los comentarios y las barras que unen dos líneas. `ValueError` si algo no se cierra.

    `literal`: dentro de comillas dobles o de un documento, donde una comilla simple y un `#` son texto.
    `aritmetica`: dentro de `((…))`, donde `<<` no abre un documento, o de una lista, `a=(…)`."""
    empieza = True  # si aquí empieza una palabra: solo entonces un `#` abre un comentario
    # Los `case` abiertos, para no tomar por el cierre el paréntesis de un patrón: qué se espera en cada uno, que es
    # «palabra», «in», «patrón» u «órdenes». `manda`: si aquí puede empezar una orden o un patrón.
    casos, manda, con_casos = [], True, fin == ")" and not aritmetica
    while i < len(texto):
        if not literal and fin != "}":
            lectura.hasta = i
        espera = casos[-1] if casos else ""
        if texto[i] == fin and espera != "patrón":
            return i + 1
        empezaba, empieza = empieza, False
        if con_casos and empezaba and texto[i] not in " \t\r\n;&|()#" and not texto.startswith("\\\n", i):
            hallada = _ENTERA.match(texto, i)
            palabra = hallada[0] if hallada else ""
            if espera == "palabra":
                casos[-1] = "in"
            elif espera == "in":
                casos[-1], manda = "patrón" if palabra == "in" else "órdenes", True
            elif manda and casos and palabra == "esac":
                casos.pop()
            elif manda and espera != "patrón" and palabra == "case":
                casos.append("palabra")
            else:
                manda = manda and espera != "patrón" and palabra in _SIGUEN
        if texto[i] == "\\":
            if texto.startswith("\n", i + 1):  # une las dos líneas, como si no estuviera
                lectura.sobra.append((i, i + 2))
                empieza = empezaba
            i += 2
        elif texto.startswith("$$", i):  # el número del proceso: `"$$(x)"` no sustituye, y en `$$'a'` son otras comillas
            i += 2
        elif texto[i] == "`":
            hallado = _INVERTIDAS.match(texto, i)
            if not hallado:
                raise ValueError("comilla invertida sin cerrar")
            dentro = _sin_una_barra(hallado[1])
            lectura.marcas[i] = f"\0s{len(lectura.halladas)}\0"
            lectura.halladas.append(dentro.replace('\\"', '"') if literal else dentro)
            suya = _leer(hallado[1])
            lectura.sobra += [(i + 1 + desde, i + 1 + hasta) for desde, hasta in suya.sobra]
            lectura.en_su_lugar |= {i + 1 + desde: _entre_simples(puesto, True) for desde, puesto in suya.en_su_lugar.items() if puesto}
            _apunta_comillas(texto, i, hallado.end(), lectura, literal)
            i = hallado.end()
        elif texto.startswith("$(", i):  # lo de dentro lo mira `ordenes`, con lo que anide: aquí, solo lo que sobra
            cierre = _recorre(texto, i + 2, ")", _Lectura(lectura), aritmetica=texto.startswith("(", i + 2))
            lectura.marcas[i] = f"\0s{len(lectura.halladas)}\0"
            lectura.halladas.append(texto[i + 2 : cierre - 1])
            _apunta_comillas(texto, i, cierre, lectura, literal)
            i = cierre
        elif texto.startswith("${", i):
            i = _recorre(texto, i + 2, "}", lectura, literal)
        elif literal:
            i += 1
        elif texto[i] == '"':
            i = _recorre(texto, i + 1, '"', lectura, True)
        elif espera == "patrón" and (texto[i] == ")" or texto[i] == "(" and manda):  # `a)` o `(a)`
            if texto[i] == ")":
                casos[-1], manda = "órdenes", True
            else:
                manda = False
            i, empieza = i + 1, True
        elif texto[i] == "(" and (fin == ")" or empezaba and texto.startswith("((", i)):
            doble = empezaba and texto.startswith("((", i)
            i = _recorre(texto, i + 1, ")", lectura, aritmetica=aritmetica or doble or i > 0 and texto[i - 1] == "=")
            empieza = True
            manda = manda or espera != "patrón"
        elif texto.startswith('$"', i):  # un texto que se traduce: como sin el dólar
            lectura.sobra.append((i, i + 1))
            i += 1
        elif hallado := _COMILLAS_SIMPLES.match(texto, i):
            if texto[i] == "$":
                valor = _de_ansi(hallado[0][2:-1])
                if not _es_un_signo(texto, *hallado.span(), valor):
                    lectura.sobra.append(hallado.span())
                    lectura.en_su_lugar[i] = _entre_simples(valor, lectura.en_sustitucion)
            i = hallado.end()
        elif texto[i] == "#" and empezaba and fin != "}":
            desde, i = i, (texto.find("\n", i) + 1 or len(texto) + 1) - 1  # hasta el salto de línea, sin él
            lectura.sobra.append((desde, i))
        elif texto[i] == "'":
            raise ValueError("comilla simple sin cerrar")
        elif texto.startswith("<<<", i):
            i += 3
        elif fin != "}" and not aritmetica and (hallado := _MARCA.match(texto, i)):
            antes = texto[:i].rsplit("\n", 1)[-1]
            marca = re.sub(r"\\(.)|['\"]", r"\1", hallado[2])
            lectura.pendientes.append((i, _Documento(antes, bool(re.search(r"[\\'\"]", hallado[2])), marca, bool(hallado[1]))))
            lectura.sobra.append(hallado.span())
            i = hallado.end()
        elif texto[i] == "\n" and fin != "}" and lectura.pendientes:
            i, empieza, manda = _pasa_documentos(texto, i + 1, lectura), True, True
        elif espera == "órdenes" and (hallado := _FIN_DE_CASO.match(texto, i)):
            casos[-1], manda, empieza, i = "patrón", True, True, hallado.end()
        else:
            empieza = texto[i] in " \t\r\n;&|()"
            if texto[i] in ";&|\n" and espera in ("", "órdenes") and texto[i - 1 : i] not in ("<", ">"):
                manda = True
            i += 1
    if fin:
        raise ValueError(f"falta {fin}")
    lectura.hasta = i
    return i


def _apunta_comillas(texto, desde, hasta, lectura, literal):
    if literal:
        lectura.de_dentro += [h.span() for h in re.compile(r'\\.|"', re.S).finditer(texto, desde, hasta) if h[0] == '"']


def _pasa_documentos(texto, i, lectura):
    """Desde `i`, donde empieza una línea, hasta después de los documentos pendientes. Uno sin cerrar no se salta: ante la
    duda, sus líneas se miran como órdenes."""
    for donde, documento in lectura.pendientes:
        marca = documento.marca
        renglon, unida = i, False
        while renglon < len(texto):
            fin = (texto.find("\n", renglon) + 1 or len(texto) + 1) - 1
            linea = texto[renglon:fin].lstrip("\t") if documento.con_tabuladores else texto[renglon:fin]
            if not unida and (linea == marca or lectura.en_sustitucion and linea.startswith(marca) and ")" in linea[len(marca) :]):
                despues = min(fin + 1, len(texto)) if linea == marca else fin - len(linea) + len(marca)  # `$(… FIN)`
                documento.cuerpo = texto[i:renglon]
                _apunta(documento, donde, lectura)
                lectura.sobra.append((i, despues))
                i = despues
                break
            unida = not documento.literal and (len(linea) - len(linea.rstrip("\\"))) % 2 == 1  # una barra al final la une
            renglon = fin + 1
    lectura.pendientes = []
    return i


def _apunta(documento, donde, lectura):
    lectura.marcas[donde] = f"<\0d{len(lectura.documentos)} "
    lectura.documentos.append(documento)


def _sin_lo_que_sobra(texto, lectura, sobra):
    """El texto con las marcas puestas y sin lo que sobra, y hasta dónde llega en él lo que se ha seguido sin perderse."""
    limpio, copiado, seguro = "", 0, None
    for desde, hasta in sorted({*sobra, *((donde, donde) for donde in (*lectura.marcas, lectura.hasta))}):
        limpio += texto[copiado:desde]
        if desde == hasta == lectura.hasta:
            seguro = len(limpio)
        if desde == hasta and desde in lectura.marcas:
            marca = lectura.marcas[desde]
            limpio += " " + marca if marca[0] == "<" and not re.search(r"\s\d$", limpio[-2:]) else marca
        if desde < hasta and desde >= copiado:
            limpio += lectura.en_su_lugar.get(desde, "")
        copiado = max(copiado, hasta)
    return limpio + texto[copiado:], seguro


def _leer(texto, documento=False):
    """La `_Lectura` de un texto entero, con `limpio`: sin documentos ni comentarios, que `shlex` emparejaría sus
    comillas, y con las líneas partidas ya unidas. `partible` es lo mismo, sin las comillas de dentro de otras: lo que se le
    da a `shlex`. Hasta `seguro`, en él, se ha seguido sin perderse."""
    lectura, entero = _Lectura(), True
    try:
        _recorre(texto, 0, None, lectura, documento)
    except (ValueError, RecursionError):  # lo de antes de perderse vale; de ahí en adelante, a ciegas
        entero = False
        lectura.sobra = [(desde, hasta) for desde, hasta in lectura.sobra if desde < lectura.hasta]
        for hallado in [] if documento else _DOCUMENTO.finditer(texto, lectura.hasta):
            antes = texto[: hallado.start()].rsplit("\n", 1)[-1]
            _apunta(_Documento(antes, bool(hallado[1]), hallado[2], False, hallado[4]), hallado.start(), lectura)
            lectura.sobra += [(hallado.start(), hallado.start(3)), (hallado.start(4), hallado.end())]
    lectura.entero = entero
    lectura.limpio, _ = _sin_lo_que_sobra(texto, lectura, lectura.sobra)
    lectura.partible, lectura.seguro = _sin_lo_que_sobra(texto, lectura, [*lectura.sobra, *(una for una in lectura.de_dentro if una[0] < lectura.hasta)])
    if not entero:  # ante la duda se mira todo, como si ninguna comilla lo hiciera texto
        sin_marcas = _ES_SUSTITUCION.sub("", re.sub(r"<\0d\d+ ", "", lectura.limpio))
        lectura.halladas += [h[1] or _sin_una_barra(h[2] or "") for h in _SUSTITUCION.finditer(sin_marcas)]
    return lectura


def _sustituidas(lectura, hondura, quienes={}):
    halladas = []
    for numero, linea in enumerate(lectura.halladas):
        quien = quienes.get(f"s{numero}")
        halladas += _aparte(ordenes(linea, hondura + 1), quien)
        if linea.startswith("("):  # `$((…))`: en la aritmética, las comillas simples no hacen texto lo de dentro
            halladas += _aparte(_sustituidas(_leer(linea, documento=True), hondura + 1), quien)
    return halladas


def _de_otro_shell(cruda, lectura, hondura):
    r"""Las órdenes de un texto que ejecuta otro shell: lo que se da a `bash -c` o a `eval`, o le llega por una tubería.
    Si dentro hay una sustitución, también se ejecuta lo que ella escriba.

    `shlex` deja sin quitar la barra de `` \` `` y la de `\$`. Entre comillas dobles se quita y entre simples se queda, y
    no se sabe cuáles eran: ante la duda, se mira de las dos maneras."""
    halladas = []
    parte = _ES_SUSTITUCION.sub("", cruda)
    for texto in dict.fromkeys((parte, re.sub(r"\\([`$])", r"\1", parte))):
        halladas += ordenes(texto, hondura + 1)
    for cual in _ES_SUSTITUCION.findall(cruda):
        halladas += ordenes(lectura.halladas[int(cual)], hondura + 1, al_shell=True)
    return halladas


def _con_formato(partes):
    """Lo que escribe `printf`, más o menos."""
    formato, valores, escrito = partes[0], partes[1:], ""
    while True:
        quedaban = len(valores)
        escrito += re.sub(r"%%|%[-+ #0-9.*]*[a-zA-Z]", lambda h: "%" if h[0] == "%%" else valores.pop(0) if valores else "", formato)
        if not valores or len(valores) == quedaban:
            return escrito


def _escribe(orden):
    """Lo que escribe una orden y se ve en ella misma. Unos `echo` entienden `\\n` y otros no: se mira de las dos maneras."""
    partes = orden.crudas[1:]
    if orden.programa == "echo":
        while partes and re.fullmatch(r"-[neE]+", partes[0]):
            partes = partes[1:]
        texto = " ".join(partes)
    elif orden.programa == "printf" and partes:
        texto = _con_formato(partes[1:] if partes[0] == "--" and partes[1:] else partes)
    else:
        return []
    return dict.fromkeys((texto, re.sub(r"\\(.)", lambda h: {"n": "\n", "t": "\t"}.get(h[1], h[1]), texto)))


def _ejecuta(orden):
    """Lo que una orden ejecuta de lo que lleva escrito."""
    if orden.programa == "eval":
        return [" ".join(orden.crudas[1:])]
    if orden.programa in _SHELLS:
        for opcion, valor in zip(orden.crudas[1:], orden.crudas[2:]):
            if re.fullmatch(r"-\w*c", opcion):
                return [valor]
    return []


def _lee_ordenes(orden):
    """Si ejecuta lo que le llega. Vale con que nombre un shell: también lo es el de `docker exec -i x bash`."""
    if orden.programa in ("source", "."):
        return len(orden.partes) < 2 or bool(_ENTRADA.fullmatch(orden.partes[1]))
    return orden.programa not in _LECTORES and any(os.path.basename(parte) in _SHELLS for parte in orden.partes)


def _opcion(previa, partes):
    """Quita de `partes` la primera opción de lo que ejecuta otra orden, con su valor, y los da: ("", …) si no lleva."""
    opcion = partes.pop(0)
    letras, largas = _DE_QUIEN_EJECUTA.get(previa, ("", {}))
    if opcion.startswith("--"):  # las largas se pueden abreviar
        nombre, igual, _ = opcion.partition("=")
        letra = next((suya for larga, suya in largas.items() if nombre != "--" and larga.startswith(nombre[2:])), "")
        pegado = len(nombre) + 1 if igual else 0
    else:  # y las cortas, juntar: `-iC /x`
        donde = next((n for n, letra in enumerate(opcion) if n and letra in letras), 0)
        letra, pegado = opcion[donde] if donde else "", donde + 1 if donde + 1 < len(opcion) else 0
    if pegado or not letra or letra in _SOLO_PEGADO.get(previa, ""):
        return letra, _cola(opcion, pegado or len(opcion))
    return letra, partes.pop(0) if partes else ""


def _sin_marcas(cruda):
    """Una palabra, o un trozo de ella, como está escrita."""
    return _ES_SUSTITUCION.sub("", cruda).replace(_LLEGA, "")


def _con_lo_que_llega(palabra, hueco):
    """Una palabra de la orden que ejecuta `xargs -I hueco`, con `_LLEGA` donde irá lo que le llegue."""
    puesta = re.sub(rf"\0[sd]\d+\0?|{re.escape(hueco)}", lambda h: h[0] if h[0][0] == "\0" else _LLEGA + h[0], palabra)
    return palabra if puesta == palabra else puesta


def _orden(trozos):
    partes, salidas, cadenas, documentos, pendiente = [], [], [], [], None
    for trozo in trozos:
        if pendiente is not None:
            if ">" in pendiente:
                salidas.append(_sin_marcas(trozo))
            elif pendiente == "<<<":
                cadenas.append(trozo)
            elif hallado := _ES_DOCUMENTO.fullmatch(trozo):
                documentos.append(int(hallado[1]))
            pendiente = None
        elif trozo and set(trozo) <= set("<>&|") and set(trozo) & set("<>"):
            pendiente = trozo
        else:
            partes.append(trozo)
    asignaciones, sueltas, ajena, en_otra, limpia, anade = [], len(partes), False, [], False, False
    while partes:
        if _ASIGNACION.match(partes[0]):
            asignaciones.append(partes.pop(0))
        elif (previa := os.path.basename(partes[0])) in _PREVIAS or previa in _DE_QUIEN_EJECUTA:
            partes.pop(0)
            ajena = ajena or previa not in _DE_ESTE_SHELL
            limpia = limpia or previa == "sudo"
            suya, hueco = [], None
            while partes and partes[0].startswith("-"):
                letra, valor = _opcion(previa, partes)
                limpia = limpia or previa == "env" and letra not in ("C", "S")
                if letra and letra == _CAMBIA_DE_CARPETA.get(previa):
                    suya = [valor]  # si se repite, vale la última
                elif valor and letra == _ESCRIBE_EN.get(previa):
                    salidas.append(_sin_marcas(valor))
                elif previa == "xargs" and letra in ("I", "i"):
                    hueco = valor or "{}"
                elif previa == "xargs" and (letra in ("L", "l") or letra == "n" and valor != "1"):  # quita el `-I` de antes
                    hueco = None
                elif letra == "S":  # `env -S 'git push'`: sus palabras son las que siguen
                    try:
                        partes[:0] = shlex.split(valor)
                    except ValueError:
                        partes[:0] = valor.split()
            en_otra += suya
            if previa == "xargs":  # la orden no la cambia: solo lo que va detrás
                anade = anade or not hueco
                if hueco:
                    partes[1:] = [_con_lo_que_llega(parte, hueco) for parte in partes[1:]]
            if partes and previa in _DELANTE and re.fullmatch(_DELANTE[previa], partes[0], re.S):
                partes.pop(0)
            if previa == "flock" and partes and partes[0] in ("-c", "--command"):  # se la da a un shell
                partes[:1] = ["sh", "-c"]
        else:
            break
    orden = Orden([_sin_marcas(p) for p in partes], [_sin_marcas(a) for a in asignaciones], salidas)
    orden.anade = anade
    orden.crudas, orden.cadenas, orden.documentos = partes, cadenas, documentos
    orden.ajena = ajena  # si la ejecuta otro programa: un `cd` suyo no mueve a este shell
    orden.en_otra = en_otra  # a qué carpetas la lleva, una tras otra, quien la ejecuta: `env -C`
    orden.asigna = asignaciones if len(asignaciones) == sueltas else []  # solas; delante de una orden, valen para ella
    orden.asignadas = asignaciones
    orden.limpia = limpia  # si quien la ejecuta puede quitarle variables: `env -i`, `sudo`
    return orden


_COPIAN = {"cp", "mv", "install", "ln", "rsync"}


def copias(orden):
    """Lo que copia, mueve o enlaza una orden: (origen, dónde queda, si lleva carpetas enteras).

    «Dónde queda» es el destino tal cual y, por si es una carpeta, el destino con el nombre del origen detrás."""
    if orden.programa not in _COPIAN:
        return []
    destino, sin_carpeta, sueltas, partes = None, False, [], orden.partes[1:]
    while partes:
        parte = partes.pop(0)
        if parte == "--":
            sueltas += partes
            break
        if parte.startswith("--target-directory="):
            destino = parte.partition("=")[2]
        elif orden.programa != "rsync" and (parte == "--target-directory" or re.fullmatch(r"-[a-zA-Z]*t", parte)):
            destino = partes.pop(0) if partes else None
        elif orden.programa != "rsync" and re.match(r"-t.", parte):
            destino = parte[2:]
        elif parte.startswith("-"):
            sin_carpeta |= parte == "--no-target-directory" or bool(re.fullmatch(r"-[a-zA-Z]*T[a-zA-Z]*", parte))
        else:
            sueltas.append(parte)
    if destino is None:
        if not sueltas:
            return []
        destino = sueltas.pop()
    enteras = orden.programa in ("mv", "rsync") or any(re.match(r"-\w*[rRa]|--(recursive|archive)$", p) for p in orden.partes[1:])
    halladas = [("", destino, False)]
    for origen in sueltas:
        # `cp -r x/. y`, `cp -rT x y` y `rsync -a x/ y` vuelcan lo de dentro, sin el nombre de la carpeta.
        vuelca = sin_carpeta or re.search(r"(^|/)\.$", origen) or orden.programa == "rsync" and origen.endswith("/")
        nombre = os.path.basename(origen.rstrip("/"))
        halladas.append((origen, destino if vuelca else os.path.join(destino, nombre), enteras))
    return halladas


def escritos(orden):
    """Los ficheros en los que escribe una orden, hasta donde se ve por su forma."""
    rutas = list(orden.salidas)
    sueltas = [p for p in orden.partes[1:] if not p.startswith("-")]
    if orden.programa == "tee":
        rutas += sueltas
    elif orden.programa in ("sed", "perl") and any(re.match(r"-\w*i|--in-place", p) for p in orden.partes[1:]):
        rutas += sueltas
    return [*rutas, *(donde for _, donde, _ in copias(orden))]


def _arrasa(orden):
    """Lo que una orden quita o cambia con todo lo que lleve dentro, y con qué nombres si busca: (rutas, patrones)."""
    sueltas = [p for p in orden.partes[1:] if not p.startswith("-")]
    if orden.programa in ("rm", "rmdir", "unlink", "shred"):
        return sueltas, []
    if orden.programa == "mv":
        return [origen for origen, _, _ in copias(orden) if origen], []
    if orden.programa in ("chmod", "chown", "chgrp") and any(re.match(r"-\w*R|--recursive$", p) for p in orden.partes):
        return sueltas[1:], []
    if orden.programa == "rsync" and any(p.startswith("--del") for p in orden.partes):
        return sueltas[-1:], []
    if _busca_y_cambia(orden):
        partes = orden.partes[1:]
        fin = next((i for i, p in enumerate(partes) if p.startswith("-") and p not in ("-H", "-L", "-P") or p in ("(", "!")), len(partes))
        nombres = [
            (partes[i], partes[i + 1]) for i in range(fin, len(partes) - 1)
            if partes[i] in ("-name", "-iname", "-path", "-ipath", "-wholename") and partes[i - 1] not in ("!", "-not")
        ]
        return [p for p in partes[:fin] if not p.startswith("-")] or ["."], nombres
    return [], []


def _busca_y_cambia(orden):
    """Un `find` que borra, o que ejecuta algo que no sea solo leer."""
    if orden.programa != "find":
        return False
    if "-delete" in orden.partes:
        return True
    return any(
        os.path.basename(programa) not in _LECTORES
        for opcion, programa in zip(orden.partes, orden.partes[1:]) if opcion in ("-exec", "-execdir", "-ok", "-okdir")
    )


def _lo_encuentra(nombres, desde, control):
    """Si un `find` que empieza en `desde` llega a un control, por su nombre o por el de una carpeta que lo lleva dentro."""
    if not nombres:
        return True
    while True:
        for opcion, patron in nombres:
            en_ruta = "path" in opcion or opcion == "-wholename"
            patron = patron.removeprefix("./") if en_ruta else patron
            mirado = os.path.relpath(control, desde) if en_ruta and not patron.startswith("/") else control if en_ruta else os.path.basename(control)
            if fnmatch.fnmatch(mirado.lower(), patron.lower()):
                return True
        if len(control) <= len(desde):
            return False
        control = os.path.dirname(control)


# ---------------------------------------------------------------- en qué carpeta va cada orden

class _Estado:
    """Dónde puede estar un shell. `luego`: las que se suman al acabar la cadena, si el `cd` pudo no hacerse."""

    def __init__(self, ahora):
        self.ahora, self.luego, self.cadena = ahora, (), None


def con_carpetas(linea, carpeta):
    """Cada orden de una línea y las carpetas en las que puede ir, sin contar su `git -C`. None es una que no se sabe.

    Solo se sabe la que se ve en la propia línea y ya existe. Un `cd` que puede no hacerse deja también la de antes."""
    halladas = ordenes(linea)
    mueven = [orden for orden in halladas if orden.programa in _MUEVEN]
    con_vuelta = {bucle for orden in mueven for bucle in orden.bucles}  # la vuelta siguiente empieza donde acabó esta
    # Una función se define en un sitio y va en otro; con CDPATH, `cd x` no es `./x`.
    perdida = bool(mueven) and ("CDPATH" in linea or any(o.define or o.programa == "function" for o in halladas))
    # Si a un shell lo lleva otro a otra carpeta o a otro repo, no se sabe si es él quien lee lo que llega por su entrada.
    lejos = any(_lee_ordenes(orden) and (orden.en_otra or any(a.startswith("GIT_DIR=") for a in orden.asignadas)) for orden in halladas)
    valores = _Valores(linea, halladas)
    git_dir, *de_gh = (_Exportada(nombre, valores.linea, halladas) for nombre in ("GIT_DIR", "GH_REPO", "GH_HOST"))
    estados, vistas = {(): _Estado((_si_existe(carpeta),))}, []
    for orden in halladas:
        desde = _estado_de(orden, estados, vistas)
        if perdida or con_vuelta.intersection(orden.rodean) or lejos and orden.leida:
            desde = (None,)
        vistas = _juntas(vistas, desde)
        orden.desde, orden.valores = desde, valores.para(orden)
        orden.git_dir = git_dir.para(orden)
        orden.de_gh = {una.nombre: valor for una in de_gh if (valor := una.para(orden)) != ""}
        orden.aqui = desde
        for cruda in orden.en_otra:
            adonde = _lo_que_vale(cruda, orden.valores)
            orden.aqui = tuple(dict.fromkeys(_si_existe(_desde(una, adonde)) for una in orden.aqui))
        yield orden, orden.aqui
        valores.apunta(orden)
        if orden.programa in _MUEVEN:
            nuevas = tuple(dict.fromkeys(_adonde(orden, una) for una in desde))
            vistas = _juntas(vistas, nuevas)
            estado = estados.setdefault(orden.dentro, _Estado(desde))
            if orden.a_la_vez:
                estado.ahora = _juntas(desde, nuevas)
            else:
                if not orden.cierta:
                    estado.luego, estado.cadena = _juntas(estado.luego, desde), orden.cadena
                estado.ahora = nuevas


def _juntas(unas, otras):
    juntas = tuple(dict.fromkeys((*unas, *otras)))
    return juntas if len(juntas) <= 16 else (*juntas[:16], None)


def _estado_de(orden, estados, vistas):
    """Las carpetas en las que puede estar su shell al llegar a ella: si es nuevo, las de quien lo abre."""
    sin_quien = False  # si no se ha visto quién lo abre: entonces, todas las de la línea
    for n in range(len(orden.dentro), -1, -1):
        shell = orden.dentro[:n]
        if shell in estados and sin_quien:
            return vistas
        if shell in estados:
            estado = estados[shell]
            if estado.cadena not in orden.rodean:
                estado.ahora, estado.luego, estado.cadena = _juntas(estado.ahora, estado.luego), (), None
            return estado.ahora
        if isinstance(shell[-1], Orden) and shell[-1].en_otra:
            return shell[-1].aqui
        if isinstance(shell[-1], _Aparte):
            if shell[-1].quien:
                return shell[-1].quien.desde
            sin_quien = True


def _adonde(orden, desde):
    """La carpeta a la que lleva un `cd` o un `pushd`, o None. El shell resuelve los `..` sin mirar los enlaces."""
    crudas = orden.crudas[1:]
    while crudas and crudas[0] in (("-L", "--") if orden.programa == "cd" else ("--",)):
        crudas = crudas[1:]
    if orden.programa == "popd" or len(crudas) > 1 or not crudas and orden.programa == "pushd" or crudas and re.match("[-+]", crudas[0]):
        return None
    ruta = _desde(desde, _lo_que_vale(crudas[0], orden.valores) if crudas else orden.valores.get("~"))
    return _si_existe(ruta and os.path.normpath(ruta))


def _asignada(cruda, valores):
    """(nombre, valor) de `S=/x`; el valor es None si no se sabe, y los dos si no pone una variable, como `S+=x`."""
    hallada = re.fullmatch(r"([A-Za-z_]\w*)=(.*)", getattr(cruda, "marcada", cruda), re.S)
    if not hallada:
        return None, None
    palabra = _Palabra(hallada[2])
    if hasattr(cruda, "marcada"):
        palabra.marcada = hallada[2]
    return hallada[1], _lo_que_vale(palabra, valores)


def _nombrada(nombre, linea):
    """Cuántas veces nombra una línea a una variable, sin contar las que la usan. `printf -vR` la cambia; `gh -R`, no."""
    return len(re.findall(rf"(?:(?<![\w-])|-\w+?){nombre}\b", linea)) - len(re.findall(rf"\${nombre}\b|\$\{{{nombre}\}}", linea))


class _Exportada:
    """Lo que vale una variable del entorno para cada orden de una línea, si es la línea quien se la pone."""

    def __init__(self, nombre, linea, halladas):
        self.nombre, self.turno = nombre, {orden: n for n, orden in enumerate(halladas)}
        self.cambios = [(orden, *cambio) for orden in halladas for cambio in self._cambios(orden)]
        delante = [orden for orden in halladas if not orden.asigna for cruda in orden.asignadas if self._es(cruda)]
        # Si está exportada antes de que la línea diga nada: con `set -a`, lo que se ponga puede quedarlo.
        self.de_antes = None if any(o.programa == "set" and re.search(r" -\w*a|allexport", o.texto) for o in halladas) else False
        if self.de_antes is False and not any(sale for _, _, sale in self.cambios):
            self.cambios = []  # sin exportarla, ninguna otra la ve
        # Si algo más la nombra o puede cambiarla, no se sabe.
        self.perdida = _nombrada(nombre, linea) != len(self.cambios) + len(delante) or any(o.define or o.programa in _CAMBIAN_SIN_VERSE for o in halladas)
        self.de_un_shell = any(_lee_ordenes(orden) for orden in delante)

    def _es(self, cruda):
        return re.match(rf"{self.nombre}(\+?=|$)", cruda)

    def _cambios(self, orden):
        """Lo que le hace una orden: (lo que le da, o None si nada, y si la exporta, o None si la deja como estaba)."""
        for cruda in orden.asigna:
            if self._es(cruda):
                yield cruda, None
        if orden.programa not in _EXPORTAN | {"unset"}:
            return
        crudas, letras = orden.crudas[1:], ""
        while crudas and re.match("[-+]", crudas[0]):
            letras, crudas = letras + crudas[0], crudas[1:]
        for cruda in filter(self._es, crudas):
            dada = "" if orden.programa == "unset" else cruda if "=" in cruda else None
            yield dada, _EXPORTA.get(orden.programa + letras.replace("--", ""), "?")

    def para(self, orden):
        """Su valor: "" si la línea no le deja ninguno, y None si no se sabe."""
        valor, sale = self._al_llegar(orden, con_lo_suyo=True)
        return "" if valor == "" or sale is False else valor if sale else None

    def _al_llegar(self, orden, con_lo_suyo=False):
        """(valor, si está exportada) en el shell de una orden cuando le toca, de fuera adentro; None es que no se sabe."""
        dentro, estado, desde = orden.dentro, ("", self.de_antes), 0
        for n, shell in enumerate(dentro):
            if isinstance(shell, _Aparte):  # empieza como estuviera quien lo lleva
                desde = n + 1
                estado = self._al_llegar(shell.quien) if shell.quien else (None, None) if self.cambios else estado
        for n in range(desde, len(dentro) + 1):
            suyos = [cambio for cambio in self.cambios if cambio[0].dentro == dentro[:n]]
            # Si la cambia algo que no se ve, o se cambió en la vuelta de antes.
            if any(self.perdida or self.turno[otra] >= self.turno[orden] and set(otra.bucles) & set(orden.rodean) for otra, _, _ in suyos):
                estado = None, None
            for otra, cruda, sale in suyos if not self.perdida else ():
                if self.turno[otra] < self.turno[orden]:
                    estado = self._tras(estado, otra, cruda, sale, orden)
            quien = dentro[n] if n < len(dentro) else orden if con_lo_suyo else None
            if isinstance(quien, Orden):
                if quien.limpia and estado[0] != "" or quien.leida and self.de_un_shell:
                    estado = None, None
                for cruda in quien.asignadas:
                    if self._es(cruda):
                        estado = _asignada(cruda, quien.valores)[1], True
        return estado

    def _tras(self, estado, otra, cruda, sale, orden):
        """Cómo queda tras un cambio, visto desde una orden que va después."""
        if sale == "?" or otra.a_la_vez or not (otra.cierta or otra.cadena in orden.rodean):
            return None, None
        valor = estado[0] if cruda is None else cruda and _asignada(cruda, otra.valores)[1]
        return valor, estado[1] if sale is None else sale


class _Valores:
    """Las variables que se sabe lo que valen: las que se ponen una sola vez en la línea, a la vista, y nada más las nombra."""

    def __init__(self, linea, halladas):
        lectura = _leer(linea)
        if lectura.entero:  # lo que solo es texto de un documento no cambia nada, aunque nombre la variable
            linea = "\n".join((lectura.limpio, *(documento.cuerpo for documento in lectura.documentos if not documento.literal)))
        self.linea, self.puestos = linea, {}
        self.fijos = {} if re.search(r"\bHOME\+?=|\bunset\b.*\bHOME\b", linea) else dict.fromkeys(("~", "HOME"), os.path.expanduser("~"))
        parte_distinto = bool(re.search(r"\bIFS\b", linea))  # `$S`, sin comillas, puede partirse por otro sitio
        if parte_distinto:
            self.fijos.pop("HOME", None)
        self.ninguno = parte_distinto or any(orden.programa in _CAMBIAN_VALORES for orden in halladas)

    def para(self, orden):
        if not orden.de_la_linea:  # las de un texto que ejecuta otro shell las cambia antes el de fuera
            return self.fijos
        return self.fijos | {n: valor for n, (valor, cadena) in self.puestos.items() if cadena is None or cadena in orden.rodean}

    def apunta(self, orden):
        if self.ninguno or not orden.de_la_linea or orden.dentro or orden.a_la_vez:
            return
        for cruda in orden.asigna:
            nombre, valor = _asignada(cruda, self.para(orden))
            if valor and _nombrada(nombre, self.linea) == 1 and not re.search(r"[\s*?\[]", valor):  # sin comillas, se partiría
                self.puestos[nombre] = valor, None if orden.cierta else orden.cadena


# ---------------------------------------------------------------- comprobaciones que no caben en un patrón

_REGENERABLES = {"node_modules", "__pycache__", "target", "dist", "build", ".pytest_cache", ".angular", ".venv", "venv"}


def _ejecutar(orden, carpeta):
    return subprocess.run(orden, cwd=carpeta, capture_output=True, text=True, errors="replace", timeout=ESPERA, stdin=subprocess.DEVNULL)


def worktree_con_ignorados(orden, carpeta):
    """`git worktree remove` borra sin avisar lo que git ignora; lo que se vuelve a generar no cuenta."""
    base = orden.carpeta(carpeta)
    for sabida in (s for p, s in zip(orden.partes[3:], orden.sabidas()[len(orden.globales) + 2 :]) if not p.startswith("-")):
        ruta = _desde(base, sabida)
        if ruta is None:
            raise SinSaber("carpeta")
        if not os.path.isdir(ruta):
            continue
        estado = _ejecutar(["git", "-C", ruta, "status", "--ignored", "--porcelain", "-z"], ruta)
        if estado.returncode != 0:
            return True
        for linea in estado.stdout.split("\0"):
            partes = linea[3:].rstrip("/").split("/")
            if linea.startswith("!!") and not set(partes) & _REGENERABLES and not linea.endswith(".pyc"):
                return True
    if orden.anade:
        raise SinSaber("carpeta")
    return False


def npx_sin_dependencia(orden, carpeta):
    """Si lo que pide `npx` no está instalado en el proyecto ni en su `package.json`."""
    pedidos = [p for p in orden.partes[1:] if not p.startswith("-") and p != "exec"]
    if not pedidos:
        return False
    if carpeta is None:
        raise SinSaber("carpeta")
    nombre = re.sub(r"(?<=.)@.*", "", pedidos[0])
    aqui = Path(carpeta).resolve()
    for lugar in (aqui, *aqui.parents):
        if (lugar / "node_modules" / ".bin" / nombre).exists():
            return False
        try:
            datos = json.loads((lugar / "package.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if any(nombre in (datos.get(clave) or {}) for clave in ("dependencies", "devDependencies")):
            return False
    return True


def rama_ya_fusionada(orden, carpeta):
    """Si se sube a la rama de una PR que ya se fusionó. Sin GitHub no hay PR; si `gh` no contesta, no se sabe."""
    base = orden.repo(carpeta)
    if base is None:
        raise SinSaber("carpeta")
    rama = _ejecutar(["git", "branch", "--show-current"], base).stdout.strip()

    def ejecutar(que):
        hecho = _ejecutar(que, base)
        return hecho.returncode, hecho.stdout, hecho.stderr

    try:
        if not rama or remoto_de_github(ejecutar) is None:
            return False
    except VariosEnGitHub:
        pass  # `gh` busca la PR en el que usaría él
    except RemotoDesconocido:
        return True
    estado = _ejecutar(["gh", "pr", "view", rama, "--json", "state", "--jq", ".state"], base)
    if estado.returncode != 0:
        return "no pull requests found" not in estado.stderr
    return estado.stdout.strip() == "MERGED"


COMPROBACIONES = {f.__name__: f for f in (worktree_con_ignorados, npx_sin_dependencia, rama_ya_fusionada)}


# ---------------------------------------------------------------- las reglas

class Regla:
    def __init__(self, skill, datos):
        if not isinstance(datos, dict) or set(datos) - CLAVES:
            raise ReglaRota(f"clave desconocida {sorted(set(datos) - CLAVES) if isinstance(datos, dict) else datos!r}")
        self.skill, self.id = skill, datos.get("id")
        if not (isinstance(self.id, str) and re.fullmatch(r"[a-z0-9-]+", self.id)):
            raise ReglaRota(f"id no válido: {self.id!r}")
        self.tipo, self.motivo = datos.get("tipo"), datos.get("motivo")
        if self.tipo not in ("orden", "contenido"):
            raise ReglaRota(f"{self.id}: el tipo es «orden» o «contenido»")
        if not (isinstance(self.motivo, str) and self.motivo):
            raise ReglaRota(f"{self.id}: falta el motivo")
        try:
            self.patron = re.compile(datos["patron"])
        except (KeyError, TypeError, re.error) as error:
            raise ReglaRota(f"{self.id}: patrón no válido ({error})") from error
        self.comprobacion = datos.get("comprobacion")
        if self.comprobacion is not None and (self.tipo != "orden" or self.comprobacion not in COMPROBACIONES):
            raise ReglaRota(f"{self.id}: comprobación desconocida {self.comprobacion!r}")
        self.ficheros = _textos(datos.get("ficheros", []), f"{self.id}: ficheros")
        if (self.tipo == "contenido") != bool(self.ficheros):
            raise ReglaRota(f"{self.id}: «ficheros» va en las de contenido, y solo en ellas")
        salta, no_salta = (_textos(datos.get(c, []), f"{self.id}: {c}") for c in ("salta", "no_salta"))
        self.salta, self.no_salta = salta, no_salta
        if not salta or not no_salta:
            raise ReglaRota(f"{self.id}: necesita un caso en «salta» y otro en «no_salta»")
        for caso in salta:
            if not self.casa(caso):
                raise ReglaRota(f"{self.id}: tendría que saltar con «{caso}»")
        for caso in no_salta:
            if self.casa(caso):
                raise ReglaRota(f"{self.id}: no tendría que saltar con «{caso}»")

    def casa(self, texto):
        """Si el patrón casa. La comprobación, si la hay, va aparte: necesita un proyecto de verdad."""
        if self.tipo == "orden":
            return any(self.patron.search(orden.texto) for orden in ordenes(texto))
        return any(self.patron.search(linea) for linea in texto.splitlines())


def _textos(valor, donde):
    if not isinstance(valor, list) or not all(isinstance(v, str) and v for v in valor):
        raise ReglaRota(f"{donde}: tiene que ser una lista de textos")
    return valor


class Reglas:
    def __init__(self, lecturas, reglas):
        self.lecturas = lecturas  # skill → patrones de fichero
        self.de_orden = [r for r in reglas if r.tipo == "orden"]
        self.de_contenido = [r for r in reglas if r.tipo == "contenido"]

    def ids(self):
        """Todas las que se pueden apagar. Los dos puntos evitan que una lectura se llame como una regla."""
        return [*(DE_LECTURA + skill for skill in self.lecturas), *(r.id for r in (*self.de_orden, *self.de_contenido))]

    def sin(self, apagadas):
        return Reglas(
            {skill: patrones for skill, patrones in self.lecturas.items() if DE_LECTURA + skill not in apagadas},
            [r for r in (*self.de_orden, *self.de_contenido) if r.id not in apagadas],
        )


DE_LECTURA = "lectura:"


def cargar(skills):
    """Las reglas de todas las skills. Una mal escrita las para todas: se arregla, no se ignora."""
    lecturas, reglas, vistos = {}, [], set()
    if not Path(skills).is_dir():
        raise ReglaRota(f"{skills}: no existe")
    for ruta in sorted(Path(skills).glob("*/reglas.json")):
        skill = ruta.parent.name
        try:
            datos = json.loads(ruta.read_text(encoding="utf-8"))
            if not isinstance(datos, dict) or set(datos) - {"lectura", "reglas"} or not isinstance(datos.get("reglas", []), list):
                raise ReglaRota("solo admite «lectura» y «reglas»")
            if datos.get("lectura"):
                lecturas[skill] = _textos(datos["lectura"], "lectura")
            for cruda in datos.get("reglas", []):
                regla = Regla(skill, cruda)
                if regla.id in vistos:
                    raise ReglaRota(f"{regla.id}: ese id ya lo usa otra regla")
                vistos.add(regla.id)
                reglas.append(regla)
        except (OSError, ValueError, ReglaRota) as error:
            raise ReglaRota(f"{ruta}: {error}") from error
    return Reglas(lecturas, reglas)


def es_de(fichero, patrones):
    """`*.java` mira el nombre; un patrón con «/», el final de la ruta."""
    fichero = str(fichero).replace(os.sep, "/")
    return any(
        fnmatch.fnmatchcase(fichero, p) or fnmatch.fnmatchcase(fichero, f"*/{p}") if "/" in p
        else fnmatch.fnmatchcase(fichero.rsplit("/", 1)[-1], p)
        for p in patrones
    )


# ---------------------------------------------------------------- lo que se recuerda

class Memoria:
    """Qué skills ha leído cada sesión y qué excepciones ha dado la persona."""

    def __init__(self, carpeta):
        self.leidas, self.permisos = Path(carpeta) / "leidas", Path(carpeta) / "permisos"

    def _de(self, sesion):
        return self.leidas / hashlib.sha256(str(sesion).encode()).hexdigest()[:32]

    def apuntar(self, sesion, quien, skill):
        self.leidas.mkdir(parents=True, exist_ok=True)
        with open(self._de(sesion), "a", encoding="utf-8") as fichero:
            fichero.write(json.dumps([quien, skill]) + "\n")

    def olvidar(self, sesion):
        """Al compactar, la conversación principal pierde lo que leyó: vuelve a empezar."""
        self._de(sesion).unlink(missing_ok=True)

    def leida(self, sesion, quien, skill):
        try:
            lineas = self._de(sesion).read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return False
        return [quien, skill] in [json.loads(linea) for linea in lineas]

    def limpiar(self, ahora):
        for fichero in self.leidas.glob("*") if self.leidas.is_dir() else ():
            if ahora - fichero.stat().st_mtime > CADUCIDAD:
                fichero.unlink(missing_ok=True)

    def permitir(self, regla):
        self.permisos.mkdir(parents=True, exist_ok=True)
        for donde in ("claude", "git"):
            (self.permisos / f"{regla}.{donde}").touch()

    def gastar(self, regla, donde):
        """Si había una excepción sin usar. Se gasta al mirarla."""
        try:
            (self.permisos / f"{regla}.{donde}").unlink()
        except FileNotFoundError:
            return False
        return True


# Como `boveda._escribir` y `boveda.en_exclusiva`, que aquí no se pueden importar.

def _escribir(ruta, texto):
    """Cambia el fichero entero de una vez. El temporal es de cada escritura: compartido, dos a la vez lo mezclan."""
    temporal = ruta.with_name(f".{ruta.name}.{os.urandom(8).hex()}.tmp")
    try:
        temporal.write_text(texto, encoding="utf-8")
        os.replace(temporal, ruta)
    except BaseException:
        temporal.unlink(missing_ok=True)
        raise


@contextmanager
def _en_exclusiva(carpeta):
    """El turno para leer un fichero de esa carpeta y reescribirlo, entre hilos y entre procesos (el panel y la terminal).

    Sin él, el segundo escribe encima de lo que leyó antes y deshace, sin error, el cambio del primero. No se puede pedir
    otra vez desde dentro: se esperaría a sí mismo."""
    carpeta.mkdir(parents=True, exist_ok=True)
    abierta = os.open(carpeta, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(abierta, fcntl.LOCK_EX)
        yield
    finally:
        os.close(abierta)


class Apagadas:
    """Las reglas que la persona ha apagado en un proyecto. Las demás, también las que lleguen, se aplican.

    El proyecto es su repo, el mismo en todos sus worktrees. Si no se sabe cuál es, no hay ninguna apagada."""

    def __init__(self, propia, carpeta):
        self.base, self.fichero = Path(propia) / "apagadas", None
        repo = _repo_comun(carpeta) if carpeta else None
        if repo:
            self.fichero = _su_fichero(self.base, repo)
        self.repo = repo

    @classmethod
    def ids_en(cls, propia, carpeta):
        """Lo que pregunta el guardián en cada acción: sin nada apagado en ningún sitio, no llama a git."""
        return cls(propia, carpeta).leer() if (Path(propia) / "apagadas").is_dir() else set()

    def leer(self):
        if self.fichero is None:
            return set()
        try:
            return set(_textos(json.loads(self.fichero.read_text(encoding="utf-8"))["reglas"], str(self.fichero)))
        except FileNotFoundError:
            return set()

    def poner(self, regla, puesta, existentes):
        """Enciende o apaga una sobre lo que haya ahora en el disco. Las que ya no existen dejan de constar."""
        with _en_exclusiva(self.base):
            apagadas = self.leer() & set(existentes)
            self._guardar(apagadas - {regla} if puesta else apagadas | {regla})

    def guardar(self, ids):
        """La lista entera, sin mirar la que había. Para cambiar una, `poner`."""
        with _en_exclusiva(self.base):
            self._guardar(ids)

    def _guardar(self, ids):
        _escribir(self.fichero, json.dumps({"repo": self.repo, "reglas": sorted(ids)}, ensure_ascii=False, indent=2))


def _su_fichero(base, repo):
    """El de un repo de este equipo, por su carpeta de git."""
    return base / f"{hashlib.sha256(repo.encode()).hexdigest()[:32]}.json"


def _repo_comun(carpeta):
    if not os.path.isdir(carpeta):
        return None
    dicho = _ejecutar(["git", "rev-parse", "--git-common-dir"], carpeta)
    return os.path.realpath(os.path.join(carpeta, dicho.stdout.strip())) if dicho.returncode == 0 else None


# ---------------------------------------------------------------- la puerta local de fusión

PUERTA = "hook.managents-puerta"  # su sección en la configuración de git del proyecto
DE_LA_PUERTA = ("puerta-fusion", "puerta-subida")  # para dar excepciones, como a una regla
_BUENAS = {"SUCCESS", "NEUTRAL", "SKIPPED"}
_GITHUB = re.compile(r"(?:.*\.)?github\.com[^.]*")  # con lo que lleve detrás un alias de SSH: `github.com-trabajo`
# Los que consta que no son de GitHub, sin preguntarles.
_OTROS = re.compile(r"(?:.*\.)?(?:gitlab\.com|bitbucket\.org|codeberg\.org|gitea\.com|sr\.ht|dev\.azure\.com|visualstudio\.com|launchpad\.net|sourceforge\.net)")
# Opciones de `gh pr merge` y de `gh api` que llevan un valor detrás.
_CON_VALOR = {
    "-A", "--author-email", "-b", "--body", "-F", "--body-file", "-t", "--subject", "--match-head-commit", "-R", "--repo",
    "-X", "--method", "-f", "--raw-field", "--field", "-H", "--header", "--input", "-q", "--jq", "--template", "--cache", "--hostname", "-p", "--preview",
}
# Las de `gh repo edit`, `rename`, `archive` y `delete`, donde `-h` y `--template` no son lo mismo.
_CON_VALOR_DE_REPO = {
    "-R", "--repo", "-d", "--description", "-h", "--homepage", "--add-topic", "--remove-topic", "--default-branch", "--visibility", "--squash-merge-commit-message",
}
_DE_CAMPO = {"-f", "-F", "--field", "--raw-field"}
# Los campos de `PATCH repos/dueño/repo` que solo cambia la persona. Con otro nombre, el guardián ya no reconocería el repo.
_DEL_REPO = {"default_branch", "private", "visibility", "archived", "name"}
# Lo que cuelga directamente del repo y se quita con DELETE, según la descripción de la API REST de GitHub.
_SE_QUITAN = {
    "automated-security-fixes", "immutable-releases", "import", "interaction-limits", "pages", "private-vulnerability-reporting", "subscription", "vulnerability-alerts",
}
_SIN_SABER = "\0"  # detrás de una palabra de `gh` de la que no se sabe lo que vale
# El primer grupo es la protección; el segundo, el repo mismo. `updateRepository` no cambia ni la visibilidad ni la rama principal: solo el nombre.
_MUTACIONES = re.compile(r"mergePullRequest|mergeBranch|enablePullRequestAutoMerge|createCommitOnBranch|updateRefs?\b|(?:create|update|delete)(BranchProtectionRule|RepositoryRuleset)\b|((?:un)?archiveRepository|updateRepository)\b")
# Un trozo de la ruta de `gh api` que pone una variable u otra orden. Si no se ve dónde acaba, llega hasta el final.
_HUECO = re.compile(r"\$\((?:[^()]|\([^()]*\))*\)|\$\(.*|`[^`]*`?|\$(?:\{[^}]*\}|\w+|[^\w/?])?", re.S)
# Lo que cuelga de la protección de una rama en la API de GitHub, y con qué métodos se cambia. Leerla es siempre GET.
_DE_LA_PROTECCION = (
    ("PUT DELETE", ""), ("POST DELETE", "/enforce_admins"), ("PATCH DELETE", "/required_pull_request_reviews"), ("POST DELETE", "/required_signatures"),
    ("PATCH DELETE", "/required_status_checks"), ("POST PUT DELETE", "/required_status_checks/contexts"), ("DELETE", "/restrictions"),
    *(("POST PUT DELETE", f"/restrictions/{quienes}") for quienes in ("apps", "teams", "users")),
)
# Lo que por la API fusiona, mueve la rama principal, le cambia el nombre, cambia lo que la protege o pasa el repo a otro dueño: con qué
# métodos, y un ejemplo de su ruta dentro del repo.
_VIAS = (
    ("PUT", "pulls/7/merge"), ("POST", "merges"), ("POST", "merge-upstream"), ("PUT DELETE", "contents/x"), ("PATCH DELETE", "git/refs/heads/{principal}"),
    ("POST", "transfer"), ("POST", "branches/{principal}/rename"), ("POST", "rulesets"), ("PUT DELETE", "rulesets/{numero}"), *((metodos, f"branches/{{principal}}/protection{resto}") for metodos, resto in _DE_LA_PROTECCION),
)
_DE_GITHUB = re.compile(r"(?i)^mcp__.*github.*__(merge_pull_request|enable_pr_auto_merge|push_files|create_or_update_file|delete_file)$")


class SinPuerta(Exception):
    """La puerta está puesta en git y falta su fichero: no se sabe qué exige."""


def repo_de(texto, servidor=""):
    """El repo de una dirección o de lo que admite `gh -R`, como lo guarda su puerta; None si no lo es. `servidor`, el
    que vale si el texto no lo dice."""
    por_ssh = _por_ssh(texto)
    destino = por_ssh or _por_red(texto)
    if destino is None:
        hallado = re.fullmatch(r"(?:([\w.-]+)/)?([\w.-]+/[\w.-]+)", texto)
        destino = hallado and (hallado[1] or servidor, hallado[2])
    if not destino:
        return None
    servidor = destino[0].rpartition("@")[2]
    if por_ssh and "." not in servidor:  # un alias de SSH: no dice cuál es
        servidor = ""
    return _con_su_servidor(servidor, destino[1])


def _con_su_servidor(servidor, ruta):
    """`dueño/repo` en minúsculas, con su servidor delante si no es github.com: dos servidores pueden tener uno igual.
    None si la ruta no llega a nombrar un repo."""
    hallado = re.match(r"([\w.-]+/[\w.-]+?)(?:\.git)?(?:/|$)", ruta.lstrip("/"))
    if not hallado:
        return None
    servidor = servidor.lower()
    return (hallado[1] if not servidor or _GITHUB.fullmatch(servidor) else f"{servidor}/{hallado[1]}").lower()


def servidor_y_repo(repo):
    """(servidor, `dueño/repo`) de un repo escrito como en `_con_su_servidor`."""
    *servidor, dueno, nombre = repo.split("/")
    return "/".join(servidor) or "github.com", f"{dueno}/{nombre}"


def para_gh(repo):
    """El repo como hay que decírselo a `gh -R`, siempre con su servidor. Sin él, `gh` no mira el remoto: va a github.com,
    a `GH_HOST` o al único en el que tenga cuenta, donde puede haber otro repo que se llame igual."""
    return "/".join(servidor_y_repo(repo))


def _con_su_repo(ruta, repo):
    """La ruta de `gh api` con lo que pone `gh` en `{owner}` y `{repo}`: lo de `GH_REPO`, aquí `repo`. Sin él, salen de la
    carpeta y se dejan. El servidor no lo toma de ahí."""
    suyo = "$/$" if repo.endswith(_SIN_SABER) else repo_de(repo)
    if not suyo:
        return ruta
    dueno, nombre = suyo.split("/")[-2:]
    return re.sub(r"\{owner\}|:owner\b", dueno, re.sub(r"\{repo\}|:repo\b", nombre, ruta))


def _con_huecos(palabras):
    """La ruta de `gh api` desde `repos/`, si lo lleva, y con `_SIN_SABER` en cada trozo que no se sabe. También en `{branch}`,
    donde `gh` pone la rama en la que se esté, y en `repositories/12`, que no dice qué repo es. `gh` admite una sola palabra: si hay más, es una partida en un `$(…)` sin comillas."""
    ruta = " ".join(palabra.removesuffix(_SIN_SABER) for palabra in palabras)
    if any(palabra.endswith(_SIN_SABER) for palabra in palabras):
        ruta = _HUECO.sub(_SIN_SABER, ruta)
    ruta = re.sub(r"\{branch\}|:branch\b", _SIN_SABER, ruta).split("?")[0]
    ruta = re.sub(r"^(?:.*?/)??(?=repos/)|^https?://[^/]*/(?:api/v3/)?|^/", "", ruta, count=1)
    return re.sub(r"^repositories/[^/ ]+", f"repos/{_SIN_SABER}/{_SIN_SABER}", ruta)


def _encaja(trozos, texto):
    """Si `texto` puede salir de `trozos`, con cualquier cosa entre uno y otro. Sin expresión regular: con una docena de `.*`
    seguidos tarda segundos, y con alguno más se pasa del tope del gancho, que rechaza la orden sin decir por qué."""
    primero, *otros, ultimo = trozos
    if len(texto) < len(primero) + len(ultimo) or not (texto.startswith(primero) and texto.endswith(ultimo)):
        return False
    desde, hasta = len(primero), len(texto) - len(ultimo)
    for trozo in otros:
        donde = texto.find(trozo, desde, hasta)
        if donde < 0:
            return False
        desde = donde + len(trozo)
    return True


def _puede_ser_una_via(ruta, metodo, principal):
    """Si una ruta de `_con_huecos` puede ser una de `_VIAS`, según lo que valga lo que no se sabe de ella."""
    tramos = ruta.split("/")
    if tramos[0] == "repos":
        if len(tramos) > 3 or _SIN_SABER not in tramos[-1]:
            # `repos/$R/…` suele llevar el dueño y el nombre en la misma variable: el tramo que sigue ya no es del repo.
            juntos = _SIN_SABER in tramos[1] and _SIN_SABER not in tramos[2]
            ruta = "/".join(["repos/yo/x", *tramos[2 if juntos else 3 :]])
        elif metodo in ("PATCH", "DELETE"):  # cambia o borra el repo mismo: `_cambia_el_repo`, `_quita_el_repo`
            return False
        else:
            ruta = f"repos/{_SIN_SABER}"
    if _SIN_SABER not in ruta:
        return False
    trozos = re.sub(r"\bpulls/\d+", "pulls/7", ruta).split(_SIN_SABER)
    numero = re.search(r"/(\d+)$", ruta)  # `$COSA/12`: el que se ve, que `_encaja` compara el final
    ejemplos = [(suyos.split(), via.format(principal=principal, numero=numero[1] if numero else 7)) for suyos, via in _VIAS]
    return any((metodo in suyos or "$" in metodo) and _encaja(trozos, f"repos/yo/x/{ejemplo}") for suyos, ejemplo in ejemplos)


def _en_tramos(ruta):
    """(los tramos de una ruta de `_con_huecos`, si cada uno lleva algo que no se sabe), también de la orden tal como está escrita."""
    tramos = ruta.split("/")
    return tramos, [bool(re.search(rf"[$`{_SIN_SABER}]", tramo)) for tramo in tramos]


def _quita_el_repo(ruta, metodo):
    """Si `gh api` borra un repo o lo pasa a otro dueño, o puede hacerlo."""
    tramos, huecos = _en_tramos(ruta.split(" ")[0])
    cuantos = len(tramos)
    if tramos[-1] == "transfer":  # `repos/yo/demo`, `repos/$R`, `$BASE` o `$BASE/demo` delante
        if tramos[0] == "repos" and (cuantos == 4 or cuantos == 3 and huecos[1]) or huecos[0] and cuantos in (2, 3):
            return True
    if metodo != "DELETE" and "$" not in metodo or tramos[0] != "repos" or cuantos not in (2, 3):
        return False
    return tramos[-1] not in _SE_QUITAN if huecos[1] else cuantos == 3  # `repos/$R` lleva el dueño y el nombre en la misma variable


def _cambia_el_repo(ruta, opciones):
    """Si `gh api` escribe en `repos/dueño/repo` alguno de `_DEL_REPO`. `SinSaber` si no se ve qué campos lleva. En una ruta que puede ser
    otra cosa (`$BASE`, `repos/$R/labels`) solo cuentan los que a la vista no son más que de un repo."""
    ruta, *sueltas = ruta.split(" ")  # `gh` admite una ruta: lo que no se sabe detrás de ella son más opciones
    tramos, huecos = _en_tramos(ruta)
    if len(tramos) > 3 or tramos[0] != "repos" and not huecos[0]:
        return False
    seguro = tramos[0] == "repos" and huecos[1:] != [True, False]
    if not seguro and tramos[-1] in ("generate", "repos"):  # crean otro, y dicen si es privado
        return False
    claves = [(re.match(r"[^=\[]*", campo)[0], campo.endswith(_SIN_SABER)) for campo in opciones.get("campos", ())]
    if {clave for clave, _ in claves} & (_DEL_REPO if seguro else _DEL_REPO - {"name"}):
        return True
    sin_ver = any(dudosa and re.search(r"[$`*?{]", clave) for clave, dudosa in claves) or any(_SIN_SABER in suelta for suelta in sueltas)
    if seguro and (sin_ver or "--input" in opciones):
        raise SinSaber("campos")
    return False


def _mutaciones(texto):
    """La clave de por qué no puede ir cada una de las mutaciones de `gh api graphql` que se miran."""
    nombres = [hallado.start() for hallado in re.finditer(r"\bname\s*:", texto)]
    return [
        "fusion_proteccion" if una[1] else "fusion_repo" if una[2] else "fusion_otra_via" for una in _MUTACIONES.finditer(texto)
        if una[2] != "updateRepository" or nombres and nombres[-1] > una.start()
    ]


def _repo_de_la_mutacion(texto):
    """El `dueño/repo` al que va una mutación de `gh api graphql`; None si no lo dice. Solo `createCommitOnBranch` puede
    nombrarlo: las demás llevan el identificador de la PR, de la rama o del repo, que no se entiende sin preguntar a GitHub."""
    dichos = [re.match(r"[\]\s:=\"']*([\w.-]+/[\w.-]+)", resto) for resto in texto.split("repositoryNameWithOwner")[1:]]
    if len(dichos) < len(_mutaciones(texto)) or not all(dichos):
        return None
    repos = {dicho[1].lower() for dicho in dichos}
    return repos.pop() if len(repos) == 1 else None


class RemotoDesconocido(Exception):
    """No se ha podido saber si el proyecto está en GitHub. No es lo mismo que no estar."""


class VariosEnGitHub(RemotoDesconocido):
    """Está en GitHub, pero en varios repos y nada dice cuál es el del proyecto."""


def _por_ssh(url):
    """(usuario@servidor, ruta) de una dirección a la que git llega por SSH; None si va de otra manera."""
    larga = re.fullmatch(r"(?i)(?:git\+)?ssh(?:\+git)?://([^/]+)/(.+)", url)
    if larga:
        return re.sub(r":\d*$", "", larga[1]), larga[2]
    corta = None if "://" in url else re.fullmatch(r"([^/:\[\]]+|(?:[^/:@]+@)?\[[^\]/]+\]):(.+)", url)
    return corta and (corta[1], corta[2])


def _por_red(url):
    """(servidor, ruta) de una dirección con servidor que no va por SSH; None si no lo es."""
    hallada = re.fullmatch(r"(?i)(?:https?|git)://(?:[^/@]*@)?([^/:@]+)(?::\d*)?(?:/(.*))?", url)
    return hallada and (hallada[1], hallada[2] or "")


def _pedir(ejecutar, *orden):
    try:
        return ejecutar(list(orden))
    except (OSError, subprocess.SubprocessError) as error:
        raise RemotoDesconocido(f"{orden[0]}: {error}") from error


def _de_config(ejecutar, *que):
    codigo, dicho, error = _pedir(ejecutar, "git", "config", *que)
    if codigo not in (0, 1):  # con 1, git dice que no está puesto
        raise RemotoDesconocido(error.strip() or f"git config: {codigo}")
    return dicho.strip()


def _gh_tiene_cuenta(ejecutar, servidor):
    """Si `gh` conoce ese servidor: solo tiene cuentas en los de GitHub. Lo mira en su configuración, sin salir a la red."""
    if servidor == os.environ.get("GH_HOST", "").lower():
        return True
    # Con una de estas puesta, `gh` dice que sí de cualquier servidor.
    de_todos = [f"-u{clave}" for clave in ("GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN") if clave in os.environ]
    try:  # contesta con la clave: solo se mira si la tiene
        codigo = ejecutar([*(["env", *de_todos] if de_todos else []), "gh", "auth", "token", "--hostname", servidor])[0]
    except OSError:
        return False  # sin `gh` instalado
    except subprocess.SubprocessError as error:
        raise RemotoDesconocido(f"gh: {error}") from error
    if codigo is None:
        raise RemotoDesconocido("gh auth token")
    return codigo == 0


def _repo_del_remoto(ejecutar, nombre, comprobar):
    """El repo de GitHub al que va ese remoto (ver `_con_su_servidor`), o None si consta que es de otro servidor.

    El servidor de una dirección SSH puede ser un alias de la configuración de la persona, así que se le pregunta a
    `ssh`, que es quien lo resuelve al subir. GitHub Enterprise puede estar en cualquier dominio: los conoce `gh`."""
    codigo, url, error = _pedir(ejecutar, "git", "remote", "get-url", nombre)
    url = url.strip()
    if codigo != 0 or not url:
        raise RemotoDesconocido(error.strip() or f"git remote get-url {nombre}: {codigo}")
    a_la_vista = re.sub(r"//[^/@]*@", "//", url)
    por_ssh = _por_ssh(url)
    destino = por_ssh or _por_red(url)
    if destino is None:
        if re.match(r"(?i)(?:https?|git|(?:git\+)?ssh(?:\+git)?)://", url):
            raise RemotoDesconocido(a_la_vista)
        return None  # una carpeta
    servidor, ruta = destino[0].rpartition("@")[2].lower(), destino[1]
    if por_ssh and not _GITHUB.fullmatch(servidor):
        codigo, dicho, error = _pedir(ejecutar, "ssh", "-G", "--", destino[0])
        real = re.search(r"(?m)^hostname (\S+)$", dicho)
        if codigo != 0 or not real:
            raise RemotoDesconocido(error.strip() or f"ssh -G {destino[0]}: {codigo}")
        servidor = real[1].lower()
    if not _GITHUB.fullmatch(servidor) and not servidor.endswith(".ghe.com"):
        if _OTROS.fullmatch(servidor):
            return None
        if not _gh_tiene_cuenta(ejecutar, servidor):
            # Con otra orden de SSH, el alias puede estar en otra configuración. No se ejecuta para verlo: la del
            # proyecto la puede haber escrito un agente.
            otra = por_ssh and (os.environ.get("GIT_SSH_COMMAND") or os.environ.get("GIT_SSH") or _de_config(ejecutar, "--get", "core.sshCommand"))
            if otra and "." not in servidor:
                raise RemotoDesconocido(f"{destino[0]}: core.sshCommand / GIT_SSH")
            comprobar(servidor)
            return None
    repo = _con_su_servidor(servidor, ruta)
    if repo is None:
        raise RemotoDesconocido(a_la_vista)
    return repo


def remoto_de_github(ejecutar, comprobar=lambda servidor: None):
    """(nombre, repo) del remoto de GitHub del proyecto, o None si consta que no está allí.

    Es `origin` si va a GitHub. Si no, el que la persona eligió con `gh repo set-default`; y si no hay `origin`, el único
    que vaya a GitHub. Con un `origin` de otro servidor, los demás pueden ser copias y no cuentan sin esa elección.
    Lo que no se puede saber es `RemotoDesconocido`, nunca None: con None se fusiona sin PR ni CI. `ejecutar` recibe
    la orden y devuelve (código, salida, error). `comprobar(servidor)` recibe los que `gh` no conoce, y da
    `RemotoDesconocido` si pueden ser de GitHub."""
    codigo, dicho, error = _pedir(ejecutar, "git", "remote")
    if codigo != 0:
        raise RemotoDesconocido(error.strip() or f"git remote: {codigo}")
    nombres = dicho.splitlines()
    if "origin" in nombres:
        repo = _repo_del_remoto(ejecutar, "origin", comprobar)
        if repo:
            return "origin", repo
    dicho = _de_config(ejecutar, "--get-regexp", r"^remote\..*\.gh-resolved$")
    elegidos = [linea.removeprefix("remote.").removesuffix(".gh-resolved base") for linea in dicho.splitlines() if linea.endswith(".gh-resolved base")]
    hallados, sin_saber = {}, None
    for nombre in nombres:
        if nombre == "origin" or "origin" in nombres and nombre not in elegidos:
            continue
        try:
            repo = _repo_del_remoto(ejecutar, nombre, comprobar)
        except RemotoDesconocido as error:
            sin_saber = sin_saber or error
            continue
        if repo:
            hallados[nombre] = repo
    if len(set(hallados.values())) > 1:
        hallados = {nombre: repo for nombre, repo in hallados.items() if nombre in elegidos} or hallados
    if len(set(hallados.values())) > 1:
        raise VariosEnGitHub(", ".join(hallados))
    if not hallados and sin_saber:
        raise sin_saber
    return next(iter(hallados.items()), None)


class Puerta:
    """Qué se exige para fusionar en un repo, y qué commits han pasado aquí sus pruebas.

    La persona dice qué vale: `ci`, los flujos de GitHub Actions, u `ordenes`, las que se ejecutan aquí. No
    se adivina: un verde puede ser de un revisor que no prueba nada."""

    def __init__(self, propia, repo):
        self.repo = repo.lower()
        base = Path(propia) / "puertas"
        self.fichero = base / f"{self.repo.replace('/', '--')}.json"
        self.pases = base / f"{self.repo.replace('/', '--')}.pases"
        self.datos = self._leer()

    def _leer(self):
        try:
            return json.loads(self.fichero.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}

    principal = property(lambda self: self.datos["principal"])
    activa = property(lambda self: bool(self.datos.get("activa")))
    ci = property(lambda self: self.datos.get("ci") or [])
    ordenes = property(lambda self: self.datos.get("ordenes") or [])

    def guardar(self, **cambios):
        """Cambia solo eso, sobre lo que haya ahora en el disco: desde que se leyó ha podido escribir otro."""
        with _en_exclusiva(self.fichero.parent):
            self.datos = {**self._leer(), "repo": self.repo, **cambios}
            _escribir(self.fichero, json.dumps(self.datos, ensure_ascii=False, indent=2))

    def apuntar(self, commit, orden):
        """Una línea por orden que pasa: dos pases a la vez no se pisan."""
        with open(self.pases, "a", encoding="utf-8") as fichero:
            fichero.write(json.dumps([commit, orden], ensure_ascii=False) + "\n")

    def faltan(self, commit):
        """Las órdenes de prueba que no constan en verde sobre ese commit."""
        try:
            lineas = self.pases.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            lineas = []
        pasadas = [json.loads(linea) for linea in lineas]
        return [orden for orden in self.ordenes if [commit, orden] not in pasadas]


def puerta_de_carpeta(propia, carpeta):
    """La puerta del repo de esa carpeta, también desde un worktree; None si no la tiene puesta."""
    if not os.path.isdir(carpeta):
        return None
    puesta = _ejecutar(["git", "config", "--get", f"{PUERTA}.command"], carpeta).stdout.split()
    if not puesta:
        return None
    puerta = Puerta(propia, puesta[-1])
    if not puerta.activa:
        raise SinPuerta(str(puerta.fichero))
    return puerta


def puerta_de_repo(propia, repo):
    """La puerta de ese repo, o None. Si no dice su servidor, `gh` elige uno que aquí no se sabe: vale la de cualquiera."""
    puerta = Puerta(propia, repo)
    if not puerta.activa and repo.count("/") == 1:
        for otra in sorted(puerta.fichero.parent.glob(f"*--{glob.escape(puerta.fichero.name)}")):
            suyo = json.loads(otra.read_text(encoding="utf-8"))["repo"]
            if suyo.endswith(f"/{puerta.repo}") and Puerta(propia, suyo).activa:
                return Puerta(propia, suyo)
    return puerta if puerta.activa else None


class Activados:
    """A qué repos de GitHub van los proyectos con las reglas puestas, y cuál es su rama principal, para que tampoco se les cambie la
    protección desde otra carpeta. No es una puerta: no exige nada para fusionar ni para subir.

    Un fichero por proyecto (su repo, el mismo en todos sus worktrees): `carpeta`, `repos` y `principal`, vacía si no se sabe."""

    def __init__(self, propia):
        self.propia, self.base = Path(propia), Path(propia) / "activados"

    def todos(self):
        return [json.loads(fichero.read_text(encoding="utf-8")) for fichero in sorted(self.base.glob("*.json"))]

    def alguno(self, carpeta):
        """Si hay algún proyecto con las reglas, contando el de esa carpeta, que puede no estar apuntado."""
        return bool(self.todos() or carpeta and self.de_carpeta(carpeta))

    def apuntar(self, carpeta, repos, principal):
        repo = _repo_comun(carpeta)
        if repo:
            with _en_exclusiva(self.base):
                self._guardar(repo, repos, principal)

    def anadir(self, carpeta, repos):
        """Lo que se ve sin preguntar a GitHub, sobre lo que hubiera. Un remoto lo cambia cualquiera: no quita el de antes, y con uno
        nuevo deja de saberse cuál es la rama principal."""
        repo = _repo_comun(carpeta)
        if not repo:
            return
        with _en_exclusiva(self.base):
            try:
                habia = json.loads(_su_fichero(self.base, repo).read_text(encoding="utf-8"))
                antes, principal = set(habia["repos"]), habia["principal"]
            except (FileNotFoundError, ValueError, KeyError, TypeError):  # roto, se rehace
                antes, principal = set(), ""
            if antes | set(repos):
                self._guardar(repo, antes | set(repos), principal if set(repos) <= antes else "")

    def _guardar(self, repo, repos, principal):
        datos = {"carpeta": repo, "repos": sorted(repos), "principal": principal}
        _escribir(_su_fichero(self.base, repo), json.dumps(datos, ensure_ascii=False, indent=2))

    def quitar(self, carpeta):
        repo = _repo_comun(carpeta)
        if repo:
            _su_fichero(self.base, repo).unlink(missing_ok=True)

    def limpiar(self):
        """Quita los de los proyectos que ya no están o ya no tienen las reglas, y los que no se entienden."""
        for fichero in self.base.glob("*.json"):
            try:
                carpeta = json.loads(fichero.read_text(encoding="utf-8"))["carpeta"]
                sigue = os.path.isdir(carpeta) and activado(self.propia / "guardian.py", carpeta)
            except (ValueError, KeyError, TypeError):
                sigue = False
            if not sigue:
                fichero.unlink(missing_ok=True)

    def de_repo(self, repo):
        """(cómo se llama, rama principal) si algún proyecto con las reglas va a ese repo; si no, None. Sin servidor, vale el de
        cualquiera, como en `puerta_de_repo`. Si dos copias no dicen la misma rama, no se sabe."""
        suyos = [
            (suyo, uno["principal"]) for uno in self.todos() for suyo in uno["repos"]
            if suyo == repo or repo.count("/") == 1 and suyo.endswith(f"/{repo}")
        ]
        ramas = {principal for _, principal in suyos}
        return (suyos[0][0], ramas.pop() if len(ramas) == 1 else "") if suyos else None

    def de_organizacion(self, duena):
        """Lo mismo, con el primer repo apuntado de esa organización (`duena`, con su servidor delante si se sabe), o None."""
        for suyo in (suyo for uno in self.todos() for suyo in uno["repos"]):
            suya = suyo.rpartition("/")[0]
            if suya == duena or "/" not in duena and suya.endswith(f"/{duena}"):
                return suyo, ""
        return None

    def de_carpeta(self, carpeta):
        """Lo mismo, del proyecto de esa carpeta. Si las reglas están puestas lo dice su git: el apunte puede faltar."""
        if not os.path.isdir(carpeta) or not activado(self.propia / "guardian.py", carpeta):
            return None
        repo = _repo_comun(carpeta)
        suyos = [(uno["repos"][0], uno["principal"]) for uno in self.todos() if uno["carpeta"] == repo and uno["repos"]]
        nombre = os.path.basename(os.path.dirname(repo) if os.path.basename(repo) == ".git" else repo)
        return suyos[0] if suyos else (nombre, "")


_EJECUCION = re.compile(r"/actions/runs/(\d+)")


def vigentes(comprobaciones):
    """Todas menos las canceladas que se han repetido en una ejecución posterior de su flujo, sobre el mismo commit.

    Con «Re-run» GitHub ya deja solo la última; con dos ejecuciones (dos sucesos casi a la vez, o la PR cerrada y abierta) da
    las dos. Cancelada no dice nada de lo que prueba: vale lo que diga la repetida. Un fallo sí lo dice, y no se quita.
    """
    def ejecucion(una):
        hallada = _EJECUCION.search(str(una.get("detailsUrl") or ""))
        return int(hallada[1]) if hallada else 0

    def repetida(una):
        # La que se cancela antes de desplegar su matriz se queda con el nombre sin rellenar: «Pruebas ${{ matrix.python }}».
        trozos = re.split(r"\$\{\{.*?\}\}", str(una.get("name")))
        nombre = re.compile(".+".join(map(re.escape, trozos)))
        return bool("".join(trozos).strip()) and any(  # sin nada fijo en el nombre casaría con cualquiera
            otra.get("workflowName") == una.get("workflowName") and nombre.fullmatch(str(otra.get("name")))
            and ejecucion(otra) > ejecucion(una) > 0 and otra.get("conclusion") != "SKIPPED"  # saltada no es repetida
            for otra in comprobaciones
        )

    return [una for una in comprobaciones if una.get("conclusion") != "CANCELLED" or not repetida(una)]


def estado_del_flujo(flujo, comprobaciones):
    """None si ese flujo está en verde; si no, (clave del mensaje, comprobaciones que lo impiden)."""
    suyas = [c for c in vigentes(comprobaciones) if c.get("workflowName") == flujo]
    if not suyas:
        return "ci_nada", []
    malas = [str(c.get("name")) for c in suyas if c.get("conclusion") not in _BUENAS]  # sin acabar no trae conclusión
    if malas:
        return "ci_mal", malas
    return None if any(c["conclusion"] == "SUCCESS" for c in suyas) else ("ci_saltada", [])


def _puede_ser_direccion(pr):
    """Si lo que se le dice a `gh pr merge` es la dirección de una PR, o puede serlo: `$URL`, pero no `rama-$N`."""
    a_la_vista = re.match(r"[^$`*?\[{\\\0]*", pr[0])[0].lower() if pr else ""
    direccion = a_la_vista.startswith(("https://", "http://"))
    return direccion or bool(pr) and pr[0].endswith(_SIN_SABER) and "https://".startswith(a_la_vista)


def _de_gh(partes, con_valor=_CON_VALOR):
    """(palabras sueltas, opciones → valor) de lo que va detrás de `gh`. En `campos`, los de `gh api`, que se repiten."""
    palabras, opciones, partes, campos = [], {}, list(partes), []
    while partes:
        parte = partes.pop(0)
        if not parte.startswith("-") or parte == "-":
            palabras.append(parte)
        elif parte.startswith("--") and "=" in parte:
            clave, _, valor = parte.partition("=")
            opciones[clave] = valor
            campos += [valor] if clave in _DE_CAMPO else []
        elif parte in con_valor:
            opciones[parte] = partes.pop(0) if partes else ""
            campos += [opciones[parte]] if parte in _DE_CAMPO else []
        elif not parte.startswith("--") and parte[:2] in con_valor:
            opciones[parte[:2]] = parte[2:].removeprefix("=")  # `-XPUT`
            campos += [opciones[parte[:2]]] if parte[:2] in _DE_CAMPO else []
        else:
            opciones[parte] = ""
    return palabras, opciones | ({"campos": campos} if campos else {})


# ---------------------------------------------------------------- los ajustes de Claude Code

AJUSTES_LOCALES = os.path.join(".claude", "settings.local.json")


def sin_los_nuestros(ajustes, guion):
    """Los mismos ajustes sin nuestros ganchos, reconocidos por la ruta del guardián."""
    limpios = {}
    for suceso, grupos in (ajustes.get("hooks") or {}).items():
        quedan = []
        for grupo in grupos:
            suyos = [g for g in grupo.get("hooks", []) if str(guion) not in str(g.get("command"))]
            if suyos:
                quedan.append({**grupo, "hooks": suyos})
        if quedan:
            limpios[suceso] = quedan
    resto = {clave: valor for clave, valor in ajustes.items() if clave != "hooks"}
    return {**resto, "hooks": limpios} if limpios else resto


def con_los_nuestros(ajustes, ganchos, guion):
    limpios = sin_los_nuestros(ajustes, guion)
    juntos = dict(limpios.get("hooks") or {})
    for suceso, grupos in ganchos.items():
        juntos[suceso] = [*juntos.get(suceso, []), *grupos]
    return {**limpios, "hooks": juntos}


def lleva_los_nuestros(ajustes, ganchos):
    """Si los lleva tal como se pondrían ahora y nada los apaga."""
    puestos = ajustes.get("hooks") or {}
    return not ajustes.get("disableAllHooks") and all(
        all(grupo in puestos.get(suceso, []) for grupo in grupos) for suceso, grupos in ganchos.items()
    )


def activado(guion, carpeta):
    """Si la persona tiene puestos los controles en ese proyecto. Lo dice su git, que es lo primero que quita `desactivar`:
    así se distingue de que alguien haya quitado solo los de Claude Code."""
    dicho = _ejecutar(["git", "config", "--local", "--get", "hook.managents.command"], carpeta)
    return dicho.returncode == 0 and str(guion) in dicho.stdout


def _leer_objeto(ruta):
    try:
        datos = json.loads(Path(ruta).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(datos, dict) or not isinstance(datos.get("hooks") or {}, dict):
        raise ValueError(f"{ruta}: no es un objeto")
    return datos


def _escribir_ajustes(ruta, datos):
    ruta.parent.mkdir(exist_ok=True)
    _escribir(ruta, json.dumps(datos, ensure_ascii=False, indent=2) + "\n")


# ---------------------------------------------------------------- Claude Code

_LECTORES = {"cat", "head", "tail", "less", "more", "grep", "rg", "ls", "wc", "stat", "file", "diff", "cmp", "jq", "find", "sha256sum", "echo", "test", "["}
_DE_LEER = {"Read", "Grep", "Glob", "LS", "LSP", "NotebookRead"}  # herramientas que traen una ruta y no la cambian
_CONFIG_DE_GANCHOS = re.compile(r"(?i)^(hook\.|core\.hookspath)")


def _sin_verificar(orden):
    if orden.programa != "git" or len(orden.partes) < 2:
        return False
    subcomando, opciones = orden.partes[1], orden.partes[2:]
    if "--" in opciones:
        opciones = opciones[: opciones.index("--")]
    if any(len(o) >= len("--no-v") and "--no-verify".startswith(o) for o in opciones):
        return True
    if subcomando != "commit":
        return False  # en `git push`, `-n` es otra cosa
    salta = False
    for opcion in opciones:
        if salta:
            salta = False
        elif re.fullmatch(r"-[A-Za-z].*", opcion):
            for indice, letra in enumerate(opcion[1:], 1):
                if letra == "n":
                    return True
                if letra in "mFCct":  # lo que sigue es su valor
                    salta = indice == len(opcion) - 1
                    break
                if letra in "Su":
                    break
        elif opcion in ("--message", "--file", "--author", "--date", "--template", "--trailer"):
            salta = True
    return False


def _toca_ganchos(orden):
    if any(re.match(r"GIT_CONFIG", a) for a in orden.asignaciones):
        return True
    if orden.programa in _EXPORTAN:
        suyas = [p for p in orden.partes[1:] if p.startswith("GIT_CONFIG")]
        letras = "".join(p for p in orden.partes[1:] if re.match(r"-\w", p))
        if orden.programa == "export" or not suyas:
            return bool(suyas)
        # Con un valor cuenta aunque no la exporte: puede estarlo ya, o haber un `set -a`. `declare -p` solo la enseña.
        return "p" not in letras and ("x" in letras or any("=" in una for una in suyas))
    if orden.programa != "git":
        return False
    if any(_CONFIG_DE_GANCHOS.match(re.sub(r"^(-c|--config-env=)", "", g)) for g in orden.globales):
        return True
    if orden.partes[1:2] != ["config"]:
        return False
    resto = [p for p in orden.partes[2:] if p not in ("--local", "--global", "--system", "--worktree")]
    if any(p in ("--get", "--get-all", "--get-regexp", "--list", "-l", "get", "list") for p in resto):
        return False
    if "-e" in resto or "--edit" in resto or "edit" in resto:
        return True
    de_ganchos = [i for i, p in enumerate(resto) if _CONFIG_DE_GANCHOS.match(p)]
    # `git config hook.x.command`, sin nada detrás, solo lo enseña.
    return bool(de_ganchos) and not (len(resto) == 1 and not orden.anade)


class Guardian:
    def __init__(self, reglas, memoria, skills, propia, modo, idioma="es"):
        self.reglas, self.memoria, self.skills = reglas, memoria, Path(skills)
        self.propia = Path(propia)  # la carpeta de este guion y su memoria
        self.modo = modo
        self.textos = MENSAJES.get(idioma, MENSAJES["es"])

    def _di(self, clave, **huecos):
        return self.textos[clave].format(**huecos)

    def de_regla(self, regla, donde=""):
        texto = self._di("regla", id=regla.id, skill=regla.skill, motivo=regla.motivo)
        return f"{texto}{donde}\n{self._di('excepcion', id=regla.id)}"

    def es_control(self, ruta, carpeta):
        """Si ese fichero es de los que hacen que las reglas se cumplan."""
        ruta = os.path.expanduser(str(ruta))
        reales = {os.path.normpath(os.path.join(carpeta, ruta)), os.path.realpath(os.path.join(carpeta, ruta))}
        return any(
            real.endswith(("/.claude/settings.json", "/.claude/settings.local.json", "/.git/config", "/.gitconfig", "/git/config"))
            or os.path.basename(real) == "reglas.json" and real.startswith((f"{self.skills}/", f"{os.path.realpath(self.skills)}/"))
            or real == str(self.propia) or real.startswith(f"{self.propia}/")
            for real in reales
        )

    def _los_de_aqui(self, carpetas):
        """Los controles de esta sesión, uno a uno: para saber si van dentro de una carpeta que se toca entera. Los de su
        proyecto, estén o no; los de otra carpeta por la que pase, solo si están: suele ser una desechable."""
        def ajustes(base):
            return {os.path.join(base, ".claude", nombre) for nombre in ("settings.json", "settings.local.json")}

        casa, proyecto = os.path.expanduser("~"), os.environ.get("CLAUDE_PROJECT_DIR") or carpetas[0]
        hallados = {uno for carpeta in carpetas for uno in ajustes(carpeta) if os.path.lexists(uno)} | ajustes(proyecto) | ajustes(casa)
        comun = _repo_comun(proyecto)
        if comun:  # si es un worktree, los del repo del que sale
            hallados |= {os.path.join(comun, "config")} | ajustes(os.path.dirname(comun))
        hallados |= {os.path.join(casa, ".gitconfig"), os.path.join(casa, ".config", "git", "config"), str(self.propia)}
        hallados |= set(glob.glob(os.path.join(glob.escape(str(self.skills)), "*", "reglas.json")))
        return {otra for uno in hallados for otra in (os.path.normpath(uno), os.path.realpath(uno))}

    def _control_que_cambia(self, orden, carpetas):
        """El control que cambiaría o quitaría una orden, él mismo o con la carpeta en la que está; None si no se ve ninguno."""
        def reales(ruta):
            con_comodin = re.search(r"[*?[]", ruta) and orden.programa != "for"  # `for x in *` aún no toca ninguno
            for carpeta in carpetas:
                entera = os.path.join(carpeta, os.path.expanduser(ruta))
                for una in (glob.glob(entera) or [entera]) if con_comodin else [entera]:
                    yield from {os.path.normpath(una), os.path.realpath(una)}

        if orden.programa != "git" and (orden.programa not in _LECTORES or _busca_y_cambia(orden)):
            for parte in orden.partes[1:]:
                ruta = parte.partition("=")[2] if re.match(r"--?\w[\w-]*=|\w+=", parte) else parte
                if ruta and not ruta.startswith("-") and any(self.es_control(una, "/") for una in reales(ruta)):
                    return ruta
        rutas, nombres = _arrasa(orden)
        enteras = [(origen, donde) for origen, donde, entera in copias(orden) if entera]
        if not rutas and not enteras:
            return None
        de_aqui = self._los_de_aqui(carpetas)
        for ruta in rutas:
            for real in reales(ruta):
                for control in de_aqui:
                    if (control == real or control.startswith(f"{real.rstrip('/')}/")) and _lo_encuentra(nombres, real, control):
                        return ruta
        for origen, donde in enteras:  # una carpeta que cae encima: cuenta si trae el fichero o si no se sabe qué trae
            for real in reales(donde):
                for control in de_aqui:
                    if control.startswith(f"{real.rstrip('/')}/"):
                        suyo = os.path.relpath(control, real)
                        traen = [una for una in reales(origen) if os.path.isdir(una)]
                        if any(os.path.lexists(os.path.join(una, suyo)) for una in traen) or not traen and "/" not in suyo:
                            return donde
        return None

    def _seria_un_control(self, orden, carpetas):
        """Si una orden que va en una carpeta que no se sabe cuál es cambiaría un control, de ser la suya. Solo por lo que se
        ve que escribe o quita: con cualquier palabra, `npm config` ya lo parecería."""
        quita, nombres = _arrasa(orden)
        rutas = [(ruta, False) for ruta in escritos(orden)] + [(ruta, True) for ruta in quita]
        rutas = [(ruta, entera) for ruta, entera in rutas if ruta and not ruta.startswith(("/", "~"))]
        controles = self._los_de_aqui(carpetas) if rutas else set()
        if str(self.propia) in controles:
            controles |= {os.path.join(self.propia, nombre) for nombre in os.listdir(self.propia)}
        for control in controles:
            suya = os.path.dirname(control)
            for ruta, entera in rutas:
                for una in glob.glob(os.path.join(glob.escape(suya), ruta), include_hidden=True) or [os.path.join(suya, ruta)]:
                    una = os.path.normpath(una)
                    if una == control or entera and control.startswith(f"{una.rstrip('/')}/") and _lo_encuentra(nombres, una, control):
                        return True
        return False

    # `antes` y cada `_mirar…` devuelven (decisión, motivo), o None si no tienen nada que decir.

    def antes(self, aviso):
        entrada = aviso.get("tool_input")
        entrada = entrada if isinstance(entrada, dict) else {}
        carpeta = aviso.get("cwd") or os.getcwd()
        if _DE_GITHUB.match(str(aviso.get("tool_name"))):
            return self._mirar_herramienta_de_github(entrada, aviso["tool_name"])
        if isinstance(entrada.get("command"), str):
            return self._mirar_orden(entrada["command"], carpeta, aviso)
        ruta = entrada.get("file_path") or entrada.get("notebook_path")
        if not ruta or aviso.get("tool_name") in _DE_LEER:
            return None
        return self._mirar_escritura(ruta, carpeta, aviso) or self._mirar_contenido(ruta, carpeta, entrada)

    def _mirar_escritura(self, ruta, carpeta, aviso):
        if self.es_control(ruta, carpeta):
            return ("ask" if self.modo == "claude" else "deny"), self._di("controles", fichero=ruta)
        for skill, patrones in self.reglas.lecturas.items():
            quien = aviso.get("agent_id") or ""
            if es_de(ruta, patrones) and not self.memoria.leida(aviso.get("session_id"), quien, skill):
                return "deny", self._di("lectura", fichero=ruta, skill=skill, ruta=self.skills / skill / "SKILL.md")
        return None

    def _mirar_contenido(self, ruta, carpeta, entrada):
        reglas = [r for r in self.reglas.de_contenido if es_de(ruta, r.ficheros)]
        if not reglas:
            return None
        if isinstance(entrada.get("content"), str):
            try:
                antes = Path(carpeta, ruta).read_text(encoding="utf-8", errors="replace")
            except OSError:
                antes = ""
            nuevas = entrada["content"]
        else:
            antes = str(entrada.get("old_string") or "")
            nuevas = str(entrada.get("new_string") or entrada.get("new_source") or "")
        habia = set(antes.splitlines())
        return self._contenido([linea for linea in nuevas.splitlines() if linea not in habia], reglas)

    def _contenido(self, lineas, reglas):
        for regla in reglas:
            if any(regla.patron.search(linea) for linea in lineas) and not self.memoria.gastar(regla.id, "claude"):
                return "deny", self.de_regla(regla)
        return None

    def _mirar_orden(self, linea, carpeta, aviso):
        preguntar, donde = None, {(): carpeta}  # en qué carpeta va cada subshell, con los `cd` al pie de la letra
        for orden, posibles in con_carpetas(linea, carpeta):
            dentro = tuple(shell for shell in orden.dentro if not isinstance(shell, _Aparte))
            aqui = next(donde[dentro[:n]] for n in range(len(dentro), -1, -1) if dentro[:n] in donde)
            if orden.programa in ("cd", "pushd"):
                aqui = donde[dentro] = os.path.join(aqui, os.path.expanduser(orden.partes[-1] if len(orden.partes) > 1 else "~"))
            for otra in orden.en_otra:  # y lo que ejecute ella, también va allí
                aqui = donde[(*dentro, orden)] = os.path.join(aqui, os.path.expanduser(_sin_marcas(otra)))
            # En la duda, valen todas: un `cd` puede no haber llegado a hacerse. Y, para los controles, también las que no
            # existen: `cd $X/.claude` dice bastante.
            posibles = _juntas(posibles, (aqui,) if _si_existe(aqui) else ())
            carpetas = list(dict.fromkeys((carpeta, aqui, *donde.values(), *(una for una in posibles if una))))
            if orden.programa == "managents" and orden.partes[1:2] in (["reglas"], ["rules"]) and orden.partes[2:3] not in (["estado"], ["probar"]):
                return "deny", self._di("mando")
            if _sin_verificar(orden):
                return "deny", self._di("sin_verificar")
            if _toca_ganchos(orden):
                return "deny", self._di("ganchos")
            for ruta in escritos(orden):
                for una in carpetas:
                    decision = self._mirar_escritura(ruta, una, aviso)
                    if decision and decision[0] == "deny":
                        return decision
                    preguntar = preguntar or decision
            tocado = None if preguntar else self._control_que_cambia(orden, carpetas)
            if tocado:
                preguntar = ("ask" if self.modo == "claude" else "deny"), self._di("controles", fichero=tocado)
            elif None in posibles and self._seria_un_control(orden, carpetas):
                return "deny", self._sin_saber("carpeta", orden)
            for regla in self.reglas.de_orden:
                if not regla.patron.search(orden.texto):
                    continue
                motivo = self._incumple(regla, orden, posibles)
                if motivo and not self.memoria.gastar(regla.id, "claude"):
                    return "deny", motivo
            if orden.programa == "gh":
                decision = self._mirar_gh(orden, posibles)
                if decision:
                    return decision
        return preguntar

    def _incumple(self, regla, orden, posibles):
        """Por qué se rechaza una orden que casa con esa regla: porque la incumple en alguna de sus carpetas, o porque no se
        sabe en cuál va y la regla lo necesita. None si la cumple."""
        sin_saber = None
        for carpeta in posibles if regla.comprobacion else ():
            try:
                if COMPROBACIONES[regla.comprobacion](orden, carpeta):
                    break
            except SinSaber as error:
                sin_saber = self._sin_saber(str(error), orden)
        else:
            if regla.comprobacion:
                return sin_saber
        return self.de_regla(regla)

    def _sin_saber(self, clave, orden):
        return self._di(clave, orden=orden.texto[:120])

    # ------------------------------------------------------------ la puerta local de fusión

    def _mirar_gh(self, orden, posibles):
        exportadas = {nombre: valor for nombre, valor in orden.de_gh.items() if valor}
        escrita = [*orden.globales, *orden.partes[1:]], exportadas | dict(a.split("=", 1) for a in orden.asignaciones if "=" in a)
        crudas = (_ES_SUSTITUCION.sub("", cruda.replace(_LLEGA, "$")) for cruda in orden.crudas[1:])
        palabras = [s or c + _SIN_SABER for c, s in zip(crudas, orden.sabidas())] + (["$" + _SIN_SABER] if orden.anade else [])
        sabida = palabras, {n: v or _SIN_SABER for n, v in orden.de_gh.items()} | {
            nombre: valor or _SIN_SABER for nombre, valor in (_asignada(a, orden.valores) for a in orden.asignadas) if nombre
        }
        motivo = None
        for carpeta in map(orden.repo, posibles):
            # También tal como está escrita: una variable no quita la puerta de la carpeta.
            for lectura in [sabida] if carpeta is None or sabida == escrita else [sabida, escrita]:
                try:
                    suyo = (
                        self._no_deja_la_puerta(orden, *lectura, carpeta) or self._no_deja_la_proteccion(orden, *lectura, carpeta)
                        or self._no_deja_el_repo(*lectura, carpeta)
                    )
                except SinPuerta as error:
                    return "deny", self._di("sin_puerta", ruta=error)
                except SinSaber as error:
                    suyo = self._sin_saber(str(error), orden)
                motivo = motivo or suyo
        if motivo and orden.partes[1:2] not in (["api"], ["repo"]) and self.memoria.gastar("puerta-fusion", "claude"):
            return None
        return motivo and ("deny", motivo)

    def _no_deja_la_puerta(self, orden, partes, puestas, carpeta):
        """Por qué no puede ir ahí una orden de `gh`, o None. `SinSaber` si depende de una carpeta o un repo que no se sabe."""
        palabras, opciones = _de_gh(partes)
        fusiona = palabras[:2] == ["pr", "merge"] and not {"--help", "-h", "--disable-auto"} & set(opciones)
        if not fusiona and palabras[:1] != ["api"]:
            return None
        dicho = opciones.get("-R") or opciones.get("--repo") or puestas.get("GH_REPO") or ""
        if fusiona and _puede_ser_direccion(palabras[2:3]):  # con la dirección de una PR, `gh` no mira nada más
            dicho = palabras[2]
        servidor = self._servidor(opciones, puestas)
        en_graphql = not fusiona and palabras[1:2] == ["graphql"]
        por_ruta = False  # si no se sabe el repo porque no se sabe ni la ruta
        if fusiona:
            palabras = [palabra.removesuffix(_SIN_SABER) for palabra in palabras]
            repo = repo_de(dicho.removesuffix(_SIN_SABER), servidor) if dicho else None
            sin_saber = not repo and dicho.endswith(_SIN_SABER) or servidor.endswith(_SIN_SABER)
        else:
            repo, sin_saber, por_ruta = self._repo_de_la_api(orden, palabras, puestas, servidor)
        if repo and "$" in repo:  # `https://$H/yo/demo/pull/7`
            repo, sin_saber = None, True
        hay_puertas = any((self.propia / "puertas").glob("*.json"))  # sin ninguna puesta, da igual a cuál vaya
        if sin_saber:
            if hay_puertas and (fusiona or self._escribe_en_la_principal(palabras, opciones, orden)):
                raise SinSaber("ruta" if por_ruta else "repo")
            return None
        if not repo and carpeta is None:
            if fusiona or self._escribe_en_la_principal(palabras, opciones, orden):
                raise SinSaber("carpeta")
            return None
        puerta = puerta_de_repo(self.propia, repo) if repo else puerta_de_carpeta(self.propia, carpeta)
        if puerta is None:
            if en_graphql and not repo and hay_puertas and self._escribe_en_la_principal(palabras, opciones, orden):
                raise SinSaber("mutacion")
            return None
        if fusiona:
            if carpeta is None and not palabras[2:3]:
                raise SinSaber("carpeta")
            motivo = self._no_se_fusiona(puerta, palabras[2:3], opciones, orden, carpeta)
            return motivo and f"{self._di('fusion', repo=puerta.repo, motivo=motivo)}\n{self._di('excepcion', id='puerta-fusion')}"
        motivo = self._escribe_en_la_principal(palabras, opciones, orden, puerta.principal)
        return motivo and self._otra_via(puerta, motivo)[1]

    @staticmethod
    def _servidor(opciones, puestas):
        return opciones.get("--hostname") or puestas.get("GH_HOST") or os.environ.get("GH_HOST", "")

    @staticmethod
    def _repo_de_la_api(orden, palabras, puestas, servidor):
        """(repo que nombra una orden de `gh api` o None, si no se sabe cuál es, si es porque no se sabe ni la ruta)."""
        if palabras[1:2] == ["graphql"]:
            suyo = _repo_de_la_mutacion(orden.texto)
            return _con_su_servidor(servidor, suyo) if suyo else None, servidor.endswith(_SIN_SABER), False
        ruta = _con_su_repo(" ".join(palabras[1:]), puestas.get("GH_REPO") or "")
        if re.match(r"(?:https?://[^/]*/(?:api/v3/)?|/)?repositories/", ruta):  # lo nombra con un número
            return None, True, False
        en_ruta = re.search(r"(?:^|https?://([^/:\s]+)\S*/|/)repos/([\w.-]+/[\w.-]+)", ruta)
        repo = _con_su_servidor(en_ruta[1] or servidor, en_ruta[2]) if en_ruta else None
        por_ruta = _SIN_SABER in _con_huecos(palabras[1:]).split("/")[0]
        return repo, por_ruta or servidor.endswith(_SIN_SABER) or bool(re.search(r"(?:^|/)repos/[^/\s]*(?:/[^/\s]*)?[$`]", ruta)), por_ruta

    def _no_deja_la_proteccion(self, orden, partes, puestas, carpeta):
        """Por qué no puede cambiar una orden de `gh api` un repo que tiene las reglas y no la puerta, o lo que lo protege, o None: GitHub
        exige ahí las pruebas mientras nadie se lo quite. Lo demás, fusionar incluido, lo decide GitHub. `SinSaber` si depende de
        algo que no se sabe."""
        palabras, opciones = _de_gh(partes)
        if palabras[:1] != ["api"]:
            return None

        def la_cambia(principal=None):
            try:
                return self._escribe_en_la_principal(palabras, opciones, orden, principal, solo_proteccion=True)
            except SinSaber as error:
                raise SinSaber("campos" if str(error) == "campos" else "proteccion_sin_saber") from error

        clave = None
        with suppress(SinSaber):  # lo primero, que no pregunta nada a nadie: casi ninguna orden pasa de aquí
            clave = la_cambia()
            if not clave:
                return None
        activados, servidor = Activados(self.propia), self._servidor(opciones, puestas)
        repo, sin_saber, _ = self._repo_de_la_api(orden, palabras, puestas, servidor)
        if clave == "fusion_organizacion":
            dicha = re.match(r"(?:https?://([^/:\s]+)[^/]*/(?:api/v3/)?|/)?orgs/([\w.-]+)/", palabras[1])
            if dicha and not sin_saber:
                # Desde la carpeta de un proyecto con reglas, la de cualquiera: su repo puede no estar apuntado.
                duena = _con_su_servidor(dicha[1] or servidor, f"{dicha[2]}/x").removesuffix("/x")
                suyo = activados.de_organizacion(duena) or activados.de_carpeta(carpeta)
                return suyo and self._di("proteccion", repo=suyo[0], motivo=self._di(clave))
            sin_saber = True
        if sin_saber:  # si lo que no se sabe es la carpeta, ya se ha rechazado por eso
            suyo = None
        elif puerta_de_repo(self.propia, repo) if repo else puerta_de_carpeta(self.propia, carpeta):
            return None  # ya lo ha mirado la puerta
        else:
            suyo = activados.de_repo(repo) if repo else activados.de_carpeta(carpeta)
            if suyo is None and (repo or palabras[1:2] != ["graphql"]):
                return None
        if suyo is None:  # puede ir a cualquiera
            if activados.alguno(carpeta):
                raise SinSaber("proteccion_sin_saber")
            return None
        nombre, principal = suyo
        clave = la_cambia(principal)
        if not clave:
            return None
        motivo = self._di(clave if principal or clave in ("fusion_repo", "fusion_dueno") else "proteccion_sin_principal", principal=principal)
        return self._di("proteccion", repo=nombre, motivo=motivo)

    def _no_deja_el_repo(self, partes, puestas, carpeta):
        """Por qué no puede cambiar `gh repo` el nombre, la visibilidad, el archivado o la rama principal de un repo con las reglas o con la
        puerta, ni borrarlo, o None."""
        palabras, opciones = _de_gh(partes, _CON_VALOR_DE_REPO)
        if palabras[:1] != ["repo"] or "--help" in opciones:
            return None
        que, por_variable = "".join(palabras[1:2]), puestas.get("GH_REPO") or ""
        if que == "edit":
            cambia = {"--default-branch", "--visibility"} & set(opciones)
        else:
            cambia = que in ("archive", "unarchive", "rename", "delete") and "-h" not in opciones
        if not cambia:
            return None
        if que == "rename":  # lo que lleva suelto es el nombre nuevo
            dichos = [opciones.get("-R") or opciones.get("--repo") or por_variable]
        else:  # estas no dicen que miren `GH_REPO`: en la duda, el suyo y el de la carpeta
            dichos = palabras[2:3] or [*filter(None, [por_variable]), ""]
        activados, servidor, clave = Activados(self.propia), self._servidor(opciones, puestas), "fusion_dueno" if que == "delete" else "fusion_repo"
        for dicho in dichos:
            repo = repo_de(dicho.removesuffix(_SIN_SABER), servidor) if dicho else None
            # Un nombre sin dueño es del usuario de `gh`, que aquí no se sabe cuál es.
            sin_saber = "$" in repo if repo else dicho.endswith(_SIN_SABER) or re.fullmatch(r"[\w.-]+", dicho)
            if sin_saber or dicho and servidor.endswith(_SIN_SABER):
                if activados.alguno(carpeta) or any((self.propia / "puertas").glob("*.json")):
                    raise SinSaber("repo_entero")
                continue
            if not repo and carpeta is None:
                raise SinSaber("carpeta")
            puerta = puerta_de_repo(self.propia, repo) if repo else puerta_de_carpeta(self.propia, carpeta)
            if puerta:
                return self._otra_via(puerta, clave)[1]
            suyo = activados.de_repo(repo) if repo else activados.de_carpeta(carpeta)
            if suyo:
                return self._di("proteccion", repo=suyo[0], motivo=self._di(clave))
        return None

    def _no_se_fusiona(self, puerta, pr, opciones, orden, carpeta):
        """Por qué no se puede fusionar esa PR, o None si las pruebas de su commit constan en verde."""
        if not puerta.ci and not puerta.ordenes:
            return self._di("fusion_sin_pruebas")
        consulta = _ejecutar(["gh", "pr", "view", *pr, "-R", para_gh(puerta.repo), "--json", "headRefOid,statusCheckRollup"], carpeta) if pr else (
            _ejecutar(["gh", "pr", "view", "--json", "headRefOid,statusCheckRollup"], carpeta))
        if consulta.returncode != 0:
            return self._di("fusion_sin_pr", error=consulta.stderr.strip()[:200])
        datos = json.loads(consulta.stdout)
        commit = datos["headRefOid"]
        if opciones.get("--match-head-commit") != commit:
            return self._di("fusion_sin_commit", sha=commit)
        dicho = [self._di("fusion_sin_verde", sha=commit[:8])]
        estados = {flujo: estado_del_flujo(flujo, datos.get("statusCheckRollup") or []) for flujo in puerta.ci}
        if puerta.ci and not any(estados.values()):
            return None
        for flujo, estado in estados.items():
            if estado:
                dicho.append(self._di("fusion_ci", flujo=flujo, estado=self._di(estado[0], cuales=", ".join(estado[1][:5]))))
        if puerta.ordenes:
            faltan = puerta.faltan(commit)
            if not faltan:
                return None
            dicho.append(self._di("fusion_local", faltan=len(faltan), total=len(puerta.ordenes)))
        return " ".join(dicho)

    @staticmethod
    def _escribe_en_la_principal(palabras, opciones, orden, principal=None, solo_proteccion=False):
        """La clave de por qué no puede ir una llamada a la API: fusiona o mueve la rama principal sin pasar por `gh pr merge`, o
        cambia lo que la protege, su nombre o el repo mismo. None si no hace nada de eso. Sin saber cuál es la principal, cualquiera. Con
        `solo_proteccion`, todo menos fusionarla o moverla, y de las rutas que no se saben enteras solo cuentan las que a la vista ya van de eso.
        `SinSaber` si depende de un trozo de la ruta o de unos campos que no se saben."""
        if palabras[1:2] == ["graphql"]:
            mutaciones = [una for una in _mutaciones(orden.texto) if una != "fusion_otra_via" or not solo_proteccion]
            return "fusion_otra_via" if "fusion_otra_via" in mutaciones else next(iter(mutaciones), None)
        metodo = (opciones.get("-X") or opciones.get("--method") or "").upper()
        con_datos = {"-f", "-F", "--field", "--raw-field", "--input"} & set(opciones)
        if metodo == "GET" or not metodo and not con_datos:
            return None
        ruta, escrita = "".join(palabras[1:2]), re.escape(principal) if principal else ".+"
        if not solo_proteccion and re.search(rf"/pulls/[^/]*/merge$|/merges$|/git/refs/heads/{escrita}$|/contents/|/merge-upstream$", ruta.removesuffix(_SIN_SABER).split("?")[0]):
            return "fusion_otra_via"
        ruta = _con_huecos(palabras[1:])
        if "%" in ruta:  # `branches/version%2F1/protection`: una rama con barra se escribe así
            from urllib.parse import unquote  # aquí, porque tarda en cargar y el guardián arranca con cada orden

            ruta = unquote(ruta)
        # De unas reglas no se ve a qué ramas afectan. Y solo colgando del repo: `heads/rulesets` es una rama.
        if re.match(r"orgs/[^/]*/rulesets(?:/[^/]*)?$", ruta):
            return "fusion_organizacion"
        if re.match(rf"(?:[^/]*/){{1,3}}branches/{escrita}/rename$", ruta):
            return "fusion_nombre"
        if re.match(rf"(?:[^/]*/){{1,3}}(?:branches/{escrita}/protection(?:/|$)|rulesets(?:/[^/]*)?$)", ruta):
            return "fusion_proteccion"
        if _quita_el_repo(ruta, metodo):
            return "fusion_dueno"
        if _cambia_el_repo(ruta, opciones):  # con el método que sea: ahí no va otro que lleve campos
            return "fusion_repo"
        if solo_proteccion and not re.search(r"/branches/|/rulesets|/protection(?:/|$)|/rename$", ruta):
            return None  # `repos/yo/demo/$RESTO` puede ser cualquier cosa
        if not principal:
            a_la_vista = re.search(rf"/branches/([^/{_SIN_SABER}]+)", ruta)
            principal = a_la_vista[1] if a_la_vista else "main"
        if _puede_ser_una_via(ruta, metodo or "POST", principal):
            raise SinSaber("ruta")
        return None

    def _otra_via(self, puerta, motivo="fusion_otra_via"):
        return "deny", self._di("fusion", repo=puerta.repo, motivo=self._di(motivo, principal=puerta.principal))

    def _mirar_herramienta_de_github(self, entrada, herramienta):
        """Un servidor MCP de GitHub fusiona y sube sin pasar por la terminal."""
        puerta = puerta_de_repo(self.propia, f"{entrada.get('owner')}/{entrada.get('repo')}")
        if puerta is None or "merge" not in herramienta.lower() and entrada.get("branch") not in (None, "", puerta.principal):
            return None
        return self._otra_via(puerta)

    def subida(self, lineas, carpeta):
        """Lo que se sube directamente a la rama principal. Estrenarla en un remoto vacío sí se puede."""
        try:
            puerta = puerta_de_carpeta(self.propia, carpeta)
        except SinPuerta as error:
            return [self._di("sin_puerta", ruta=error)]
        if puerta is None:
            return []
        for linea in lineas:
            _, _, remota, habia = linea.rsplit(maxsplit=3)
            if remota == f"refs/heads/{puerta.principal}" and habia.strip("0") and not self.memoria.gastar("puerta-subida", "git"):
                return [f"{self._di('subida', principal=puerta.principal)}\n{self._di('excepcion', id='puerta-subida')}"]
        return []

    def despues(self, aviso):
        """Apunta la skill que se acaba de cargar, o su fichero si se ha leído entero."""
        entrada = aviso.get("tool_input") or {}
        skill = None
        if aviso.get("tool_name") == "Skill":
            skill = entrada.get("skill")
        elif aviso.get("tool_name") == "Read" and not entrada.get("offset") and not entrada.get("limit"):
            ruta = Path(os.path.realpath(str(entrada.get("file_path"))))
            if ruta.name == "SKILL.md" and ruta.parent.parent == Path(os.path.realpath(self.skills)):
                skill = ruta.parent.name
        if skill:
            self.memoria.apuntar(aviso.get("session_id"), aviso.get("agent_id") or "", skill)

    # ------------------------------------------------------------ git

    def transaccion(self, lineas, carpeta):
        """Lo que incumplen los commits nuevos que una rama está a punto de estrenar."""
        if not self.reglas.de_contenido:
            return []
        faltas, vistos = [], set()
        for linea in lineas:
            _, nuevo, ref = linea.split(maxsplit=2)
            if not ref.startswith("refs/heads/") or not nuevo.strip("0") or nuevo.startswith("ref:"):
                continue
            # Sin `--all`: incluiría HEAD, y un commit hecho sin rama se colaría al ponérsela después.
            nuevos = _git(["rev-list", nuevo, "--not", "--branches", "--remotes"], carpeta).split()
            for commit in nuevos:
                if commit not in vistos:
                    vistos.add(commit)
                    faltas += self._de_commit(commit, carpeta)
        reglas = {regla.id: regla for regla, _ in faltas}
        perdonadas = {id for id in reglas if self.memoria.gastar(id, "git")}
        return [self.de_regla(regla, f"\n  {donde}") for regla, donde in faltas if regla.id not in perdonadas]

    def _de_commit(self, commit, carpeta):
        diferencia = _git(
            ["-c", "core.quotePath=false", "show", "--format=", "--unified=0", "--cc", "--no-color", "--no-ext-diff",
             "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/", commit],
            carpeta,
        )
        for fichero, linea in anadidas(diferencia):
            for regla in self.reglas.de_contenido:
                if es_de(fichero, regla.ficheros) and regla.patron.search(linea):
                    yield regla, f"{commit[:8]} · {fichero}: {linea.strip()[:120]}"


def anadidas(diferencia):
    """(fichero, línea) de cada línea nueva de un diff de git, también del combinado de una fusión."""
    fichero, padres = None, 0  # `padres` a 0: aún en la cabecera de un fichero
    for linea in diferencia.split("\n"):
        if linea.startswith("diff "):
            fichero, padres = None, 0
        elif linea.startswith("@@"):
            padres = len(linea) - len(linea.lstrip("@")) - 1
        elif not padres:
            if linea.startswith("+++ "):
                nombre = linea[4:].rstrip("\t").strip('"')
                fichero = nombre[2:] if nombre.startswith("b/") else None
        elif fichero and linea[:padres] == "+" * padres:
            yield fichero, linea[padres:]


def _git(argumentos, carpeta):
    resultado = subprocess.run(
        ["git", *argumentos], cwd=carpeta, capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL
    )
    if resultado.returncode != 0:
        raise RuntimeError(resultado.stderr.strip() or f"git {argumentos[0]}")
    return resultado.stdout


# ---------------------------------------------------------------- entrada

def _responder(decision, motivo, salida):
    json.dump(
        {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision, "permissionDecisionReason": motivo}},
        salida, ensure_ascii=False,
    )


def _no_aplicar(salida):
    json.dump({"decision": "block", "reason": "ManAgents: los controles de las reglas siguen puestos"}, salida, ensure_ascii=False)


def _de_proyecto(ajustes, propia, carpeta):
    """Las reglas que se aplican en el repo de esa carpeta."""
    return cargar(ajustes["skills"]).sin(Apagadas.ids_en(propia, carpeta))


def _se_aplican(ajustes, propia, modo, proyecto):
    """Si Claude Code puede aplicar los ajustes que acaban de cambiar: los de la sesión los relee enteros, y sin nuestros
    ganchos dejaría de llamarnos. Si faltan, además se reponen: lo que se deja en el disco entraría en la recarga siguiente."""
    if modo == "agente":
        return False  # los suyos van por `--settings`, que no se relee, y no hay nadie que cambie nada
    guion = propia / "guardian.py"
    if not activado(guion, proyecto):
        return True  # los ha quitado la persona
    local = Path(proyecto, AJUSTES_LOCALES)
    try:
        suyos = _leer_objeto(local)
    except ValueError:
        return False  # no se pisa lo que no se entiende
    if not lleva_los_nuestros(suyos, ajustes["ganchos"]):
        resto = {clave: valor for clave, valor in suyos.items() if clave != "disableAllHooks"}
        _escribir_ajustes(local, con_los_nuestros(resto, ajustes["ganchos"], guion))
        return False
    if suyos.get("disableAllHooks") is False:
        return True  # los locales mandan sobre los otros dos
    casa = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    return not any(_leer_objeto(otro).get("disableAllHooks") for otro in (Path(proyecto, ".claude", "settings.json"), Path(casa, "settings.json")))


def _claude(aviso, ajustes, propia, modo, salida):
    memoria = Memoria(propia)
    suceso, sesion = aviso.get("hook_event_name"), aviso.get("session_id")
    if suceso == "SessionStart":
        if aviso.get("source") in ("compact", "clear"):
            memoria.olvidar(sesion)
        memoria.limpiar(time.time())
        return
    if suceso == "ConfigChange":
        if not _se_aplican(ajustes, propia, modo, os.environ.get("CLAUDE_PROJECT_DIR") or aviso.get("cwd")):
            _no_aplicar(salida)
        return
    if suceso == "UserPromptExpansion":
        if aviso.get("command_name"):
            memoria.apuntar(sesion, "", aviso["command_name"])
        return
    # El proyecto es donde se abrió la sesión, no la carpeta de ahora: con un `cd` a otro que tenga la regla apagada se
    # apagaría también en este.
    reglas = Reglas({}, []) if suceso == "PostToolUse" else _de_proyecto(ajustes, propia, os.environ.get("CLAUDE_PROJECT_DIR"))
    guardian = Guardian(reglas, memoria, ajustes["skills"], propia, modo, ajustes.get("idioma"))
    if suceso == "PostToolUse":
        guardian.despues(aviso)
    elif suceso == "PreToolUse":
        decision = guardian.antes(aviso)
        if decision:
            _responder(*decision, salida)


def main(argumentos, entrada=None, salida=None, propia=None):
    entrada, salida = entrada or sys.stdin, salida or sys.stdout
    propia = Path(propia or Path(__file__).resolve().parent)
    modo, textos, aviso = argumentos[0], MENSAJES["es"], {}
    de_git = modo in ("git", "subida")
    if modo == "git" and argumentos[1:] != ["prepared"]:
        return 0  # es la fase en la que se rechaza; en las demás no hay nada que decidir
    try:
        if not de_git:
            aviso = json.load(entrada)
        ajustes = json.loads((propia / "ajustes.json").read_text(encoding="utf-8"))
        textos = MENSAJES.get(ajustes.get("idioma"), textos)
        if de_git:
            reglas = _de_proyecto(ajustes, propia, os.getcwd()) if modo == "git" else Reglas({}, [])
            guardian = Guardian(reglas, Memoria(propia), ajustes["skills"], propia, modo, ajustes.get("idioma"))
            faltas = (guardian.transaccion if modo == "git" else guardian.subida)(entrada.read().splitlines(), os.getcwd())
            if faltas:
                print("\n".join(dict.fromkeys(faltas)), file=sys.stderr)
            return 1 if faltas else 0
        _claude(aviso, ajustes, propia, modo, salida)
        return 0
    except Exception as error:
        motivo = textos["averia"].format(error=f"{type(error).__name__}: {error}")
        if not de_git and aviso.get("hook_event_name") == "PreToolUse":
            _responder("deny", motivo, salida)
            return 0
        if aviso.get("hook_event_name") == "ConfigChange":
            _no_aplicar(salida)
            return 0
        print(motivo, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
