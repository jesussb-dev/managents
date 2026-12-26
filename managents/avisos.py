"""Avisos de escritorio: que un agente ha acabado o que una sesión espera a la persona.

Los manda ManAgents y no la ventana: así llegan con la ventana oculta o cerrada, y también a quien usa
la web. Tres piezas:
- `Escritorio`, que los pone con `notify-send` y, al pulsarlos, abre la aplicación donde toca;
- `Avisos`, que decide si se avisa (interruptor, qué sesión se está mirando) y qué se dice. Solo sale el
  proyecto y el título de la tarea o de la sesión, nunca lo que se ha escrito dentro;
- `VigiaDeAgentes`, que pregunta por los agentes sin acabar aunque nadie mire su proyecto.
"""

import html
import os
import queue
import shutil
import subprocess
import threading
import time
import traceback
from pathlib import Path

from managents.idioma import marca, t

APLICACION = "managents-escritorio"
ICONO = "io.github.jesussb_dev.ManAgents"  # el de la aplicación, y su entrada en el menú
MIRADA = 15  # segundos que vale lo último que dijo una ventana de qué se está mirando
CADA_AGENTES = 6  # segundos entre dos preguntas por los agentes sin acabar
CADA_AGENTES_QUIETOS = 30  # si todos esperan una respuesta
LARGO_DEL_TITULO = 100
ARGUMENTOS_DE_ANTES = 2  # con este código acaba una aplicación que no conoce un argumento

DE_SESION = {
    "espera": marca("Espera tu respuesta: «{titulo}»"),
    "turno": marca("Ha terminado su turno: «{titulo}»"),
}
DE_AGENTE = {
    "terminado": marca("El agente ha terminado: «{titulo}»"),
    "esperando": marca("El agente espera una respuesta: «{titulo}»"),
    "parado": marca("El agente se ha parado sin acabar: «{titulo}»"),
}


def aplicacion_instalada():
    """La orden de la aplicación de escritorio, o None. `instalar.sh` la deja en `~/.local/bin`."""
    return shutil.which(APLICACION) or shutil.which(APLICACION, path=Path.home() / ".local" / "bin")


class _Puesto:
    """Un aviso que está en la pantalla: su `notify-send` sigue vivo hasta que se pulsa o se cierra."""

    def __init__(self, proceso, numero=None):
        self.proceso = proceso
        self.numero = numero


class Escritorio:
    """Pone avisos con `notify-send`. Que falte, sea viejo o falle no es un error: no hay aviso, o va sin botón."""

    def __init__(self, programa=None, aplicacion=aplicacion_instalada):
        self.programa = programa
        self._aplicacion = aplicacion
        self._sabe = None  # las opciones de este `notify-send`: su `--help`
        self._puestos = {}  # clave → _Puesto
        self._cerrojo = threading.Lock()

    @classmethod
    def del_sistema(cls):
        return cls(shutil.which("notify-send"))

    @property
    def disponible(self):
        return self.programa is not None

    def _ayuda(self):
        if self._sabe is None:
            try:
                hecho = subprocess.run([self.programa, "--help"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5)
                self._sabe = hecho.stdout
            except (OSError, ValueError, subprocess.TimeoutExpired):
                self._sabe = ""
        return self._sabe

    def mostrar(self, clave, titulo, texto, destino):
        """Pone un aviso en el sitio del anterior de esa `clave`. `destino`: («terminal», id) o («proyecto», nombre)."""
        if not self.disponible:
            return
        con_numero = "--replace-id" in self._ayuda()
        aplicacion = self._aplicacion() if con_numero and "--action" in self._ayuda() else None
        orden = [self.programa, "--app-name=ManAgents", f"--icon={ICONO}", f"--hint=string:desktop-entry:{ICONO}"]
        with self._cerrojo:
            anterior = self._puestos.pop(clave, None)
        if anterior and anterior.numero:
            anterior.proceso.terminate()  # se va sin cerrar su aviso: lo sustituye el nuevo
        if con_numero:
            orden.append("--print-id")
            if anterior and anterior.numero:
                orden.append(f"--replace-id={anterior.numero}")
        leer = escribir = None
        if aplicacion:
            orden += [f"--action=default={t('Abrir')}", f"--action=abrir={t('Abrir')}"]
            if "--activation-token-fd" in self._ayuda():
                leer, escribir = os.pipe()
                orden.append(f"--activation-token-fd={escribir}")
        try:
            proceso = subprocess.Popen(
                # Solo el texto admite marcas; lo de después de «--» no se toma por una opción.
                [*orden, "--", titulo, html.escape(texto, quote=False)],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                pass_fds=() if escribir is None else (escribir,),
            )
        except OSError:
            if leer is not None:
                os.close(leer)
            return
        finally:
            if escribir is not None:
                os.close(escribir)
        numero = proceso.stdout.readline().strip() if con_numero else ""
        puesto = _Puesto(proceso, numero if numero.isdecimal() else None)
        with self._cerrojo:
            self._puestos[clave] = puesto
        threading.Thread(target=self._esperar, args=(clave, puesto, aplicacion, leer, destino), name="aviso", daemon=True).start()

    def _esperar(self, clave, puesto, aplicacion, leer, destino):
        """Hilo de cada aviso: hasta que se pulsa, se cierra o lo sustituye otro."""
        with puesto.proceso.stdout as salida:
            pulsado = salida.read().strip()
        puesto.proceso.wait()
        ficha = ""
        if leer is not None:
            with os.fdopen(leer, encoding="utf-8", errors="replace") as tubo:
                ficha = tubo.read().strip()
        with self._cerrojo:
            # Uno cerrado sin pulsar puede seguir en el historial del escritorio: su número aún sirve para sustituirlo.
            if pulsado and self._puestos.get(clave) is puesto:
                del self._puestos[clave]
        if pulsado and aplicacion:
            self._abrir(aplicacion, destino, ficha)

    @staticmethod
    def _abrir(aplicacion, destino, ficha):
        """Abre la aplicación ahí, o lleva a la que ya está abierta. Con la `ficha`, el escritorio la deja ponerse delante."""
        entorno = {**os.environ, "XDG_ACTIVATION_TOKEN": ficha, "DESKTOP_STARTUP_ID": ficha} if ficha else None
        que, cual = destino
        for argumentos in ([f"--ver-{que}={cual}"], []):
            try:
                proceso = subprocess.Popen(
                    [aplicacion, *argumentos], env=entorno, start_new_session=True,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            except OSError:
                return
            if proceso.wait() != ARGUMENTOS_DE_ANTES:
                return

    def parar(self):
        """Quita los que quedan: sin ManAgents, su botón no haría nada."""
        with self._cerrojo:
            puestos, self._puestos = list(self._puestos.values()), {}
        for puesto in puestos:
            if puesto.proceso.poll() is None:
                puesto.proceso.send_signal(2)  # con SIGINT, `notify-send` cierra su aviso


class Avisos:
    """Cuándo se avisa y qué se dice. Sin `escritorio` (las pruebas, la demostración) no avisa nunca."""

    def __init__(self, datos, escritorio=None, reloj=time.monotonic, hilo=True):
        self._fichero = Path(datos) / "avisos"
        self._escritorio = escritorio
        self._reloj = reloj
        self._miradas = {}  # ventana → (terminal que tiene delante, hasta cuándo vale)
        self._cerrojo = threading.Lock()
        # Poner uno puede tardar, y quien avisa es el vigía de las sesiones: se manda desde otro hilo, en orden.
        self._cola = queue.Queue() if hilo and escritorio else None
        if self._cola:
            threading.Thread(target=self._mandar, name="avisos", daemon=True).start()

    @property
    def disponible(self):
        return self._escritorio is not None and self._escritorio.disponible

    @property
    def activos(self):
        try:
            return self._fichero.read_text(encoding="utf-8").strip() != "no"
        except (OSError, UnicodeDecodeError):
            return True

    def estado(self):
        return {"activos": self.activos, "disponible": self.disponible}

    def poner(self, activos):
        """Los enciende o los apaga, también para los próximos arranques."""
        self._fichero.parent.mkdir(parents=True, exist_ok=True)
        self._fichero.write_text("sí\n" if activos else "no\n", encoding="utf-8")

    def mirar(self, quien, terminal):
        """La ventana `quien` tiene delante esa terminal, o ninguna. Hay que repetirlo antes de `MIRADA` segundos."""
        ahora = self._reloj()
        with self._cerrojo:
            self._miradas = {una: mirada for una, mirada in self._miradas.items() if mirada[1] > ahora and una != quien}
            if terminal is not None:
                self._miradas[quien] = (terminal, ahora + MIRADA)

    def _se_mira(self, terminal):
        ahora = self._reloj()
        with self._cerrojo:
            return any(una == terminal and hasta > ahora for una, hasta in self._miradas.values())

    def de_sesion(self, terminal, suceso):
        """`terminal`, como la describe `Terminales`; `suceso`, de `Seguimiento.sucesos`."""
        if not self._se_mira(terminal["id"]):
            self._avisar("terminal", terminal["id"], terminal["proyecto"], DE_SESION.get(suceso), terminal["titulo"], terminal["id"])

    def de_agente(self, proyecto, agente):
        self._avisar("agente", agente["id"], proyecto, DE_AGENTE.get(agente["estado"]), agente["tarea"], proyecto)

    def _avisar(self, de, id, proyecto, texto, titulo, adonde):
        if texto is None or not self.disponible or not self.activos:
            return
        titulo = titulo if len(titulo) <= LARGO_DEL_TITULO else titulo[: LARGO_DEL_TITULO - 1].rstrip() + "…"
        destino = ("terminal" if de == "terminal" else "proyecto", adonde)
        aviso = (f"{de}:{id}", proyecto, t(texto, titulo=titulo), destino)
        if self._cola:
            self._cola.put(aviso)
        else:
            self._escritorio.mostrar(*aviso)

    def _mandar(self):
        while (aviso := self._cola.get()) is not None:
            try:
                self._escritorio.mostrar(*aviso)
            except Exception:  # que uno falle no deja sin los siguientes
                traceback.print_exc()

    def parar(self):
        if self._cola:
            self._cola.put(None)
        if self._escritorio:
            self._escritorio.parar()


class VigiaDeAgentes:
    """Pregunta por los agentes sin acabar y dice cuándo cambia alguno de forma que interese a la persona.

    `proyectos()` da los nombres, `agentes(nombre)` los de uno (como `Panel._agentes`) y `avisar(nombre, agente)`
    recibe el que acaba, espera respuesta o se para. Al empezar da una vuelta por todos los proyectos, sin
    avisar; después solo pregunta por los que tienen alguno sin acabar. `paso` es una vuelta del hilo.
    """

    SIN_ACABAR = ("trabajando", "esperando")

    def __init__(self, proyectos, agentes, avisar):
        self._proyectos = proyectos
        self._agentes = agentes
        self._avisar = avisar
        self._cerrojo = threading.Lock()
        self._seguidos = {}  # id → (proyecto, estado)
        self._novedad = threading.Event()  # hay uno nuevo al que seguir, o hay que acabar
        self._fin = False

    def seguir(self, proyecto, id, estado="trabajando"):
        with self._cerrojo:
            self._seguidos[id] = (proyecto, estado)
        self._novedad.set()

    def olvidar(self, id):
        """Deja de seguirlo: lo para o lo borra la persona. Devuelve lo que se sabía, para `seguir` si al final no sale."""
        with self._cerrojo:
            return self._seguidos.pop(id, None)

    def primera_vuelta(self):
        for proyecto in self._proyectos():
            for agente in self._preguntar(proyecto) or ():
                if agente["auto"] and agente["estado"] in self.SIN_ACABAR:
                    self.seguir(proyecto, agente["id"], agente["estado"])

    def _preguntar(self, proyecto):
        """Sus agentes, o None si ahora no se sabe: se vuelve a preguntar en la siguiente vuelta."""
        try:
            return self._agentes(proyecto)
        except Exception:
            return None

    def paso(self):
        with self._cerrojo:
            antes = dict(self._seguidos)
        for proyecto in dict.fromkeys(de for de, _ in antes.values()):
            lista = self._preguntar(proyecto)
            if lista is None:
                continue
            ahora = {agente["id"]: agente for agente in lista}
            for id, (de, estado) in antes.items():
                if de == proyecto:
                    self._comparar(id, proyecto, estado, ahora.get(id))

    def _comparar(self, id, proyecto, antes, agente):
        estado = agente["estado"] if agente else None
        with self._cerrojo:
            if self._seguidos.get(id) != (proyecto, antes):
                return  # mientras se preguntaba, la persona lo ha parado
            if estado in self.SIN_ACABAR:
                self._seguidos[id] = (proyecto, estado)
            elif estado != "desconocido":
                del self._seguidos[id]
        # El que ya esperaba una respuesta y para el tope ya avisó: no ha hecho nada más.
        parado = estado == "parado" or (agente or {}).get("sesion_parada")
        if agente and estado not in (antes, "trabajando", "desconocido") and not (antes == "esperando" and parado):
            self._avisar(proyecto, agente)

    def pausa(self):
        """Segundos hasta la siguiente vuelta; None si no hay a quién seguir."""
        with self._cerrojo:
            estados = {estado for _, estado in self._seguidos.values()}
        if not estados:
            return None
        return CADA_AGENTES_QUIETOS if estados == {"esperando"} else CADA_AGENTES

    def empezar(self):
        threading.Thread(target=self._vigilar, name="vigia-de-agentes", daemon=True).start()

    def _vigilar(self):
        for vuelta in self._vueltas():
            try:
                vuelta()
            except Exception:
                traceback.print_exc()

    def _vueltas(self):
        yield self.primera_vuelta
        while not self._fin:
            self._novedad.clear()
            # Con uno nuevo se vuelve a esperar: recién lanzado, puede no salir todavía en la lista.
            if not self._novedad.wait(self.pausa()):
                yield self.paso

    def parar(self):
        self._fin = True
        self._novedad.set()  # si se pierde por poco, el hilo acaba en la siguiente vuelta o con el programa
