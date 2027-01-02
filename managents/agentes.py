"""Agente autónomo: una sesión de Claude Code en segundo plano que toma una tarea `#auto`.

Trabaja en su propio worktree (`claude --bg -w`), con las reglas del agente añadidas al resumen
de arranque y un tope de tiempo que vigila systemd aunque se cierre el panel. El panel lanza,
lista, para, enseña lo que hizo (el registro y el informe de `managents/informe.py`, para el que el
agente deja sus afirmaciones con su prueba) y borra (`claude rm`, sin perder commits que no estén ya
en otra rama): revisar y mezclar la rama queda a mano.
"""

import contextlib
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import sys
import threading
import time
import unicodedata
from concurrent.futures import Future
from datetime import datetime, timezone
from pathlib import Path

from managents import aislamiento, boveda, informe, reglas, servicios, sesiones, vivo
from managents.herramientas.base import FalloDeHerramienta, NoEstaInstalada
from managents.idioma import largo, marca, t
from managents.tope import temporizadores as temporizadores_de_tope
from managents.tope import unidad as unidad_de_tope

HERRAMIENTA = "Claude Code"
LARGO_DEL_TITULO = 60
LARGO_DE_LA_HUELLA = 6
CLAUDE_DE_MENTIRA = "claude-de-mentira"  # el ejecutable de la demostración, que a lanzar un agente contesta que no puede
LISTA_RECIENTE = 2  # segundos que vale la última lista para quien solo mira: menos de lo que tarda una página en volver a preguntar
ESPERA_DE_LANZAMIENTO = 30  # segundos; `claude --bg` vuelve en uno o dos
VENTANA_DE_REGISTRO = 8 * sesiones.VENTANA  # las transcripciones llevan líneas muy largas
# Lo que `claude agents` llama `state`. «stopped» es una sesión parada (a mano o por el tope); a
# veces también una que ya había acabado su turno: el servidor lo distingue con la transcripción
# (`Panel._agentes`, `informe.Transcripcion.turno_acabado`). «failed» es una que se paró por un fallo: la API rechazó su turno (sigue
# con proceso, sin hacer nada), se cayó tres veces seguidas o se cayó a la vez que el servicio de fondo, como al apagar el equipo.
# No se recupera sola, y pararla después no cambia su estado (visto en la 2.1.358).
ESTADOS = {"working": "trabajando", "blocked": "esperando", "done": "terminado", "stopped": "parado", "failed": "parado"}
# Entre qué modelos se elige al lanzar: el nombre corto que entiende `claude --model` (siempre
# el último de cada familia), cómo se enseña y para qué sirve. Lista cerrada: del navegador
# solo llega una de estas claves.
MODELOS = {
    "fable": ("Fable", marca("El más capaz, y el que más gasta")),
    "opus": ("Opus", marca("Muy capaz, para tareas difíciles")),
    "sonnet": ("Sonnet", marca("Equilibrado: basta para la mayoría de las tareas")),
    "haiku": ("Haiku", marca("El más rápido y barato, para tareas sencillas")),
}

_ID = re.compile(r"[0-9a-f]{8}")
_DESCARTAR = re.compile(r"--discard-unpushed ([0-9a-f]{7,64}@[0-9A-Za-z_-]{1,128})")
_WORKTREE = re.compile(r"/\.claude/worktrees/(auto-[^/]+)")
_LANZADO = re.compile(r"^backgrounded · ([0-9a-f]{8})\b", re.MULTILINE)
_ETIQUETA = re.compile(r"(^|\s)#(auto|revisar)\b")
_CLAVES_DE_RESUMEN = ("command", "file_path", "path", "pattern", "url", "description", "prompt")


class Fallo(FalloDeHerramienta):
    """Algo que no ha salido, con el motivo en palabras para quien mira el panel."""


class SinRespuesta(Fallo):
    """Una orden que se cortó por tiempo: no se sabe si llegó a hacer lo que se le pidió."""


_CARPETA_SIN_CONFIANZA = re.compile(r"Added folder not trusted: (\S+?)\.? ")


def explicar(resultado):
    """El motivo de un lanzamiento fallido; los que tienen arreglo conocido, en español y con la indicación."""
    texto = " ".join(f"{resultado.error or ''} {resultado.salida or ''}".split())
    sin_confianza = _CARPETA_SIN_CONFIANZA.search(texto)
    if sin_confianza:
        carpeta = sin_confianza.group(1)
        return t(
            "Claude Code no se fía todavía de la carpeta {carpeta}, y el agente la necesita para marcar su tarea. "
            "Ábrela una vez a mano y acepta el aviso de confianza: `cd {carpeta} && claude`, acepta, "
            "sal con /exit y vuelve a lanzar el agente.", carpeta=carpeta)
    return servicios.motivo(resultado)


def titulo(texto):
    """La tarea sin etiquetas ni puntero al repo, recortada para nombrar la sesión."""
    limpio = " ".join(_ETIQUETA.sub("", texto.split(" → ")[0]).replace("`", "").split())
    if len(limpio) > LARGO_DEL_TITULO:
        limpio = limpio[: LARGO_DEL_TITULO - 1].rstrip() + "…"
    return limpio


def _worktree_de_antes(texto):
    """El nombre sin huella, que era el entero hasta que se vio que dos tareas que empiezan igual lo compartían."""
    llano = unicodedata.normalize("NFKD", titulo(texto)).encode("ascii", "ignore").decode()
    trozo = re.sub(r"[^a-z0-9]+", "-", llano.lower()).strip("-")[:40].strip("-")
    return f"auto-{trozo or 'tarea'}"


def _huella(texto):
    """De la tarea entera, sin recortar, menos lo que puede cambiar con su agente ya lanzado: las etiquetas y el puntero al
    repo, que va entre comillas de código (en «Pasar de A → B» la flecha es parte de la tarea)."""
    entera = " ".join(_ETIQUETA.sub("", texto.split(" → `")[0]).split())
    return hashlib.sha256(unicodedata.normalize("NFC", entera).encode()).hexdigest()[:LARGO_DE_LA_HUELLA]


def worktree(texto):
    """Nombre del worktree de una tarea: lo que se puede leer de su título y su huella, que la distingue de las demás."""
    return f"{_worktree_de_antes(texto)}-{_huella(texto)}"


def rama_de_tarea(texto):
    """La rama en la que trabaja el agente de una tarea, sea de la herramienta que sea."""
    return f"worktree-{worktree(texto)}"


def rama_de_antes(texto):
    """La que le tocaba a la tarea sin huella: puede haber agentes e informes de entonces."""
    return f"worktree-{_worktree_de_antes(texto)}"


def tareas_posibles(rama, nombre, lineas):
    """De qué tareas puede ser lo hecho en `rama` para la que se titulaba `nombre`; cada una, por su `rama_de_tarea`.

    `lineas` son las primeras líneas de las que hay. Con huella es una o ninguna. Una rama de antes puede dar varias, y
    entonces no se sabe de cuál es: quien pregunta no elige."""
    if rama in map(rama_de_tarea, lineas):
        return {rama}
    return {
        rama_de_tarea(linea) for linea in lineas
        if nombre in (None, titulo(linea)) and (not rama or rama == rama_de_antes(linea))
    }


def _prefijo(proyecto):
    return f"auto · {proyecto} · "


def nombre_de_sesion(proyecto, texto):
    return _prefijo(proyecto) + titulo(texto)


def rama_de(nombre, proyecto, carpeta=None):
    """Rama en la que trabaja una sesión lanzada por ManAgents; None si la sesión no es suya. La dice su carpeta, que es
    su worktree. Antes de Claude Code 2.1.353 era la del repo: del nombre de la sesión solo se deduce la de antes, porque
    lleva el título recortado (la de verdad la tiene su apunte: `informe.rama_apuntada`)."""
    if not nombre.startswith(_prefijo(proyecto)):
        return None
    suyo = _WORKTREE.search(str(carpeta or ""))
    return f"worktree-{suyo.group(1)}" if suyo else rama_de_antes(nombre[len(_prefijo(proyecto)) :])


def instrucciones(proyecto, configuracion, tarea, rutas=None):
    """Lo que se añade a las instrucciones de la sesión: el resumen de arranque y las reglas.
    `rutas` son las de sus afirmaciones y su informe (`informe.rutas`); si no se dan, las de ahora."""
    afirmaciones, _ = rutas or informe.rutas(
        proyecto.notas, configuracion.datos, proyecto.nombre, worktree(tarea.primera), datetime.now()
    )
    reglas = boveda.leer(configuracion.boveda / "Agente" / "Reglas.md")
    lecciones = boveda.lecciones_de(configuracion.boveda)
    resumen = boveda.construir_resumen(proyecto.nombre, proyecto.notas, reglas, configuracion.tope_resumen, lecciones)
    return (
        resumen.rstrip()
        + "\n\n"
        + largo(
            "reglas-del-agente",
            tareas=proyecto.notas / "Tareas.md",
            bitacora=proyecto.notas / "Bitacora.md",
            rama=rama_de_tarea(tarea.primera),
            tope=configuracion.tope_agente,
            afirmaciones=afirmaciones,
        )
        + (f"\n{t('## Lo que lleva debajo tu tarea')}\n\n{tarea.debajo}\n" if tarea.debajo else "")
    )


def opciones_de_modelo(configuracion):
    """Lo que el panel ofrece al lanzar; `id` None es el de la configuración. Sin uno en la
    configuración no sale ninguno marcado: se elige por su nombre, no «el que use Claude Code»."""
    fijado = configuracion.modelo_agente
    opciones = [
        {"id": clave, "nombre": nombre, "nota": t(nota), "defecto": clave == fijado}
        for clave, (nombre, nota) in MODELOS.items()
    ]
    if fijado is not None and fijado not in MODELOS:
        nota = t("El que fija «modelo_agente» en la configuración")
        opciones.insert(0, {"id": None, "nombre": fijado, "nota": nota, "defecto": True})
    return opciones


def _modelo(configuracion, elegido):
    """El modelo que se le pasa a claude: el elegido al lanzar o, si no, el de la configuración."""
    if elegido is None:
        return configuracion.modelo_agente
    if not isinstance(elegido, str) or elegido not in MODELOS:
        raise Fallo(t("Ese modelo no está entre los que puede usar el agente."))
    return elegido


def orden_de_lanzamiento(proyecto, configuracion, tarea, fichero, claude="claude", modelo=None, ajustes=None):
    """Con `ajustes`, la sesión lleva ese fichero: cómo ponerse nombre y, si el proyecto los tiene, los controles de las reglas."""
    orden = [
        claude,
        "--bg",
        "-w",
        worktree(tarea.primera),
        "-n",
        nombre_de_sesion(proyecto.nombre, tarea.primera),
        "--permission-mode",
        "auto",
        "--add-dir",
        str(configuracion.boveda),
        "--append-system-prompt-file",
        str(fichero),
    ]
    if ajustes is not None:
        orden += ["--settings", str(ajustes)]
    modelo = _modelo(configuracion, modelo)
    if modelo:
        orden += ["--model", modelo]
    return [*orden, encargo(proyecto, tarea)]


def encargo(proyecto, tarea):
    """El mensaje con el que empieza la sesión del agente, sea de la herramienta que sea. Lo que la tarea lleva debajo
    va en las instrucciones, que son un fichero: aquí sería parte de una orden, y systemd borra de ellas los `${…}`."""
    mensaje = t(
        "Tarea de {fichero}: «{texto}». Hazla siguiendo las reglas del agente autónomo de tus instrucciones.",
        fichero=proyecto.notas / "Tareas.md", texto=tarea.texto)
    if tarea.debajo:
        mensaje += " " + t("La tarea sigue en tus instrucciones, en «Lo que lleva debajo tu tarea»: también es parte de ella.")
    return mensaje


def id_lanzado(salida):
    """Identificador corto de la sesión, de la línea «backgrounded · <id> · <nombre>»."""
    hallado = _LANZADO.search(salida)
    return hallado.group(1) if hallado else None


def _exigir_id(identificador):
    if not (isinstance(identificador, str) and _ID.fullmatch(identificador)):
        raise Fallo(t("Eso no es el identificador de una sesión en segundo plano."))


def es_del_proyecto(carpeta, ruta):
    """Si una sesión en segundo plano es del proyecto: abierta en su carpeta o en uno de los worktrees
    de sus agentes (`<repo>/.claude/worktrees/…`)."""
    if not isinstance(carpeta, str) or not carpeta:
        return False
    carpeta, ruta = os.path.realpath(carpeta), os.path.realpath(ruta)
    worktrees = os.path.join(ruta, ".claude", "worktrees")
    return carpeta == ruta or os.path.commonpath([carpeta, worktrees]) == worktrees


TOPE = Path(__file__).with_name("tope.py")
# Lo que ejecutan los topes al saltar. Va sin ningún `$`, y lo que cambia, en su entorno: un `$` hay que escribirlo `$$`, y al
# recargar systemd sus unidades lo vuelve a doblar (visto de la 255 a la 263; en la 249, no). El shell leía entonces su PID en vez
# de la variable, y el agente no se paraba nunca.
_TOPE_PY = '"`printenv TOPE_PYTHON`" -I -S "`printenv TOPE_PY`"'
# Si `tope.py` no puede ni arrancar (se ha actualizado ManAgents mientras tanto) o no lo para, se insiste, sin marca.
_PARAR_AL_TOPE = (
    f'{_TOPE_PY} "`printenv TOPE_CLAUDE`" "`printenv TOPE_AGENTE`" "`printenv TOPE_MARCA`" || '
    '{ rm -f "`printenv TOPE_MARCA`"; exec "`printenv TOPE_CLAUDE`" stop "`printenv TOPE_AGENTE`"; }'
)
_PARAR_AL_PROVISIONAL = (
    f'exec {_TOPE_PY} --provisional "`printenv TOPE_CLAUDE`" "`printenv TOPE_WORKTREE`" "`printenv TOPE_NOMBRE`" "`printenv TOPE_MARCAS`"'
)


def _temporizador(identificador, vence, camino, orden, **entorno):
    """`vence`, en segundos desde que arrancó el systemd de la persona (`Agentes._cuando_vence`). Con `--on-active`, cada
    `systemctl --user daemon-reload` empezaba la cuenta de nuevo."""
    entorno |= {"PYTHON": sys.executable, "PY": TOPE}
    return [
        "systemd-run",
        "--user",
        "--quiet",
        "--collect",
        f"--unit={unidad_de_tope(identificador)}",
        t("--description=ManAgents · tope de tiempo del agente {identificador}", identificador=identificador),
        f"--on-startup={vence}",
        "--timer-property=AccuracySec=1s",
        *([f"--setenv=PATH={camino}"] if camino else []),
        *(f"--setenv=TOPE_{clave}={valor}" for clave, valor in entorno.items()),
        "--",
        "/bin/sh",
        "-c",
        orden,
    ]


def orden_de_tope(identificador, vence, claude, camino, marca, otro=""):
    """Temporizador de systemd de usuario que para la sesión cuando se le acaba el tiempo, y lo deja dicho en `marca`.
    `otro` lo distingue del que ya tenga."""
    return _temporizador(
        f"{identificador}{otro}", vence, camino, _PARAR_AL_TOPE, CLAUDE=claude, AGENTE=identificador, MARCA=marca)


def orden_de_tope_provisional(provisional, vence, claude, camino, carpeta, nombre, marcas):
    """El que se pone antes de lanzarlo, que lo buscará por su worktree y su nombre: si ManAgents se cierra antes de ponerle el
    suyo, lo para este."""
    return _temporizador(
        provisional, vence, camino, _PARAR_AL_PROVISIONAL, CLAUDE=claude, WORKTREE=carpeta, NOMBRE=nombre, MARCAS=marcas)


# Claude Code (2.1.353) no arranca su servicio de fondo para `stop` ni `rm`, y sin él no para ni quita
# una sesión que se pasó a segundo plano desde una conversación interactiva y se quedó esperando sin
# proceso (una de 2.1.304, el 2026-12-21): contesta esto. Con el servicio en marcha, `stop` sí la para.
_SIN_SERVICIO = re.compile(r"background service may be restarting")
UNIDAD_DEL_SERVICIO = "managents-servicio-de-claude"
ESPERA_DEL_SERVICIO = 10  # segundos que se le dan para arrancar
_PAUSA_DEL_SERVICIO = 0.25
INTENTOS_DE_PARAR = 3


def orden_del_servicio(claude, camino):
    """El servicio de fondo de Claude Code, arrancado como lo arranca `claude --bg` (`--origin transient`:
    se va solo cuando no le quedan sesiones ni clientes; visto a los 50 s), en su propia unidad de systemd
    para que no dependa de ManAgents ni de quien lo reinicie."""
    return [
        "systemd-run",
        "--user",
        "--quiet",
        "--collect",
        f"--unit={UNIDAD_DEL_SERVICIO}",
        t("--description=ManAgents · servicio de fondo de Claude Code"),
        *([f"--setenv=PATH={camino}"] if camino else []),
        "--",
        claude,
        "daemon",
        "run",
        "--origin",
        "transient",
    ]


def orden_de_adjuntar(identificador, claude="claude"):
    _exigir_id(identificador)
    return [claude, "attach", identificador]


def _fecha(milisegundos):
    if not isinstance(milisegundos, (int, float)) or isinstance(milisegundos, bool):
        return ""
    momento = datetime.fromtimestamp(milisegundos / 1000, timezone.utc)
    return momento.strftime("%Y-%m-%dT%H:%M:%S.") + f"{int(milisegundos) % 1000:03d}Z"


def _agente(dato, proyecto):
    nombre = str(dato.get("name") or "")
    auto = nombre.startswith(_prefijo(proyecto))
    return {
        "id": dato["id"],
        "nombre": nombre,
        "tarea": nombre[len(_prefijo(proyecto)) :] if auto else nombre,
        "auto": auto,
        "estado": ESTADOS.get(dato.get("state"), "desconocido"),
        "fallido": dato.get("state") == "failed",
        # Sin proceso, la sesión está parada: `claude attach` la despierta. La recién lanzada
        # trabaja ya, aunque claude tarde un segundo en apuntar su proceso.
        "vivo": "pid" in dato or dato.get("state") == "working",
        "desde": _fecha(dato.get("startedAt")),
        "rama": rama_de(nombre, proyecto, dato.get("cwd")),
        "sesion": dato.get("sessionId") if sesiones.es_id(dato.get("sessionId")) else None,
        # Tiene proceso y no está haciendo nada. Al adjuntar una que se paró esperando una respuesta, claude la da por
        # «working» hasta que se le contesta (visto en la 2.1.358): quien lista decide con su transcripción.
        "quieto": dato.get("status") == "idle",
    }


def _una_linea(texto, largo=300):
    return " ".join(str(texto).split())[:largo]


def _texto_de(contenido):
    if isinstance(contenido, list):
        return " ".join(str(bloque.get("text", "")) for bloque in contenido if isinstance(bloque, dict))
    return "" if contenido is None else str(contenido)


def _resumen(entrada):
    """De la llamada a una herramienta, lo que dice qué hizo: la orden, el fichero…"""
    if isinstance(entrada, dict):
        for clave in _CLAVES_DE_RESUMEN:
            if isinstance(entrada.get(clave), str):
                return _una_linea(entrada[clave], 200)
    return _una_linea(json.dumps(entrada, ensure_ascii=False), 200)


def _hora(marca):
    try:
        return datetime.fromisoformat(marca.replace("Z", "+00:00")).astimezone().strftime("[%H:%M:%S] ")
    except (AttributeError, ValueError):
        return ""


def _lineas(entrada):
    """Lo que una entrada de la transcripción aporta al registro: encargos, texto y herramientas."""
    tipo = entrada.get("type")
    if tipo not in ("user", "assistant") or entrada.get("isSidechain"):
        return
    mensaje = entrada.get("message")
    contenido = mensaje.get("content") if isinstance(mensaje, dict) else None
    hora = _hora(entrada.get("timestamp"))
    if isinstance(contenido, str):
        contenido = [{"type": "text", "text": contenido}]
    for bloque in contenido if isinstance(contenido, list) else []:
        if not isinstance(bloque, dict):
            continue
        clase = bloque.get("type")
        if clase == "text" and str(bloque.get("text", "")).strip():
            if tipo == "user":
                yield f"{hora}{t('Encargo:')} {_una_linea(bloque['text'], 600)}"
            else:
                yield f"{hora}{str(bloque['text']).strip()}"
        elif clase == "tool_use":
            yield f"{hora}▸ {bloque.get('name')}: {_resumen(bloque.get('input'))}"
        elif clase == "tool_result" and bloque.get("is_error"):
            yield f"{hora}✗ {_una_linea(_texto_de(bloque.get('content')))}"


class ListaCompartida:
    """Lo que contesta `preguntar`, que es lo mismo para todos los proyectos. A quien pide con una consulta en marcha le vale esa, y
    si falla, el fallo es de todos y no se guarda. Con `reciente` vale también la última, si acabó hace menos de `LISTA_RECIENTE`.

    Lo que devuelve es de todos: no se modifica."""

    def __init__(self, preguntar, reloj=time.monotonic):
        self._preguntar = preguntar
        self._reloj = reloj
        self._cerrojo = threading.Lock()
        self._en_marcha = None  # el `Future` de la consulta a la que se pueden unir los que lleguen
        self._ultima = None  # (cuándo acabó, qué contestó)

    def pedir(self, reciente=False):
        with self._cerrojo:
            if reciente and self._ultima and self._reloj() - self._ultima[0] < LISTA_RECIENTE:
                return self._ultima[1]
            consulta, mia = self._en_marcha, self._en_marcha is None
            if mia:
                consulta = self._en_marcha = Future()
        if mia:
            self._hacer(consulta)
        return consulta.result()

    def _hacer(self, consulta):
        contestado, fallo = None, None
        try:
            contestado = self._preguntar()
        except BaseException as error:  # pase lo que pase, a los que esperan se les contesta
            fallo = error
        with self._cerrojo:
            if self._en_marcha is consulta:  # si no, algo ha cambiado desde que empezó (`olvidar`): solo vale para los que ya esperaban
                self._en_marcha = None
                self._ultima = None if fallo else (self._reloj(), contestado)
        if fallo:
            consulta.set_exception(fallo)
        else:
            consulta.set_result(contestado)

    def olvidar(self):
        """Ha cambiado: ni la última ni la que esté en marcha valen para quien pregunte desde ahora."""
        with self._cerrojo:
            self._en_marcha = self._ultima = None


class Agentes:
    """Lanza, lista y para las sesiones en segundo plano de un proyecto, y lee lo que hicieron."""

    def __init__(
        self, ejecutar=servicios.ejecutar, claude="claude", camino=None, ahora=datetime.now, dormir=time.sleep, buscar=shutil.which,
        reloj=time.monotonic,
    ):
        self.ejecutar = ejecutar
        self.buscar = buscar
        self.dormir = dormir
        self.reloj = reloj  # el que usa systemd para los topes: no cuenta el tiempo suspendido ni cambia con la hora
        self.claude = claude
        self.camino = servicios.camino_heredado() if camino is None else camino
        self.ahora = ahora  # hora local, para nombrar las afirmaciones y el informe de cada lanzamiento
        self.lista = ListaCompartida(self._preguntar, reloj)
        self._transcripciones = {}  # ruta → ((tamaño, modificada), informe.Transcripcion)

    def _correr(self, orden, directorio=None, espera=servicios.ESPERA_DE_CONSULTA):
        try:
            resultado = self.ejecutar(orden, directorio=directorio, espera=espera)
        except OSError as error:
            raise Fallo(t("No se pudo ejecutar «{orden}»: {error}.", orden=orden[0], error=error.strerror or error)) from error
        finally:
            if orden[0] == self.claude and orden[1] != "agents":  # aunque falle o se corte, puede haber cambiado algo
                self.lista.olvidar()
        if resultado.codigo is None:
            raise SinRespuesta(t("«{orden}» no ha contestado a tiempo.", orden=f"{Path(orden[0]).name} {orden[1]}"))
        return resultado

    def instalada(self):
        """Si `claude` está en el equipo. Con que esté en otro sitio que al arrancar, está: puede haber agentes suyos."""
        return bool(self.buscar(self.claude) or self.buscar(Path(self.claude).name))

    def con_tope(self, identificadores):
        """A cuáles les queda tope corriendo: se les quita al pararlos desde aquí, así que los demás ya no trabajan."""
        return {uno for uno in identificadores if self._temporizadores(uno)}

    def _preguntar(self):
        """Las sesiones en segundo plano de todos los proyectos, como las da `claude`."""
        try:
            resultado = self._correr([self.claude, "agents", "--json", "--all"])
        except Fallo as fallo:
            if isinstance(fallo.__cause__, FileNotFoundError) and not self.instalada():
                raise NoEstaInstalada(HERRAMIENTA) from fallo
            raise
        if resultado.codigo != 0:
            raise Fallo(servicios.motivo(resultado))
        try:
            datos = json.loads(resultado.salida)
        except ValueError:
            datos = None
        if not isinstance(datos, list):
            raise Fallo(t("claude no ha devuelto la lista de sesiones en segundo plano."))
        return datos

    def listar(self, proyecto, reciente=False):
        """Sesiones en segundo plano del proyecto, también las terminadas; la más reciente, primero. `reciente`: vale la última
        lista, si es de hace nada (`ListaCompartida`); para decidir algo, no.

        Se piden todas y se filtran aquí: desde Claude Code 2.1.353 la sesión de un agente lanzado con
        `-w` tiene por carpeta su worktree, no la del repo, y `--cwd <repo>` ya no la devuelve."""
        agentes = [
            _agente(dato, proyecto.nombre)
            for dato in self.lista.pedir(reciente)
            if isinstance(dato, dict)
            and dato.get("kind") == "background"
            and _ID.fullmatch(str(dato.get("id")))
            and es_del_proyecto(dato.get("cwd"), proyecto.ruta)
        ]
        return sorted(agentes, key=lambda agente: agente["desde"], reverse=True)

    def lanzar(self, proyecto, configuracion, tarea, modelo=None, apuntar=lambda lo_suyo: None):
        if tarea.hecha or not tarea.auto:
            raise Fallo(t("El agente solo toma tareas abiertas marcadas con #auto."))
        modelo = _modelo(configuracion, modelo)
        nombre = worktree(tarea.primera)
        carpeta = Path(proyecto.ruta) / ".claude" / "worktrees" / nombre
        if carpeta.exists():
            raise Fallo(
                t(
                    "Esa tarea ya tiene el worktree de un agente anterior ({carpeta}). Revisa su rama y bórralo con `claude "
                    "rm` antes de lanzar otro.", carpeta=carpeta)
            )
        afirmaciones, guardado = informe.rutas(proyecto.notas, configuracion.datos, proyecto.nombre, nombre, self.ahora())
        afirmaciones.parent.mkdir(parents=True, exist_ok=True)
        fichero = Path(configuracion.cache) / "agente" / f"{proyecto.nombre}-{nombre}.md"
        fichero.parent.mkdir(parents=True, exist_ok=True)
        texto = instrucciones(proyecto, configuracion, tarea, rutas=(afirmaciones, guardado))
        texto += "\n" + largo("aislamiento-del-agente", agente=Path(configuracion.boveda) / "Agente")
        fichero.write_text(texto, encoding="utf-8")

        de_mentira = Path(self.claude).name == CLAUDE_DE_MENTIRA
        try:
            if not de_mentira:
                aislamiento.comprobar(self.ejecutar)
        except aislamiento.NoSePuede as error:
            raise Fallo(str(error)) from error
        try:
            controles = reglas.ganchos_del_agente(proyecto, configuracion)
        except reglas.NoSePuede as error:  # sin saber si lleva controles, no se lanza sin ellos
            raise Fallo(str(error)) from error
        ajustes = fichero.with_suffix(".json")  # uno por agente: dice dónde deja su nombre
        # `--settings` manda sobre los ajustes del proyecto y los de la persona: desde ahí no se apagan sus controles.
        suyos = {"hooks": controles, "disableAllHooks": False} if controles else {"hooks": {}}
        suyos = aislamiento.con_maven(suyos | aislamiento.ajustes(proyecto, configuracion, afirmaciones.parent))
        suyos = vivo.con_nombre(suyos, vivo.fichero_de_nombre(afirmaciones))
        ajustes.write_text(json.dumps(suyos, ensure_ascii=False), encoding="utf-8")
        orden = orden_de_lanzamiento(
            proyecto, configuracion, tarea, fichero, claude=self.claude, modelo=modelo, ajustes=ajustes
        )
        minutos = configuracion.tope_agente
        lo_suyo = {"tope": minutos, "modelo": modelo, "afirmaciones": str(afirmaciones), "informe": str(guardado)}
        apuntar(lo_suyo)
        # Se quita en cuanto tiene el suyo o consta que no hay agente. Mientras no se sepa, se queda.
        provisional = None if de_mentira else self._poner_tope_provisional(proyecto, tarea, carpeta, minutos, configuracion.datos)
        try:
            resultado = self._correr(orden, directorio=proyecto.ruta, espera=ESPERA_DE_LANZAMIENTO)
        except SinRespuesta:  # puede salir más tarde
            raise
        except Fallo:
            self._quitar_tope(provisional)
            raise
        if resultado.codigo != 0:
            self._quitar_tope(provisional)
            raise Fallo(explicar(resultado))
        identificador = id_lanzado(resultado.salida)
        if not identificador:
            motivo = explicar(resultado)
            if motivo == servicios.motivo(resultado):  # puede haberla abierto: se queda con el provisional
                raise Fallo(t("claude no ha dicho qué sesión ha abierto: {motivo}", motivo=motivo))
            # Claude puede negarse sin fallar (código 0): entonces el motivo ya es la explicación.
            self._quitar_tope(provisional)
            raise Fallo(motivo)

        try:
            tope = self._crear_tope(identificador, minutos, configuracion.datos)
            motivo = servicios.motivo(tope) if tope.codigo != 0 else None
        except Fallo as error:  # systemd-run no está o no contesta
            motivo = str(error).rstrip(".")
        if motivo is not None:
            # Sin tope no hay agente: nada lo pararía si se queda dando vueltas.
            self._parar_como_sea(proyecto, identificador, motivo)
            self._quitar_tope(provisional)
            raise Fallo(t("No se pudo poner el tope de tiempo ({motivo}), así que el agente se ha parado.", motivo=motivo))
        self._quitar_tope(provisional)
        return {"id": identificador, **lo_suyo}

    def _parar_como_sea(self, proyecto, identificador, motivo):
        """Para a uno que se ha quedado sin tope. Si no se deja, lo dice: que nadie crea que no hay ninguno en marcha."""
        for intento in range(INTENTOS_DE_PARAR):
            if intento:
                self.dormir(_PAUSA_DEL_SERVICIO)
            try:
                return self.parar(proyecto, identificador)
            except Fallo as error:
                fallo = error
                if self._ya_no_trabaja(proyecto, identificador):
                    return
        raise Fallo(
            t(
                "No se pudo poner el tope de tiempo ({motivo}) y el agente no se deja parar ({fallo}): SIGUE TRABAJANDO sin tope. "
                "Páralo desde tu terminal: {orden}", motivo=motivo, fallo=str(fallo).rstrip("."), orden=f"claude stop {identificador}")
        )

    def _ya_no_trabaja(self, proyecto, identificador):
        """Que la orden de pararlo falle o no conteste a tiempo no dice que siga: manda cómo está. Si no se sabe, no."""
        try:
            suyo = next((agente for agente in self.listar(proyecto) if agente["id"] == identificador), None)
        except FalloDeHerramienta:
            return False
        return suyo is not None and not suyo["vivo"] and suyo["estado"] != "esperando"

    def _poner_tope_provisional(self, proyecto, tarea, carpeta, minutos, datos):
        """Devuelve cómo se llama. Cada lanzamiento tiene el suyo: así, dos ManAgents a la vez no se lo quitan el uno al otro."""
        provisional = f"{carpeta.name}-{secrets.token_hex(4)}"
        try:
            puesto = self._correr(orden_de_tope_provisional(
                provisional, self._cuando_vence(minutos), self.claude, self.camino, carpeta,
                nombre_de_sesion(proyecto.nombre, tarea.primera), informe.marca_del_tope(datos, "").parent))
            motivo = servicios.motivo(puesto) if puesto.codigo != 0 else None
        except Fallo as error:
            motivo = str(error).rstrip(".")
        if motivo is not None:
            self._quitar_tope(provisional)  # si no contestó, puede haberlo puesto
            raise Fallo(t("No se pudo poner el tope de tiempo ({motivo}), así que no se ha lanzado el agente.", motivo=motivo))
        return provisional

    def _quitar_tope(self, identificador):
        """Que no exista (saltó o nunca lo hubo) no es un error."""
        if identificador is not None:
            self._quitar_temporizadores([temporizadores_de_tope(identificador)])

    def _quitar_temporizadores(self, cuales):
        with contextlib.suppress(Fallo):
            self._correr(["systemctl", "--user", "stop", *cuales])

    def _temporizadores(self, identificador):
        """Los que hay contando para parar a ese agente."""
        patron = temporizadores_de_tope(identificador)
        lista = self._correr(["systemctl", "--user", "list-units", "--plain", "--no-legend", "--state=active", patron])
        if lista.codigo != 0:
            raise Fallo(servicios.motivo(lista))
        return [linea.split()[0] for linea in lista.salida.splitlines() if linea.strip()]

    def _cuando_vence(self, minutos):
        """Dentro de `minutos`, contado desde que arrancó el systemd de la persona: una recarga suya no mueve ese momento."""
        arranque = self._correr(["systemctl", "--user", "show", "--property=UserspaceTimestampMonotonic", "--value"])
        if arranque.codigo != 0:
            raise Fallo(servicios.motivo(arranque))
        try:
            return math.ceil(self.reloj() - int(arranque.salida) / 1_000_000) + minutos * 60
        except ValueError:
            raise Fallo(t("systemd no ha dicho cuándo arrancó")) from None

    def _crear_tope(self, identificador, minutos, datos, otro=""):
        marca = informe.marca_del_tope(datos, identificador)
        with contextlib.suppress(OSError):  # sin ella, el informe lo deduce de lo que duró
            if not marca.exists():
                marca.parent.mkdir(parents=True, exist_ok=True)
                marca.write_text("puesto\n", encoding="utf-8")
        return self._correr(orden_de_tope(identificador, self._cuando_vence(minutos), self.claude, self.camino, marca, otro))

    def como_se_paro(self, configuracion, identificador):
        """(`informe.TOPE`, cuándo) si lo paró su tope, (`informe.OTRO`, None) si no, o (None, None) si no consta: es de
        antes de que el tope dejara su marca, o al saltar no supo cómo estaba el agente."""
        marca = informe.marca_del_tope(configuracion.datos, identificador)
        try:
            return (informe.TOPE, marca.stat().st_mtime) if marca.read_text(encoding="utf-8").strip() == "salto" else (informe.OTRO, None)
        except (OSError, ValueError):
            return None, None

    def renovar_tope(self, identificador, minutos, datos):
        """Tope entero desde ahora, si lo tenía; si no (saltó, o se paró al agente), no lo crea."""
        _exigir_id(identificador)
        de_antes = self._temporizadores(identificador)
        if de_antes:
            self._tope_entero(identificador, minutos, datos, de_antes)

    def poner_tope(self, identificador, minutos, datos):
        """Tope entero desde ahora, lo tuviera o no: al adjuntar uno parado, despierta sin ninguno."""
        _exigir_id(identificador)
        try:
            self._tope_entero(identificador, minutos, datos, self._temporizadores(identificador))
        except Fallo as error:
            raise Fallo(t("no se pudo poner el tope de tiempo ({motivo})", motivo=str(error).rstrip("."))) from error

    def _tope_entero(self, identificador, minutos, datos, de_antes):
        """A un temporizador en marcha no se le cambia cuándo vence: se pone otro y solo entonces se quitan los de antes, para
        que no haya un momento sin tope. Si no se puede poner, siguen ellos."""
        tope = self._crear_tope(identificador, minutos, datos, f"-{secrets.token_hex(4)}" if de_antes else "")
        if tope.codigo != 0:
            raise Fallo(servicios.motivo(tope))
        if de_antes:
            self._quitar_temporizadores(de_antes)

    def parar(self, proyecto, identificador):
        _exigir_id(identificador)
        resultado = self._correr([self.claude, "stop", identificador], directorio=proyecto.ruta)
        if resultado.codigo != 0:
            raise Fallo(servicios.motivo(resultado))
        self._quitar_tope(identificador)

    def borrar(self, proyecto, identificador, rama):
        """Quita la sesión en segundo plano y su worktree con `claude rm`. Sin remoto, claude se niega
        siempre que la rama tenga commits (aunque ya estén mezclados) y dice con qué valor descartarlos;
        solo se descartan si están todos en otra rama y el worktree no tiene cambios sin commit, porque
        con ese valor claude borra el worktree y la rama. Lo que git no sigue del worktree se pierde."""
        _exigir_id(identificador)
        resultado = self._correr([self.claude, "rm", identificador], directorio=proyecto.ruta)
        if resultado.codigo != 0 and _SIN_SERVICIO.search(f"{resultado.salida or ''}\n{resultado.error or ''}"):
            self._arrancar_servicio()
            parada = self._correr([self.claude, "stop", identificador], directorio=proyecto.ruta)
            if parada.codigo != 0:
                raise Fallo(servicios.motivo(parada))
            resultado = self._correr([self.claude, "rm", identificador], directorio=proyecto.ruta)
        if resultado.codigo == 0:
            return
        descartar = _DESCARTAR.search(f"{resultado.salida or ''}\n{resultado.error or ''}")
        if not (descartar and rama):
            raise Fallo(servicios.motivo(resultado))
        otras = self._correr(
            ["git", "-C", str(proyecto.ruta), "for-each-ref", "--contains", rama, "--format=%(refname)", "refs/heads", "refs/remotes"]
        )
        if otras.codigo != 0 or not [ref for ref in otras.salida.split() if ref != f"refs/heads/{rama}"]:
            raise Fallo(
                t(
                    "Su rama `{rama}` tiene commits que no están en ninguna otra rama: mézclala (o bórrala a mano) antes de "
                    "borrar el agente, o se perderían.", rama=rama)
            )
        carpeta = Path(proyecto.ruta) / ".claude" / "worktrees" / rama.removeprefix("worktree-")
        # Si su worktree ya no está, no queda nada sin commit que perder.
        cambios = self._correr(["git", "-C", str(carpeta), "status", "--porcelain", "--untracked-files=all"]) if carpeta.is_dir() else None
        if cambios and (cambios.codigo != 0 or cambios.salida.strip()):
            raise Fallo(t("Su worktree ({carpeta}) tiene cambios sin commit: haz commit o descártalos a mano antes de borrarlo.", carpeta=carpeta))
        resultado = self._correr([self.claude, "rm", identificador, "--discard-unpushed", descartar.group(1)], directorio=proyecto.ruta)
        if resultado.codigo != 0:
            raise Fallo(servicios.motivo(resultado))

    def _servicio_en_marcha(self):
        return self._correr([self.claude, "daemon", "status"]).salida.startswith("pid:")

    def _arrancar_servicio(self):
        if self._servicio_en_marcha():
            return
        # Si la unidad ya existe (otro borrado la acaba de lanzar), systemd-run falla: basta con esperar.
        self._correr(orden_del_servicio(self.claude, self.camino))
        for _ in range(int(ESPERA_DEL_SERVICIO / _PAUSA_DEL_SERVICIO)):
            self.dormir(_PAUSA_DEL_SERVICIO)
            if self._servicio_en_marcha():
                return
        raise Fallo(
            t("Claude Code no la quita sin su servicio de fondo, y su servicio de fondo no arrancó a tiempo. Vuelve a intentarlo en un momento.")
        )

    def _transcripcion_de(self, configuracion, sesion):
        if not sesiones.es_id(sesion):
            raise Fallo(t("Eso no es el identificador de una sesión."))
        rutas = sorted(Path(configuracion.sesiones).glob(f"*/{sesion}.jsonl"))
        return rutas[0] if rutas else None

    def registro(self, configuracion, sesion):
        """Lo que se le encargó a la sesión, lo que fue diciendo y las herramientas que usó."""
        ruta = self._transcripcion_de(configuracion, sesion)
        if ruta is None:
            return ""
        entradas = sesiones.ultimas_entradas(ruta, VENTANA_DE_REGISTRO)
        texto = "".join(linea + "\n" for entrada in entradas for linea in _lineas(entrada))
        return servicios.recortar(texto)

    def transcripcion(self, configuracion, sesion):
        """Lo que dejó apuntado la sesión para su informe (`informe.Transcripcion`), o None si ya no
        está. Se vuelve a leer solo si el fichero ha cambiado."""
        ruta = self._transcripcion_de(configuracion, sesion)
        if ruta is None:
            return None
        estado = ruta.stat()
        clave = (estado.st_size, estado.st_mtime_ns)
        guardada = self._transcripciones.get(ruta)
        if not guardada or guardada[0] != clave:
            entradas = sesiones.ultimas_entradas(ruta, informe.LECTURA_DE_TRANSCRIPCION)
            guardada = (clave, informe.de_claude_code(entradas))
            self._transcripciones[ruta] = guardada
        return guardada[1]
