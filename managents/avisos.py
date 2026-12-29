"""Avisos de escritorio: que un agente ha acabado, o que una sesión espera a la persona o se ha cortado.

Los manda ManAgents y no la ventana: así llegan con la ventana oculta o cerrada, y también a quien usa
la web. Tres piezas:
- `Escritorio`, que los pone con `notify-send` y, al pulsarlos, abre la aplicación donde toca;
- `Avisos`, que decide si se avisa (interruptor, qué sesión se está mirando) y qué se dice: qué ha pasado, el
  proyecto, el título de la tarea o de la sesión y qué toca hacer. Nunca lo que se ha escrito dentro;
- `VigiaDeAgentes`, que pregunta por los agentes sin acabar aunque nadie mire su proyecto.
"""

import html
import os
import queue
import shutil
import signal
import subprocess
import threading
import time
import traceback
from pathlib import Path

from managents import informe
from managents.idioma import marca, t

APLICACION = "managents-escritorio"
ICONO = "io.github.jesussb_dev.ManAgents"  # el de la aplicación, y su entrada en el menú
MIRADA = 15  # segundos que vale lo último que dijo una ventana de qué se está mirando
CADA_AGENTES = 6  # segundos entre dos preguntas por los agentes sin acabar
CADA_AGENTES_QUIETOS = 30  # si todos esperan una respuesta
ESPERA_MAXIMA = 300  # al que no contesta desde el arranque se le vuelve a preguntar cada vez más tarde, hasta esto
LARGO_DEL_TITULO = 100
ARGUMENTOS_DE_ANTES = 2  # con este código acaba una aplicación que no conoce un argumento

QUIEN = {"opencode": "OpenCode"}  # quién trabaja en la sesión; si no está aquí, Claude
# Por qué espera una sesión, según la herramienta que lo pide: (qué pasa, el detalle).
PIDE_PERMISO = marca("{quien} pide permiso")
PREGUNTA = marca("{quien} te pregunta algo")
CAMBIAR = (PIDE_PERMISO, marca("Quiere cambiar un archivo. Está parado hasta que contestes."))
INTERNET = (PIDE_PERMISO, marca("Quiere consultar internet. Está parado hasta que contestes."))
PARADO = marca("Está parado hasta que contestes.")
ESPERA = {
    None: (marca("{quien} espera tu respuesta"), PARADO),
    "AskUserQuestion": (PREGUNTA, marca("Está parado hasta que elijas una opción.")),
    "Elicitation": (PREGUNTA, PARADO),
    "ExitPlanMode": (marca("{quien} tiene un plan listo"), marca("Está parado hasta que lo apruebes o lo cambies.")),
    "Bash": (PIDE_PERMISO, marca("Quiere ejecutar una orden de terminal. Está parado hasta que contestes.")),
    "Edit": CAMBIAR,
    "Write": CAMBIAR,
    "NotebookEdit": CAMBIAR,
    "Read": (PIDE_PERMISO, marca("Quiere leer un archivo. Está parado hasta que contestes.")),
    "WebFetch": INTERNET,
    "WebSearch": INTERNET,
}
ESPERA_DE_OTRA = (PIDE_PERMISO, PARADO)
# Por qué ha muerto un turno, según la clase de error de Claude Code: (qué pasa, el detalle).
POR_UN_ERROR = marca("{quien} se ha parado por un error")
CUENTA = (POR_UN_ERROR, marca("Hay un problema con la cuenta o con el pago. Abre la sesión para ver cuál."))
CORTADO = {
    # Tras el límite puede seguir solo cuando se renueve, según cómo esté Claude Code: lo dice la sesión.
    "rate_limit": (
        marca("{quien} ha llegado al límite de uso"),
        marca("El turno se ha quedado a medias. Abre la sesión para ver cuándo puede seguir."),
    ),
    "server_error": (POR_UN_ERROR, marca("Ha fallado el servicio, no tu proyecto. Suele pasarse pronto: pídele que siga.")),
    "max_output_tokens": (POR_UN_ERROR, marca("Su respuesta era demasiado larga. Pídele que siga por partes.")),
    "authentication_failed": CUENTA,
    "oauth_org_not_allowed": CUENTA,
    "account_on_hold": CUENTA,
    "billing_error": CUENTA,
    "cloud_credential_error": CUENTA,
}
CORTADO_POR_OTRO = (POR_UN_ERROR, marca("El turno se ha quedado a medias. Abre la sesión para ver por qué."))
# De un agente: (qué pasa, el detalle si se sabe cuánto lleva, y si no).
DE_AGENTE = {
    "terminado": (
        marca("Agente terminado"),
        marca("Ha tardado {tiempo}. Su informe está listo para revisar."),
        marca("Su informe está listo para revisar."),
    ),
    "esperando": (marca("Un agente espera tu respuesta"), PARADO, PARADO),
    "parado": (
        marca("Agente parado sin acabar"),
        marca("Llevaba {tiempo}. Abre su registro para ver por qué."),
        marca("Abre su registro para ver por qué."),
    ),
}
# De una fusión que la persona aprobó: cómo ha acabado. Si no ha entrado, el detalle es su motivo.
DE_FUSION = {
    "con_ci": (marca("Trabajo fusionado"), marca("Ha pasado la CI y ya está en «{principal}».")),
    "fusionada": (marca("Trabajo fusionado"), marca("Ya está en «{principal}». No consta que haya pasado una CI.")),
    "aqui": (marca("Trabajo fusionado"), marca("Está mezclado en la carpeta del proyecto. Sin GitHub no ha pasado ninguna CI.")),
    "fallida": (marca("No se ha fusionado"), None),
}


def aplicacion_instalada():
    """La orden de la aplicación de escritorio, o None. `instalar.sh` la deja en `~/.local/bin`."""
    return shutil.which(APLICACION) or shutil.which(APLICACION, path=Path.home() / ".local" / "bin")


class Escritorio:
    """Pone avisos con `notify-send`. Que falte, sea viejo o falle no es un error: no hay aviso, o va sin botón."""

    def __init__(self, programa=None, aplicacion=aplicacion_instalada):
        self.programa = programa
        self._aplicacion = aplicacion
        self._sabe = None  # las opciones de este `notify-send`: su `--help`
        self._puestos = {}  # clave → su `notify-send`, que sigue vivo hasta que el aviso se pulsa o se cierra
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
        """Quita el anterior de esa `clave` y pone este. `destino`: («terminal», id) o («proyecto», nombre).

        No lo sustituye con `--replace-id`: si Plasma ya lo había retirado de la pantalla, cambiaría el del historial
        sin volver a enseñarlo.
        """
        if not self.disponible:
            return
        aplicacion = self._aplicacion() if "--action" in self._ayuda() else None
        orden = [self.programa, "--app-name=ManAgents", f"--icon={ICONO}", f"--hint=string:desktop-entry:{ICONO}"]
        with self._cerrojo:
            anterior = self._puestos.pop(clave, None)
        if anterior:
            self._quitar(anterior)
            try:
                anterior.wait(1)
            except subprocess.TimeoutExpired:
                pass  # uno que no se deja no quita el nuevo
        con_numero = "--print-id" in self._ayuda()
        if con_numero:
            orden.append("--print-id")
        leer = escribir = None
        if aplicacion:
            orden += [f"--action=default={t('Abrir')}", f"--action=abrir={t('Abrir')}"]
            if "--activation-token-fd" in self._ayuda():
                leer, escribir = os.pipe()
                orden.append(f"--activation-token-fd={escribir}")
        elif "--wait" in self._ayuda():
            orden.append("--wait")  # sin botón también tiene que seguir vivo, para poder quitarlo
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
        if con_numero:
            proceso.stdout.readline()  # su número: ya está puesto
        if aplicacion or "--wait" in self._ayuda():  # uno viejo avisa y acaba: no hay nada que quitar después
            with self._cerrojo:
                self._puestos[clave] = proceso
        threading.Thread(target=self._esperar, args=(clave, proceso, aplicacion, leer, destino), name="aviso", daemon=True).start()

    @staticmethod
    def _quitar(proceso):
        if proceso.poll() is None:
            proceso.send_signal(signal.SIGINT)  # con ella, `notify-send` cierra su aviso

    def _esperar(self, clave, proceso, aplicacion, leer, destino):
        """Hilo de cada aviso: hasta que se pulsa, se cierra o lo quita el siguiente."""
        with proceso.stdout as salida:
            pulsado = salida.read().strip()
        proceso.wait()
        ficha = ""
        if leer is not None:
            with os.fdopen(leer, encoding="utf-8", errors="replace") as tubo:
                ficha = tubo.read().strip()
        with self._cerrojo:
            if self._puestos.get(clave) is proceso:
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
        for proceso in puestos:
            self._quitar(proceso)


class Avisos:
    """Cuándo se avisa y qué se dice. Sin `escritorio` (las pruebas, la demostración) no avisa nunca."""

    def __init__(self, datos, escritorio=None, reloj=time.monotonic, hoy=time.time, hilo=True):
        self._fichero = Path(datos) / "avisos"
        self._escritorio = escritorio
        self._reloj = reloj
        self._hoy = hoy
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
        if self._se_mira(terminal["id"]):
            return
        if suceso["que"] == "espera":
            que, detalle = ESPERA.get(suceso["para"], ESPERA_DE_OTRA)
            detalle = t(detalle)
        elif suceso["que"] == "cortado":
            que, detalle = CORTADO.get(suceso["error"], CORTADO_POR_OTRO)
            detalle = t(detalle)
        else:
            que, tiempo, archivos = marca("{quien} ha terminado"), informe._lapso(suceso["segundos"]), suceso["archivos"]
            if not archivos:
                detalle = t("Ha trabajado {tiempo}. Te toca seguir.", tiempo=tiempo)
            elif archivos == 1:
                detalle = t("Ha trabajado {tiempo} y ha cambiado un archivo. Te toca seguir.", tiempo=tiempo)
            else:
                detalle = t("Ha trabajado {tiempo} y ha cambiado {n} archivos. Te toca seguir.", tiempo=tiempo, n=archivos)
        que = t(que, quien=QUIEN.get(terminal.get("herramienta"), "Claude"))
        self._avisar("terminal", terminal["id"], terminal["proyecto"], que, terminal["titulo"], detalle, terminal["id"])

    def de_agente(self, proyecto, agente, terminal=None):
        """`terminal`: la pestaña en la que está adjuntado, si la hay; de la que se está mirando no se avisa."""
        if agente["estado"] not in DE_AGENTE or (terminal is not None and self._se_mira(terminal)):
            return
        que, con_tiempo, sin_tiempo = DE_AGENTE[agente["estado"]]
        lleva = self._lleva(agente)
        detalle = t(con_tiempo, tiempo=informe._lapso(lleva)) if lleva is not None else t(sin_tiempo)
        self._avisar("agente", agente["id"], proyecto, t(que), agente.get("nombre") or agente["tarea"], detalle, proyecto)

    def de_fusion(self, estado, tarea):
        """`estado`, de `fusion.Fusiones`: lo que la persona aprobó ya está dentro, o se ha parado y por qué."""
        como = estado["paso"]
        if como == "fusionada":
            como = "aqui" if not estado["repo"] else "con_ci" if estado.get("con_ci") else como
        que, detalle = DE_FUSION[como]
        detalle = t(detalle, principal=estado["principal"]) if detalle else estado["motivo"]
        self._avisar("fusion", estado["agente"], estado["proyecto"], t(que), tarea, detalle, estado["proyecto"])

    def _lleva(self, agente):
        """Segundos desde que se lanzó; None si no se sabe cuándo, o si acabó antes de que lo parase el tope."""
        desde = None if agente.get("sesion_parada") else informe.segundos_de(agente.get("desde"))
        return None if desde is None else self._hoy() - desde

    def _avisar(self, de, id, proyecto, que, titulo, detalle, adonde):
        if not self.disponible or not self.activos:
            return
        titulo = titulo if len(titulo) <= LARGO_DEL_TITULO else titulo[: LARGO_DEL_TITULO - 1].rstrip() + "…"
        destino = ("terminal" if de == "terminal" else "proyecto", adonde)
        aviso = (f"{de}:{id}", f"{proyecto} · {que}", t("«{titulo}»", titulo=titulo) + f"\n{detalle}", destino)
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

    `proyectos()` da los nombres, `agentes(nombre)` los de uno y las herramientas que no contestan (como
    `Panel._los_que_contestan`) y `avisar(nombre, agente)` recibe el que acaba, espera respuesta o se para. Al empezar da una vuelta por todos los proyectos, sin
    avisar; después solo pregunta por los que tienen alguno sin acabar. `paso` es una vuelta del hilo.

    El proyecto que no contesta en la primera, o que contesta a medias, queda pendiente, y se le vuelve a preguntar cada vez
    más tarde. De su primera respuesta tampoco se avisa: un agente ya acabado pudo hacerlo antes de arrancar, y la lista no
    dice cuándo.
    """

    SIN_ACABAR = ("trabajando", "esperando")

    def __init__(self, proyectos, agentes, avisar, reloj=time.monotonic):
        self._proyectos = proyectos
        self._agentes = agentes
        self._avisar = avisar
        self._cerrojo = threading.Lock()
        self._reloj = reloj
        self._seguidos = {}  # id → (proyecto, estado)
        self._olvidados = {}  # id → lo que se sabía de él: no se sigue aunque salga en la primera respuesta de su proyecto
        # Solo los toca el hilo. Proyectos que aún no han contestado; None, que ni siquiera se sabe cuáles hay.
        self._pendientes = []
        self._espera = 0  # segundos entre los dos últimos intentos con los pendientes
        self._reintento = 0  # cuándo toca el siguiente, en el `reloj`
        self._novedad = threading.Event()  # hay uno nuevo al que seguir, o hay que acabar
        self._fin = False

    def seguir(self, proyecto, id, estado="trabajando"):
        with self._cerrojo:
            self._seguidos[id] = (proyecto, estado)
        self._novedad.set()

    def olvidar(self, id):
        """Deja de seguirlo: lo para o lo borra la persona. Devuelve lo que se sabía; si al final no sale, `recuperar`."""
        with self._cerrojo:
            self._olvidados[id] = self._seguidos.pop(id, None)
            return self._olvidados[id]

    def recuperar(self, id):
        """Al final no se ha parado: se le sigue como antes, si se le seguía o ha salido mientras tanto."""
        with self._cerrojo:
            sabido = self._olvidados.pop(id, None)
        if sabido:
            self.seguir(sabido[0], id, sabido[1])

    def primera_vuelta(self):
        self._pendientes, self._espera, self._reintento = None, 0, self._reloj()
        self.paso()

    def _quedan_pendientes(self):
        return self._pendientes is None or bool(self._pendientes)

    def _repasar_pendientes(self):
        """Los que haya ahora: uno que se ha borrado no va a contestar nunca."""
        try:
            hay = self._proyectos()
        except Exception:
            traceback.print_exc()
            return
        self._pendientes = [proyecto for proyecto in hay if self._pendientes is None or proyecto in self._pendientes]

    def _empezar_a_seguir(self, proyecto, lista):
        """Con lo que contesta un pendiente. Del que se lanzó desde aquí, o ya se sigue, se sabe más: se deja como está."""
        with self._cerrojo:
            for agente in lista:
                if agente["auto"] and agente["estado"] in self.SIN_ACABAR:
                    donde = self._olvidados if agente["id"] in self._olvidados else self._seguidos
                    donde[agente["id"]] = donde.get(agente["id"]) or (proyecto, agente["estado"])

    def _preguntar(self, proyecto):
        """Sus agentes y quién no contesta, o None si ahora no se sabe: se vuelve a preguntar en la siguiente vuelta."""
        try:
            return self._agentes(proyecto)
        except Exception:
            return None

    def paso(self):
        with self._cerrojo:
            antes = dict(self._seguidos)
        proyectos = [de for de, _ in antes.values()]
        toca = self._quedan_pendientes() and self._reloj() >= self._reintento
        if toca:
            self._repasar_pendientes()
            proyectos += self._pendientes or ()
        for proyecto in dict.fromkeys(proyectos):
            contestado = self._preguntar(proyecto)
            if contestado is None:
                continue
            lista, fallos = contestado
            if proyecto in (self._pendientes or ()):
                self._empezar_a_seguir(proyecto, lista)
                if not fallos:
                    self._pendientes.remove(proyecto)
            ahora = {agente["id"]: agente for agente in lista}
            for id, (de, estado) in antes.items():
                if de == proyecto and (id in ahora or not fallos):  # el que falta en una lista a medias no ha desaparecido
                    self._comparar(id, proyecto, estado, ahora.get(id))
        if toca:  # desde que acaba: con muchos que no contestan, la vuelta puede durar más que la espera
            self._espera = min(self._espera * 2, ESPERA_MAXIMA) or CADA_AGENTES
            self._reintento = self._reloj() + self._espera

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
        """Segundos hasta la siguiente vuelta; None si no hay a quién seguir ni proyecto pendiente."""
        with self._cerrojo:
            estados = {estado for _, estado in self._seguidos.values()}
        esperas = []
        if estados:
            esperas.append(CADA_AGENTES_QUIETOS if estados == {"esperando"} else CADA_AGENTES)
        if self._quedan_pendientes():
            esperas.append(max(0, self._reintento - self._reloj()))
        return min(esperas, default=None)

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
