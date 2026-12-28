"""«En vivo»: lo que una sesión abierta en el panel está tocando, al momento.

Tres piezas:
- los ajustes de ganchos que viajan solo con esa sesión (`claude --settings`): cada herramienta
  de ficheros, cada orden de terminal, cada skill y cada fin de turno dejan una línea en un fichero
  de avisos (gancho.py);
- `Seguimiento`, que convierte esos avisos en archivos y skills con su estado. De una orden de
  terminal mira además qué ficheros cambiaron mientras corría. También dice lo que merece un aviso
  de escritorio: que la sesión espera a la persona, que ha acabado un turno largo o que un error lo ha cortado;
- `Vigia`, que relee los avisos y la transcripción de cada sesión abierta y avisa cuando cambia
  lo que se ve.
El contexto, el modelo y las skills cargadas salen de la transcripción, como en `sesiones`: los
ganchos no los traen. De ella salen también, al reanudar, los archivos de antes (`tocados_en`).
"""

import json
import os
import re
import secrets
import shlex
import stat
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

from managents import sesiones
from managents.gancho import ESPERAS
from managents.idioma import largo, t
from managents.informe import segundos_de

GANCHO = Path(__file__).with_name("gancho.py")
NOMBRAR = Path(__file__).with_name("nombrar.py")
RECORDAR = Path(__file__).with_name("recordar.py")
LINEA_DE_ESTADO = Path(__file__).with_name("linea_de_estado.py")
# Las únicas por las que se lanza el gancho. Las dos últimas preguntan a la persona: su final dice cuándo contestó.
HERRAMIENTAS = "Read|Edit|Write|NotebookEdit|Skill|Bash|AskUserQuestion|ExitPlanMode"
TURNO_LARGO = 60  # segundos de trabajo sin la persona a partir de los que se avisa de que un turno ha acabado
ACCIONES = {"Read": "leyendo", "Edit": "editando", "Write": "escribiendo", "NotebookEdit": "editando"}
DE_FICHEROS = re.compile(rb'"name": ?"(?:' + "|".join(ACCIONES).encode() + rb')"')
MINIMO_AHORA = 1.5  # segundos que un toque sigue «ahora», aunque una lectura dure milisegundos
ARCHIVOS_A_LA_VISTA = 60
CAMBIOS_MAXIMOS = 30  # de una orden de terminal: si cambia más sin nombrarlos (un `git switch`), no son ediciones
SALTO_DEL_RELOJ = 0.01  # segundos que la hora de un fichero puede ir por detrás de la del gancho
SKILLS_SIN_USAR = 3  # nombres de skills cargadas y sin usar que se enseñan
PAUSA = 0.4  # segundos entre dos vistazos del vigía
CADA_RELECTURA = 5  # segundos entre dos lecturas de una conversación que no está en una transcripción
CABEZA = 1_048_576  # bytes del principio de una transcripción: ahí está la lista de skills


def orden_de_nombrar(python=sys.executable):
    """La orden con la que la sesión se pone nombre, sin el nombre. La del permiso y la de sus instrucciones son la misma."""
    return shlex.join([str(python), "-I", "-S", str(NOMBRAR)])


def fichero_de_nombre(avisos):
    """Dónde deja su nombre la sesión que apunta en `avisos`, o el agente que apunta ahí sus afirmaciones. Vacío, ya lo
    tenía al abrirla: no hay que pedírselo."""
    return Path(avisos).with_suffix(".nombre")


def con_nombre(ajustes, fichero, python=sys.executable):
    """Los mismos ajustes de Claude Code, y lo que necesita la sesión para ponerse nombre: el gancho que se lo recuerda,
    dónde dejarlo (`fichero`) y el permiso para esa orden."""
    nombrar = orden_de_nombrar(python)
    recordar = shlex.join([str(python), "-I", "-S", str(RECORDAR), str(fichero), largo("ponerse-nombre", orden=nombrar).strip()])
    ganchos = dict(ajustes["hooks"])
    for suceso in ("SessionStart", "UserPromptSubmit"):
        ganchos[suceso] = [*ganchos.get(suceso, ()), {"hooks": [{"type": "command", "command": recordar}]}]
    return {
        **ajustes,
        "env": {"MANAGENTS_NOMBRE": str(fichero)},
        "permissions": {**ajustes.get("permissions", {}), "allow": [f"Bash({nombrar} *)"]},
        "hooks": ganchos,
    }


def ajustes(avisos, python=sys.executable, gancho=GANCHO, linea=None, cuota=None):
    """Ajustes de Claude Code con los ganchos que apuntan en `avisos` y lo que necesita para ponerse nombre.

    Con `linea` y `cuota`, también su línea de estado, que guarda en `cuota` lo que queda de la
    cuota de la suscripción."""
    orden = shlex.join([str(python), "-I", "-S", str(gancho), str(avisos)])
    siempre = [{"hooks": [{"type": "command", "command": orden}]}]
    por_herramienta = [{"matcher": HERRAMIENTAS, "hooks": [{"type": "command", "command": orden}]}]
    resultado = con_nombre({
        "hooks": {
            "SessionStart": siempre,
            "UserPromptSubmit": siempre,
            "PreToolUse": por_herramienta,
            "PostToolUse": por_herramienta,
            "PostToolUseFailure": por_herramienta,
            "PermissionRequest": siempre,
            "Stop": siempre,
            "StopFailure": siempre,
            "Notification": [{"matcher": "|".join(sorted(ESPERAS)), "hooks": siempre[0]["hooks"]}],
        }
    }, fichero_de_nombre(avisos), python)
    if linea is not None and cuota is not None:
        comando = shlex.join([str(python), "-I", "-S", str(linea), str(cuota), t("5 h {uso} % usado")])
        resultado["statusLine"] = {"type": "command", "command": comando}
    return resultado


def fichero_de_cuota(cache):
    """Dónde deja la línea de estado de Claude Code lo último que vio de la cuota."""
    return Path(cache) / "cuota" / "claude-code.json"


def preparar(cache, python=sys.executable, con_nombre=False):
    """Escribe los ajustes de una sesión que va a abrirse. Devuelve (ajustes, avisos). A la que ya tiene nombre
    (`con_nombre`) no se le pide que se ponga otro."""
    carpeta = Path(cache) / "vivo"
    carpeta.mkdir(parents=True, exist_ok=True)
    clave = secrets.token_hex(8)
    avisos = carpeta / f"{clave}.jsonl"
    fichero = carpeta / f"{clave}.json"
    avisos.touch()
    if con_nombre:
        fichero_de_nombre(avisos).touch()
    fichero.write_text(
        json.dumps(ajustes(avisos, python, linea=LINEA_DE_ESTADO, cuota=fichero_de_cuota(cache))), encoding="utf-8"
    )
    return fichero, avisos


def preparar_avisos(cache):
    """El fichero de avisos de una sesión que se lanza sin ajustes de Claude Code (OpenCode)."""
    carpeta = Path(cache) / "vivo"
    carpeta.mkdir(parents=True, exist_ok=True)
    avisos = carpeta / f"{secrets.token_hex(8)}.jsonl"
    avisos.touch()
    return avisos


def nombre_de_modelo(identificador):
    """`claude-opus-5-5` → «Opus 5.5». Sin fecha ni la marca de ventana larga."""
    if not isinstance(identificador, str):
        return ""
    partes = re.sub(r"\[[^\]]*\]$", "", identificador).removeprefix("claude-").split("-")
    palabras = " ".join(parte.capitalize() for parte in partes if parte.isalpha())
    numeros = ".".join(parte for parte in partes if parte.isdigit() and len(parte) < 4)
    return " ".join(trozo for trozo in (palabras, numeros) if trozo)


def rama_de(directorio):
    """Rama de git de la carpeta, leída de `.git/HEAD`; cadena vacía si no se sabe."""
    git = Path(directorio) / ".git"
    try:
        if git.is_file():  # un worktree: `gitdir: <ruta>`
            git = Path(directorio) / git.read_text(encoding="utf-8").split(":", 1)[1].strip()
        cabeza = (git / "HEAD").read_text(encoding="utf-8").strip()
    except (OSError, IndexError, UnicodeDecodeError):
        return ""
    if cabeza.startswith("ref: "):
        return cabeza.removeprefix("ref: ").removeprefix("refs/heads/")
    return cabeza[:8]  # cabeza suelta: el principio del commit


def repositorio_de(carpeta):
    """La carpeta con `.git` que contiene a `carpeta`, o None."""
    for una in (Path(carpeta), *Path(carpeta).parents):
        if (una / ".git").exists():
            return una
    return None


def cambio_de(ruta):
    """Cuándo se tocó por última vez un fichero, o se puso ahí; None si no hay o no es un fichero."""
    try:
        datos = os.lstat(ruta)
    except (OSError, ValueError):
        return None
    # La hora de cambio y no la de modificación: también se mueve con `mv` y `cp -p`, y no se puede fingir.
    return datos.st_ctime if stat.S_ISREG(datos.st_mode) else None


def ficheros_de(repositorio):
    """{ruta: cuándo cambió} de lo que git sigue o podría seguir ahí. Vacío si git no contesta."""
    orden = ["git", "-c", "core.fsmonitor=false", "-C", str(repositorio), "ls-files", "-coz", "--exclude-standard"]
    try:
        hecho = subprocess.run(
            orden, stdin=subprocess.DEVNULL, capture_output=True, timeout=5, env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    rutas = (os.path.join(repositorio, os.fsdecode(relativa)) for relativa in hecho.stdout.split(b"\0") if relativa)
    return {ruta: cuando for ruta in rutas if (cuando := cambio_de(ruta)) is not None}


def tocados_en(transcripcion):
    """[(herramienta, ruta, cuándo, si lo creó)] de lo que ya leyó y editó una conversación, por orden.

    Solo lo de sus herramientas de ficheros y que salió bien: de una orden de terminal no consta qué cambió."""
    pedidos, tocados = {}, []
    try:
        with open(transcripcion, "rb") as fichero:
            for linea in fichero:
                pide = b'"tool_use"' in linea and DE_FICHEROS.search(linea)
                if not pide and not (pedidos and b'"tool_result"' in linea):
                    continue
                try:
                    entrada = json.loads(linea)
                except ValueError:
                    continue
                mensaje = entrada.get("message") if isinstance(entrada, dict) and not entrada.get("isSidechain") else None
                partes = mensaje.get("content") if isinstance(mensaje, dict) else None
                for parte in partes if isinstance(partes, list) else []:
                    if not isinstance(parte, dict):
                        continue
                    if parte.get("type") == "tool_use" and parte.get("name") in ACCIONES:
                        datos = parte.get("input") if isinstance(parte.get("input"), dict) else {}
                        ruta = datos.get("file_path") or datos.get("notebook_path")
                        cuando = segundos_de(entrada.get("timestamp"))
                        if isinstance(ruta, str) and cuando is not None:
                            pedidos[parte.get("id")] = (parte["name"], ruta, cuando)
                    elif parte.get("type") == "tool_result":
                        pedido = pedidos.pop(parte.get("tool_use_id"), None)
                        if pedido and not parte.get("is_error"):
                            hecho = entrada.get("toolUseResult")
                            tocados.append((*pedido, isinstance(hecho, dict) and hecho.get("type") == "create"))
    except OSError:
        return []  # nueva: aún no tiene transcripción
    return tocados


class Seguimiento:
    """Archivos y skills que una sesión ha tocado desde que se abrió en el panel, y los archivos de antes (`recordar`)."""

    def __init__(self, raiz):
        self.raiz = Path(raiz)
        self.sesion = None  # la sesión que avisa (Claude Code u OpenCode): cambia con `/clear`
        self.trabajando = False  # hay un turno en marcha
        self._archivos = {}  # ruta → lecturas, ediciones, creado, ultimo, accion, en_vuelo
        self._en_marcha = {}  # órdenes de terminal sin acabar: identificador → su primer apunte
        self._conocidos = {}  # repositorio → ficheros que había la última vez que se miró
        if repositorio := repositorio_de(self.raiz):
            self._conocidos[repositorio] = set(ficheros_de(repositorio))
        self._skills = {}  # nombre → veces, ultimo
        self._ordenes = {}  # órdenes con «/» de la persona: cuentan si son una skill cargada
        self._skill_del_turno = None
        # Lo que traen los avisos de una herramienta sin transcripción que leer (OpenCode).
        self.contexto = None
        self.modelo = ""
        self._al_empezar = None
        self._desde = None  # cuándo hizo algo la persona por última vez en este turno
        self._esperando = False  # a que la persona conteste
        self._pedidas = set()  # herramientas que han pedido permiso y no se sabe si ya lo tienen
        self._sucesos = []

    @property
    def aumento(self):
        """Lo que ha crecido el contexto en el último turno; None si no se sabe o ha bajado."""
        if self.contexto is None or self._al_empezar is None or self.contexto < self._al_empezar:
            return None
        return self.contexto - self._al_empezar

    def recordar(self, tocados, contexto=None, modelo=""):
        """Lo que la conversación tocó antes de reanudarla (`tocados_en`) y, si no hay transcripción de la que leerlos,
        el contexto y el modelo con los que se quedó."""
        self.contexto, self.modelo = contexto, modelo
        for herramienta, ruta, cuando, creado in tocados:
            archivo = self._archivo(ruta)
            archivo.update(accion=ACCIONES[herramienta], ultimo=max(archivo["ultimo"], cuando), antes=True)
            if herramienta == "Read":
                archivo["lecturas"] += 1
            else:
                archivo["ediciones"] += 1
                archivo["contado"] = max(archivo["contado"], cuando)
                archivo["creado"] = archivo["creado"] or creado

    def sucesos(self):
        """Lo ocurrido desde la última vez que se preguntó, cada cosa con su `que`:
        - `espera`, a la persona; `para` es la herramienta que pide permiso o pregunta, o None si no es seguro cuál;
        - `turno`, uno largo ha acabado; `segundos` y `archivos` cambiados, desde lo último que hizo la persona;
        - `cortado`, lo ha matado un error; `error` es su clase, como la llama Claude Code, o None.
        """
        ocurrido, self._sucesos = self._sucesos, []
        return ocurrido

    def _cronometrar(self, suceso, momento, herramienta=None, error=None):
        if suceso in ("despues", "fallo"):
            self._pedidas.discard(herramienta)
        elif suceso in ("peticion", "inicio", "fin", "cortado"):
            self._pedidas.clear()
        if suceso == "espera":
            self._esperando = True
            # Con dos pedidas a la vez no se sabe cuál está en la pantalla: mejor no decirlo que decir la otra.
            (para,) = self._pedidas if len(self._pedidas) == 1 else (None,)
            self._pedidas.clear()
            self._sucesos.append({"que": "espera", "para": herramienta or para})
        elif suceso == "permiso":
            self._pedidas.add(herramienta)
        elif suceso == "peticion" or (self._esperando and suceso in ("antes", "despues", "fallo", "contesta")):
            self._desde, self._esperando = momento, False
        elif suceso in ("inicio", "fin", "cortado"):
            if suceso == "cortado":  # también uno corto: nadie va a seguirlo si no se entera la persona
                self._sucesos.append({"que": "cortado", "error": error})
            if suceso == "fin" and self._desde is not None and momento - self._desde > TURNO_LARGO:
                cambiados = sum(1 for archivo in self._archivos.values() if archivo["contado"] >= self._desde)
                self._sucesos.append({"que": "turno", "segundos": momento - self._desde, "archivos": cambiados})
            self._desde, self._esperando = None, False

    def apuntar(self, apunte):
        suceso = apunte.get("s")
        momento = apunte.get("t") if isinstance(apunte.get("t"), (int, float)) else 0
        if sesiones.es_id(apunte.get("sesion")) or sesiones.es_id_de_opencode(apunte.get("sesion")):
            self.sesion = apunte["sesion"]
        herramienta, error = (apunte.get(clave) if isinstance(apunte.get(clave), str) else None for clave in ("h", "error"))
        self._cronometrar(suceso, momento, herramienta, error)
        if suceso == "inicio":
            # Conversación nueva: aún no ha tocado nada. OpenCode no dice «clear» (es un `/new`), pero solo avisa de las que nacen.
            if apunte.get("origen") == "clear" or sesiones.es_id_de_opencode(apunte.get("sesion")):
                self._archivos.clear()
                self._en_marcha.clear()
                self._skills.clear()
                self._ordenes.clear()
                self._skill_del_turno = None
                self.contexto = self._al_empezar = None
            self.trabajando = False
        elif suceso == "uso":
            if isinstance(apunte.get("contexto"), int) and apunte["contexto"] > 0:
                self.contexto = apunte["contexto"]
            if isinstance(apunte.get("modelo"), str):
                self.modelo = apunte["modelo"]
        elif suceso == "peticion":
            self.trabajando = True
            self._al_empezar = self.contexto
            if isinstance(apunte.get("orden"), str) and apunte["orden"]:
                self._usar(self._ordenes, apunte["orden"], momento)
        elif suceso in ("fin", "cortado"):
            # Lo que no avisó de su final (una herramienta denegada) no se queda «ahora» para siempre.
            self.trabajando = False
            self._skill_del_turno = None
            self._en_marcha.clear()
            for archivo in self._archivos.values():
                archivo["en_vuelo"].clear()
        elif suceso in ("antes", "despues", "fallo"):
            self.trabajando = True
            if apunte.get("h") == "Skill":
                if suceso == "despues" and isinstance(apunte.get("skill"), str) and apunte["skill"]:
                    self._usar(self._skills, apunte["skill"], momento)
                    self._skill_del_turno = apunte["skill"]
            elif apunte.get("h") == "Bash":
                self._ordenar(suceso, apunte, momento)
            elif apunte.get("h") in ACCIONES and isinstance(apunte.get("ruta"), str) and apunte["ruta"]:
                self._tocar(suceso, apunte, momento)

    @staticmethod
    def _usar(registro, nombre, momento):
        uso = registro.setdefault(nombre, {"veces": 0, "ultimo": 0})
        uso["veces"] += 1
        uso["ultimo"] = max(uso["ultimo"], momento)

    def _ordenar(self, suceso, apunte, momento):
        """Una orden de terminal: lo que cambió mientras corría es editado; lo demás que nombra, leído.

        Se cuenta al acabar, y también si falla: puede haber tocado algo antes."""
        clave = apunte.get("id")
        if suceso == "antes":
            self._en_marcha[clave] = apunte
            return
        principio = self._en_marcha.pop(clave, None)
        if principio is None:
            return
        # Ponerse nombre es cosa de ManAgents: su guion no es un fichero del trabajo.
        habia, hay = ([ruta for ruta in uno.get("rutas") or [] if ruta != str(NOMBRAR)] for uno in (principio, apunte))
        desde = principio.get("t", momento) - SALTO_DEL_RELOJ
        nombrados = {ruta: cambio_de(ruta) for ruta in (*habia, *hay)}
        tocados = {ruta: ruta not in habia for ruta, cuando in nombrados.items() if cuando and desde <= cuando <= momento}
        sin_nombrar = {}
        carpetas = [*(principio.get("carpetas") or []), *(apunte.get("carpetas") or [])]
        for repositorio in {repositorio_de(carpeta) for carpeta in carpetas} - {None}:
            ficheros = ficheros_de(repositorio)
            conocidos = self._conocidos.get(repositorio, ficheros)
            self._conocidos[repositorio] = set(ficheros)
            for ruta, cuando in ficheros.items():
                if ruta not in nombrados and desde <= cuando <= momento:
                    sin_nombrar[ruta], nombrados[ruta] = ruta not in conocidos, cuando
        if len(sin_nombrar) <= CAMBIOS_MAXIMOS:
            tocados |= sin_nombrar
        for ruta, nuevo in tocados.items():
            archivo = self._archivo(ruta)
            if nombrados[ruta] <= archivo["contado"]:
                continue  # el mismo cambio, ya contado con otra herramienta que iba a la vez
            archivo.update(accion="editando", ultimo=max(archivo["ultimo"], momento), contado=nombrados[ruta])
            archivo["ediciones"] += 1
            archivo["creado"] = archivo["creado"] or nuevo
        for ruta in habia:
            if ruta not in tocados and nombrados[ruta] is not None:
                archivo = self._archivo(ruta)
                archivo.update(accion="leyendo", ultimo=max(archivo["ultimo"], momento))
                archivo["lecturas"] += 1

    def _archivo(self, ruta):
        """El apunte de un fichero que se toca. `contado`: hasta cuándo están contados sus cambios."""
        vacio = {"lecturas": 0, "ediciones": 0, "creado": False, "ultimo": 0, "accion": "", "en_vuelo": {}, "contado": 0}
        archivo = self._archivos.setdefault(ruta, vacio)
        archivo["antes"] = False
        return archivo

    def _tocar(self, suceso, apunte, momento):
        herramienta = apunte["h"]
        archivo = self._archivo(apunte["ruta"])
        clave = apunte.get("id") or herramienta
        if suceso == "antes":
            archivo["en_vuelo"][clave] = bool(apunte.get("nuevo"))
            archivo["accion"] = ACCIONES[herramienta]
            archivo["ultimo"] = max(archivo["ultimo"], momento)
            return
        era_nuevo = archivo["en_vuelo"].pop(clave, False)
        if suceso == "fallo":
            return
        archivo["accion"] = ACCIONES[herramienta]
        archivo["ultimo"] = max(archivo["ultimo"], momento)
        if herramienta == "Read":
            archivo["lecturas"] += 1
        else:
            archivo["ediciones"] += 1
            archivo["contado"] = max(archivo["contado"], momento)
            archivo["creado"] = archivo["creado"] or era_nuevo

    def _relativa(self, ruta):
        ruta = Path(ruta)
        for base, prefijo in ((self.raiz, ""), (Path.home(), "~/")):
            try:
                return prefijo + ruta.relative_to(base).as_posix()
            except ValueError:
                continue
        return str(ruta)

    def archivos(self, ahora):
        """Los que se tocan ahora, primero; después, por último toque."""
        lista = []
        for ruta, archivo in self._archivos.items():
            if not (archivo["lecturas"] or archivo["ediciones"] or archivo["en_vuelo"]):
                continue  # solo se intentó (denegado o fallido): no cuenta como tocado
            if archivo["ediciones"]:
                estado = "creado" if archivo["creado"] else "editado"
            elif archivo["lecturas"]:
                estado = "leido"
            else:
                estado = "leido" if archivo["accion"] == "leyendo" else "editado"
            lista.append(
                {
                    "ruta": self._relativa(ruta),
                    "estado": estado,
                    "veces": archivo["lecturas"] if estado == "leido" else archivo["ediciones"],
                    "ultimo": archivo["ultimo"],
                    "ahora": bool(archivo["en_vuelo"]) or ahora - archivo["ultimo"] < MINIMO_AHORA,
                    "accion": archivo["accion"],
                    "antes": archivo["antes"],
                }
            )
        lista.sort(key=lambda archivo: (not archivo["ahora"], -archivo["ultimo"], archivo["ruta"]))
        return lista

    def skills(self, cargadas=()):
        """Las usadas: con la herramienta Skill o con una orden «/» que sea una skill cargada."""
        usos = {nombre: dict(uso) for nombre, uso in self._skills.items()}
        for nombre, uso in self._ordenes.items():
            if nombre in cargadas:
                junto = usos.setdefault(nombre, {"veces": 0, "ultimo": 0})
                junto["veces"] += uso["veces"]
                junto["ultimo"] = max(junto["ultimo"], uso["ultimo"])
        lista = [
            {"nombre": nombre, "veces": uso["veces"], "ultimo": uso["ultimo"], "ahora": nombre == self._skill_del_turno}
            for nombre, uso in usos.items()
        ]
        lista.sort(key=lambda skill: (not skill["ahora"], -skill["ultimo"], skill["nombre"]))
        return lista


def _es_peticion(entrada):
    """Una entrada `user` que es lo que escribió la persona, no el resultado de una herramienta."""
    if entrada.get("isSidechain") or entrada.get("isMeta"):
        return False
    mensaje = entrada.get("message")
    contenido = mensaje.get("content") if isinstance(mensaje, dict) else None
    if isinstance(contenido, str):
        return True
    if not isinstance(contenido, list):
        return False
    tipos = {parte.get("type") for parte in contenido if isinstance(parte, dict)}
    return "text" in tipos and "tool_result" not in tipos


class Transcripcion:
    """Contexto, modelo y skills cargadas de una sesión. Tras la primera vez, lee solo lo nuevo."""

    def __init__(self, ruta):
        self.ruta = Path(ruta)
        self.contexto = None  # tokens del último turno, como en la lista de sesiones
        self.compactada = False  # y sin respuestas desde entonces: `contexto` es un mínimo
        self.modelo = ""
        self.rama = ""
        self.cargadas = []
        self._al_empezar = None  # contexto que había cuando la persona escribió por última vez
        self._leido = None  # hasta dónde se ha leído; None si aún no se ha encontrado el fichero

    @property
    def aumento(self):
        """Lo que ha crecido el contexto en el último turno; None si no se sabe o ha bajado."""
        if self.contexto is None or self._al_empezar is None or self.contexto < self._al_empezar:
            return None
        return self.contexto - self._al_empezar

    def leer(self):
        try:
            tamano = self.ruta.stat().st_size
        except OSError:
            return
        if self._leido is None:
            self._primera(tamano)
        elif tamano < self._leido:  # el fichero se ha rehecho: se empieza de nuevo
            self.__init__(self.ruta)
            self._primera(tamano)
        elif tamano > self._leido:
            with open(self.ruta, "rb") as fichero:
                fichero.seek(self._leido)
                self._lineas(fichero.read(tamano - self._leido))

    def _primera(self, tamano):
        """La lista de skills está al principio; el contexto, al final. Lo de en medio no se lee, salvo que al final
        no haya ningún turno: tras compactar, lo que Claude Code vuelve a adjuntar puede llenarlo."""
        if tamano <= CABEZA + sesiones.VENTANA:
            with open(self.ruta, "rb") as fichero:
                self._leido = 0
                self._lineas(fichero.read(tamano))
            return
        with open(self.ruta, "rb") as fichero:
            for linea in fichero.read(CABEZA).split(b"\n")[:-1]:
                if b"skill_listing" in linea or b'"model"' in linea:
                    self._entrada(linea, solo_adjuntos=True)
            cuanto = sesiones.VENTANA
            while True:
                fichero.seek(tamano - cuanto)
                cola = fichero.read(cuanto)
                self._leido = tamano - cuanto + cola.find(b"\n") + 1  # desde una línea entera
                self._lineas(cola[cola.find(b"\n") + 1 :])
                if self.contexto is not None or cuanto >= min(tamano, sesiones.VENTANA_MAXIMA):
                    return
                cuanto = min(4 * cuanto, tamano)

    def _lineas(self, datos):
        """Atiende las líneas enteras de `datos`; una a medio escribir se deja para la próxima."""
        completo = datos.rfind(b"\n") + 1
        self._leido += completo
        for linea in datos[:completo].split(b"\n"):
            if linea.strip():
                self._entrada(linea)

    def _entrada(self, linea, solo_adjuntos=False):
        try:
            entrada = json.loads(linea)
        except ValueError:
            return
        if not isinstance(entrada, dict):
            return
        tipo = entrada.get("type")
        if tipo == "attachment":
            adjunto = entrada.get("attachment")
            adjunto = adjunto if isinstance(adjunto, dict) else {}
            if adjunto.get("type") == "skill_listing":
                nombres = [nombre for nombre in adjunto.get("names") or [] if isinstance(nombre, str)]
                if adjunto.get("isInitial"):
                    self.cargadas = nombres
                else:
                    self.cargadas = self.cargadas + [nombre for nombre in nombres if nombre not in self.cargadas]
            elif adjunto.get("type") == "model":
                identidad = adjunto.get("identity")
                identidad = identidad if isinstance(identidad, dict) else {}
                nombre = identidad.get("marketingName")
                self.modelo = nombre if isinstance(nombre, str) and nombre else nombre_de_modelo(identidad.get("modelId"))
        elif solo_adjuntos:
            return
        elif tipo == "assistant":
            contexto = sesiones.contexto_de(entrada)
            if contexto:
                self.contexto, self.compactada = contexto, False
                self.rama = entrada.get("gitBranch") or self.rama
                modelo = entrada["message"].get("model")
                if isinstance(modelo, str) and modelo.startswith("claude-"):
                    self.modelo = nombre_de_modelo(modelo)
        elif sesiones.es_compactacion(entrada):
            self.contexto, self.compactada, self._al_empezar = sesiones.contexto_tras_compactar(entrada), True, None
        elif tipo == "user" and _es_peticion(entrada):
            self._al_empezar = None if self.compactada else self.contexto  # desde un mínimo no se sabe cuánto crece


class _Seguida:
    """Una sesión abierta: sus ficheros, lo leído de ellos y lo último que se publicó."""

    def __init__(self, avisos, ajustes, raiz, transcripciones, sesion, aviso, antes=None, releer=None):
        self.avisos = Path(avisos)
        self.ajustes = Path(ajustes) if ajustes else None
        self.fichero_de_nombre = fichero_de_nombre(avisos)
        self.nombrada = None  # qué fichero de nombre se leyó por última vez
        self.raiz = Path(raiz)
        self.transcripciones = Path(transcripciones) if transcripciones is not None else None
        self.sesion = sesion  # la que se abrió; los avisos pueden traer otra (tras `/clear`)
        self.aviso = aviso
        self.seguimiento = Seguimiento(raiz)
        if self.transcripciones is not None and sesion:
            self.seguimiento.recordar(tocados_en(self.transcripciones / f"{sesion}.jsonl"))
        elif antes:
            contexto, modelo, tocados = antes
            self.seguimiento.recordar(tocados, contexto, modelo)
        self.releer = releer
        self.releida = None  # cuándo, por última vez
        self.transcripcion = None
        self.leido = 0
        self.publicado = None

    def leer(self):
        try:
            with open(self.avisos, "rb") as fichero:
                fichero.seek(self.leido)
                datos = fichero.read()
        except OSError:
            datos = b""
        completo = datos.rfind(b"\n") + 1
        self.leido += completo
        for linea in datos[:completo].split(b"\n"):
            try:
                apunte = json.loads(linea)
            except ValueError:
                continue
            if isinstance(apunte, dict):
                self.seguimiento.apuntar(apunte)

        sesion = self.seguimiento.sesion or self.sesion
        if self.transcripciones is not None and sesion and (self.transcripcion is None or self.transcripcion.ruta.stem != sesion):
            self.transcripcion = Transcripcion(self.transcripciones / f"{sesion}.jsonl")
        if self.transcripcion:
            self.transcripcion.leer()

    def poner_al_dia(self, ahora):
        """El contexto y el modelo de una conversación que nadie avisa de cómo va, vueltos a leer cada tanto. Si no se
        puede, se queda lo último que se supo."""
        if self.releer is None:
            return
        if self.releida is None:  # recién abierta: `antes` es de ahora mismo
            self.releida = ahora
        if ahora - self.releida < CADA_RELECTURA:
            return
        self.releida = ahora
        contexto, modelo, _ = self.releer() or (None, "", [])
        if contexto is not None:
            self.seguimiento.contexto, self.seguimiento.modelo = contexto, modelo

    def resumen(self, ahora):
        seguimiento = self.seguimiento
        transcripcion = self.transcripcion or Transcripcion(Path("/nada") / "ninguna.jsonl")
        archivos = seguimiento.archivos(ahora)
        usadas = seguimiento.skills(transcripcion.cargadas)
        nombres = {skill["nombre"] for skill in usadas}
        sin_usar = [nombre for nombre in transcripcion.cargadas if nombre not in nombres]
        return {
            "sesion": seguimiento.sesion or self.sesion,
            # Sin transcripción (OpenCode), el contexto y el modelo vienen de los propios avisos.
            "contexto": transcripcion.contexto if transcripcion.contexto is not None else seguimiento.contexto,
            "compactada": transcripcion.compactada,
            "aumento": transcripcion.aumento if transcripcion.contexto is not None else seguimiento.aumento,
            "aviso": self.aviso,
            "modelo": transcripcion.modelo or seguimiento.modelo,
            "rama": rama_de(self.raiz) or transcripcion.rama,
            "trabajando": seguimiento.trabajando,
            # None: la herramienta no avisa de sus skills (OpenCode), no que no haya ninguna.
            "skills": None if self.transcripciones is None else {
                "cargadas": len(transcripcion.cargadas),
                "usadas": usadas,
                "otras": sin_usar[:SKILLS_SIN_USAR],
            },
            "archivos": {
                "editados": sum(archivo["estado"] != "leido" for archivo in archivos),
                "leidos": sum(archivo["estado"] == "leido" for archivo in archivos),
                "lista": archivos[:ARCHIVOS_A_LA_VISTA],
            },
        }

    def nombre_nuevo(self):
        """El nombre que se ha puesto la sesión desde la última vez, o None."""
        try:
            estado = self.fichero_de_nombre.stat()
            cual = (estado.st_ino, estado.st_mtime_ns)
            if cual == self.nombrada:
                return None
            self.nombrada = cual
            return self.fichero_de_nombre.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    def borrar(self):
        for fichero in (self.avisos, self.ajustes, self.fichero_de_nombre):
            if fichero:
                fichero.unlink(missing_ok=True)


class Vigia:
    """Sigue las sesiones abiertas en el panel y avisa cuando cambia lo que se ve de alguna.

    `publicar(identificador, resumen)` devuelve falso si esa terminal ya no está: se deja de seguir.
    `avisar(identificador, suceso)` recibe lo que merece un aviso de escritorio (`Seguimiento.sucesos`).
    `nombrar(identificador, nombre)`, el nombre que se pone la propia sesión (nombrar.py).
    El hilo arranca con la primera sesión; `paso` hace lo mismo que el hilo, de una vez.
    """

    def __init__(self, publicar, reloj=time.time, pausa=PAUSA, avisar=None, nombrar=None):
        self._publicar = publicar
        self._nombrar = nombrar or (lambda identificador, nombre: None)
        self._avisar = avisar or (lambda identificador, suceso: None)
        self._reloj = reloj
        self._pausa = pausa
        self._cerrojo = threading.Lock()  # el registro de seguidas
        self._turno = threading.Lock()  # un solo vistazo a la vez
        self._seguidas = {}
        self._hilo = None
        self._fin = threading.Event()

    def seguir(self, identificador, avisos, raiz, transcripciones, ajustes=None, sesion=None, aviso=150_000, antes=None, releer=None):
        """Empieza a seguir una terminal recién abierta y publica ya su primera foto. `antes`: lo que ya había en la
        conversación, (contexto, modelo, tocados), si la herramienta no deja transcripciones de las que leerlo; `releer`,
        lo que lo da otra vez (o None), si tampoco va a haber avisos."""
        seguida = _Seguida(avisos, ajustes, raiz, transcripciones, sesion, aviso, antes, releer)
        with self._cerrojo:
            self._seguidas[identificador] = seguida
            if self._hilo is None and self._pausa:
                self._hilo = threading.Thread(target=self._vigilar, name="vigia-en-vivo", daemon=True)
                self._hilo.start()
        self._mirar(identificador, seguida)

    def soltar(self, identificador):
        """Deja de seguirla y borra sus ficheros. No pasa nada si ya no se seguía."""
        with self._cerrojo:
            seguida = self._seguidas.pop(identificador, None)
        if seguida:
            seguida.borrar()

    def paso(self):
        with self._cerrojo:
            seguidas = list(self._seguidas.items())
        for identificador, seguida in seguidas:
            self._mirar(identificador, seguida)

    def parar(self):
        self._fin.set()
        with self._cerrojo:
            seguidas = list(self._seguidas)
        for identificador in seguidas:
            self.soltar(identificador)

    def _mirar(self, identificador, seguida):
        # Se publica sin soltar el turno: dos vistazos seguidos no pueden llegar cambiados de orden.
        with self._turno:
            seguida.leer()
            seguida.poner_al_dia(self._reloj())
            for suceso in seguida.seguimiento.sucesos():
                try:
                    self._avisar(identificador, suceso)
                except Exception:  # un aviso que no sale no deja sin «En vivo»
                    traceback.print_exc()
            resumen = seguida.resumen(self._reloj())
            if resumen != seguida.publicado:
                seguida.publicado = resumen
                if not self._publicar(identificador, resumen):
                    self.soltar(identificador)
                    return
            # Después de publicar: si la conversación es otra, el nombre es ya el suyo.
            nombre = seguida.nombre_nuevo()
            if nombre:
                try:
                    self._nombrar(identificador, nombre)
                except Exception:  # un nombre que no se puede poner no deja sin «En vivo»
                    traceback.print_exc()

    def _vigilar(self):
        while not self._fin.wait(self._pausa):
            try:
                self.paso()
            except Exception:
                traceback.print_exc()
