"""El agente autónomo con OpenCode: una sesión de `opencode run` sin nadie delante, en su worktree,
con su tope de tiempo.

OpenCode no tiene sesiones en segundo plano como `claude --bg`: cada agente es una unidad de systemd
de usuario (`managents-opencode-<id>`) que ejecuta `opencode run --auto` y termina al acabar su turno. El
tope lo lleva la propia unidad (`RuntimeMaxSec`), y cómo acabó lo escribe systemd al pararla
(`ExecStopPost`) en la carpeta del agente, dentro de los datos de ManAgents. Lo comprobado con la 1.19.6,
y por qué es así, está en `docs/herramientas/opencode.md` · «El agente autónomo».

El worktree y su rama los crea ManAgents, en el mismo sitio y con el mismo nombre que los de Claude
Code (`<repo>/.claude/worktrees/auto-…`, rama `worktree-auto-…`): el informe y el borrado los tratan
igual.
"""

import contextlib
import json
import os
import pwd
import re
import secrets
import shutil
import time
from datetime import datetime
from pathlib import Path

from managents import agentes, aislamiento, boveda, encuentro, informe, servicios, sesiones, vivo
from managents.herramientas import opencode_base
from managents.herramientas.base import FalloDeHerramienta, NoEstaInstalada
from managents.idioma import largo, t

ESPERA_DE_LANZAMIENTO = 30  # segundos para crear el worktree o arrancar la unidad
ESPERA_DE_PARADA = 5  # segundos que se espera a que la unidad deje de estar activa tras «Parar»
_PAUSA = 0.25
GRACIA_DEL_TOPE = 5  # segundos entre el SIGTERM del tope y el SIGKILL: OpenCode no se para con SIGTERM
ACTIVOS = ("active", "activating", "deactivating", "reloading", "refreshing")
_ID = re.compile(r"[0-9a-f]{8}")
# Lo que se le pasa a la unidad del entorno de ManAgents: el gestor de systemd de usuario no lo hereda, y
# sin ellas OpenCode usaría otra base y otra configuración que las que lee el panel.
ENTORNO = ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME")
# Las reglas 1 y 2 hechas permisos. Comprobado: sin `git * push*`, `git -C . push` se cuela; las
# líneas compuestas (`cd . && git push`) las mira orden a orden. El informe las sigue buscando por su
# texto (`informe.prohibidas`): estas reglas no ven todo.
NEGADAS = ("git push*", "git * push*", "git merge*", "git * merge*", "gh pr *")
# Lo que ejecuta la unidad: a OpenCode y, si muere al abrir su base porque otro la tenía bloqueada, otra vez, hasta cinco.
# La 1.19.6 pone `journal_mode` antes que `busy_timeout`, así que en ese momento no espera nada. Solo si no ha dejado
# ningún suceso: con la sesión empezada, repetir sería hacer la tarea dos veces. `$$` es un `$` para systemd.
CON_REINTENTO = """n=0
while :; do
  "$$@"; codigo=$$?
  [ $$codigo -ne 0 ] && [ $$n -lt 5 ] && [ ! -s "$${MANAGENTS_FIN%/*}/sucesos.jsonl" ] &&
    tail -n 1 "$${MANAGENTS_FIN%/*}/errores.txt" | grep -q "database is locked" || exit $$codigo
  n=$$((n + 1)); sleep 1
done"""
# `ssh` no mira de quién es su fichero principal, solo los que incluye y el de la persona.
SSH_PRINCIPAL = Path("/etc/ssh/ssh_config")
_LEIDO_POR_SSH = re.compile(r"debug1: Reading configuration data (/.+)")
_CLAVES_DE_RESUMEN = ("command", "filePath", "name", "pattern", "url", "description", "prompt")


class Fallo(FalloDeHerramienta):
    pass


class Ilegible(Fallo):
    """El `agente.json` de un agente está, pero no se puede leer o no se entiende. Su texto dice cuál es y por qué.

    No es lo mismo que no tener agente: su unidad puede estar en marcha."""


def unidad(identificador):
    return f"managents-opencode-{identificador}"


def _exigir_id(identificador):
    if not (isinstance(identificador, str) and _ID.fullmatch(identificador)):
        raise Fallo(t("Eso no es el identificador de un agente."))


def configuracion_del_agente(instrucciones, boveda, afirmaciones):
    """Lo que la sesión del agente lleva en `OPENCODE_CONFIG_CONTENT`: sus instrucciones, las skills de la
    bóveda y los permisos. Fuera de su worktree solo escribe en la bóveda (la marca de su tarea), en la
    carpeta de sus afirmaciones y en /tmp. Lo que estos permisos no ven lo para la unidad (`rutas_escribibles`)."""
    return {
        "instructions": [str(instrucciones)],
        "skills": [str(Path(boveda) / "Agente" / "Skills")],
        "permission": {
            "bash": {"*": "allow", **{patron: "deny" for patron in NEGADAS}},
            "external_directory": {
                "*": "deny",
                f"{boveda}/*": "allow",
                f"{Path(afirmaciones).parent}/*": "allow",
                "/tmp/*": "allow",
            },
        },
    }


def lista_de_rutas(rutas):
    """Rutas para una propiedad de systemd que admite varias, cada una entre comillas."""
    return " ".join('"' + str(ruta).replace("\\", "\\\\").replace('"', '\\"') + '"' for ruta in rutas)


def rutas_escribibles(worktree, git_comun, boveda, afirmaciones, carpeta, datos, entorno):
    """Lo único del disco en lo que escribe el agente. `git_comun` es donde el repo guarda los commits de
    todos sus worktrees. El `-` de delante es de systemd: si esa ruta no existe, no pasa nada."""
    casa = Path(entorno.get("HOME") or _casa())
    de_opencode = [
        *([Path(datos)] if datos is not None else []),
        Path(entorno.get("XDG_DATA_HOME") or casa / ".local" / "share") / "opencode",
        Path(entorno.get("XDG_STATE_HOME") or casa / ".local" / "state") / "opencode",
        Path(entorno.get("XDG_CACHE_HOME") or casa / ".cache"),
    ]
    quizas = dict.fromkeys([*de_opencode, *(casa / cache for cache in aislamiento.CACHES)])
    return [worktree, git_comun, boveda, Path(afirmaciones).parent, carpeta, "/tmp", *(f"-{ruta}" for ruta in quizas)]


def _casa():
    """La carpeta personal de verdad, diga lo que diga HOME."""
    return pwd.getpwuid(os.getuid()).pw_dir


def _sin_la_llave_del_panel(entorno):
    """Con la llave (`encuentro.py`) el agente podría abrir desde el panel una sesión sin este aislamiento. La carpeta
    se crea aquí si no está: una ruta que aún no existe no se puede ocultar."""
    carpeta = encuentro.carpeta(entorno)
    if carpeta is None:
        return []
    carpeta.mkdir(mode=0o700, exist_ok=True)
    return ["-p", f"InaccessiblePaths={lista_de_rutas([carpeta])}"]


def _montadas(copias):
    """Cada copia, en solo lectura encima de su original. El `-` es por si la copia ya no está: sin él, systemd no podría
    ejecutar tampoco lo de al parar."""
    return [
        parte for copia, original in copias
        for parte in ("-p", f"BindReadOnlyPaths={lista_de_rutas([f'-{copia}'])}:{lista_de_rutas([original])}")
    ]


def orden_de_lanzamiento(
    identificador, carpeta, worktree, opencode, modelo, nombre, encargo, minutos, conf, entorno, escribibles, afirmaciones,
    copias=(),
):
    """La unidad de systemd que ejecuta al agente. `carpeta` es la suya en los datos de ManAgents: ahí
    escribe systemd lo que sale (sus sucesos y sus errores) y cómo acabó (`fin`). Todo el disco es de solo
    lectura menos `escribibles`: los permisos de OpenCode no ven las redirecciones ni lo que hace un guion."""
    variables = [f"--setenv={clave}={entorno[clave]}" for clave in ("PATH", *ENTORNO) if entorno.get(clave)]
    # Sin ningún `$`: escritos `$$`, systemd 255 los dobla al guardar la unidad, y tras un `daemon-reload` el shell leía su
    # PID en vez de la variable y no apuntaba nada. El prefijo `:` lo evita ahí, pero en la 249 se pierde la orden entera.
    al_parar = "/bin/sh -c 'echo `printenv SERVICE_RESULT EXIT_CODE EXIT_STATUS` > \"`printenv MANAGENTS_FIN`\"'"
    # systemd se salta el aislamiento sin avisar si no puede ponerlo: si la carpeta personal sigue siendo
    # escribible, la unidad no arranca. `$$` es un `$` para el shell.
    antes = "/bin/sh -c '! test -w \"$$MANAGENTS_CASA\"'"
    return [
        "systemd-run",
        "--user",
        "--quiet",
        "--collect",
        f"--unit={unidad(identificador)}",
        f"--description=ManAgents · agente {identificador} de OpenCode",
        f"--working-directory={worktree}",
        "-p",
        f"RuntimeMaxSec={minutos * 60}",
        "-p",
        f"TimeoutStopSec={GRACIA_DEL_TOPE}",
        "-p",
        f"StandardOutput=file:{Path(carpeta) / 'sucesos.jsonl'}",
        "-p",
        f"StandardError=file:{Path(carpeta) / 'errores.txt'}",
        "-p",
        "PrivateUsers=yes",  # sin él, un systemd de usuario anterior al 254 no puede montar nada; desde el 254 ya va incluido
        "-p",
        "ProtectSystem=strict",
        "-p",
        "ProtectHome=read-only",  # `strict` no toca /home
        "-p",
        f"ReadWritePaths={lista_de_rutas(escribibles)}",
        *_sin_la_llave_del_panel(entorno),
        *_montadas(copias),
        "-p",
        f"ExecStartPre={antes}",
        "-p",
        f"ExecStopPost={al_parar}",
        f"--setenv=MANAGENTS_FIN={Path(carpeta) / 'fin'}",
        f"--setenv=MANAGENTS_CASA={_casa()}",
        f"--setenv=MANAGENTS_NOMBRE={vivo.fichero_de_nombre(afirmaciones)}",
        *variables,
        f"--setenv=OPENCODE_CONFIG_CONTENT={json.dumps(conf, ensure_ascii=False)}",
        "--",
        "/bin/sh",
        "-c",
        CON_REINTENTO,
        "sh",
        *servicios.tal_cual(
            [opencode, "run", "--auto", "--format", "json", "--title", nombre, "--dir", str(worktree), "-m", modelo, encargo]
        ),
    ]


def _fecha(segundos):
    return informe._hora_de_ms(segundos * 1000) or ""


def _resumen(entrada):
    if isinstance(entrada, dict):
        for clave in _CLAVES_DE_RESUMEN:
            if isinstance(entrada.get(clave), str):
                return agentes._una_linea(entrada[clave], 200)
    return agentes._una_linea(json.dumps(entrada, ensure_ascii=False), 200)


def _lineas(creada, datos, papel):
    """Lo que una parte aporta al registro: encargos, texto y herramientas."""
    if not isinstance(datos, dict):
        return
    hora = agentes._hora(informe._hora_de_ms(creada))
    if datos.get("type") == "text" and str(datos.get("text", "")).strip() and not datos.get("synthetic"):
        if papel == "user":
            yield f"{hora}{t('Encargo:')} {agentes._una_linea(datos['text'], 600)}"
        else:
            yield f"{hora}{str(datos['text']).strip()}"
    elif datos.get("type") == "tool" and isinstance(datos.get("state"), dict):
        estado = datos["state"]
        yield f"{hora}▸ {datos.get('tool')}: {_resumen(estado.get('input'))}"
        if estado.get("status") == "error":
            yield f"{hora}✗ {agentes._una_linea(estado.get('error') or '')}"


class AgentesDeOpenCode:
    """Lanza, lista, para y borra los agentes de OpenCode de un proyecto, y lee lo que hicieron."""

    def __init__(
        self, carpeta, opencode="opencode", datos=None, ejecutar=servicios.ejecutar, entorno=None, camino=None,
        ahora=datetime.now, reloj=time.time, dormir=time.sleep, nuevo_id=None, buscar=shutil.which,
    ):
        self.carpeta = Path(carpeta) if carpeta is not None else None  # la de los agentes, en los datos de ManAgents
        self.opencode = opencode
        self.datos = Path(datos) if datos is not None else None  # la de la base de OpenCode
        self.ejecutar = ejecutar
        self.buscar = buscar
        self.entorno = dict(os.environ if entorno is None else entorno)
        if camino is None:
            camino = servicios.camino_heredado()
        if camino:
            self.entorno["PATH"] = camino
        self.ahora = ahora
        self.reloj = reloj
        self.dormir = dormir
        self.nuevo_id = nuevo_id or (lambda: secrets.token_hex(4))

    # ---------- Lo apuntado de cada agente ----------

    def _suya(self, identificador):
        self._suya_o_ninguna()
        return self.carpeta / identificador

    def _leer(self, identificador):
        """Lo que apuntó `lanzar`, o None si no hay fichero. Si lo hay y no se puede leer, `Ilegible`."""
        if self.carpeta is None:
            return None
        ruta = self._suya(identificador) / "agente.json"
        try:
            apunte = json.loads(ruta.read_text(encoding="utf-8"))
        except (FileNotFoundError, NotADirectoryError):
            return None
        except OSError as error:
            motivo = error.strerror or error
        except ValueError as error:
            motivo = t("está roto: {motivo}", motivo=error)
        else:
            if isinstance(apunte, dict) and apunte.get("id") == identificador and apunte.get("ruta") and isinstance(apunte["ruta"], str):
                return apunte
            motivo = t("no son los suyos, o no dicen de qué proyecto es")
        raise Ilegible(t("No se pudieron leer los datos del agente {id} en {ruta}: {motivo}", id=identificador, ruta=ruta, motivo=motivo))

    def _suya_o_ninguna(self):
        if self.carpeta is None:
            raise Fallo(t("ManAgents no le ha dado a OpenCode dónde apuntar sus agentes."))

    def instalada(self):
        return self.buscar(self.opencode) is not None

    def hay_alguno(self):
        """Si lanzó alguno que no se ha borrado, aunque OpenCode ya no esté: cada uno es una unidad de systemd y su carpeta."""
        try:
            return self.carpeta is not None and any(map(_ID.fullmatch, os.listdir(self.carpeta)))
        except (FileNotFoundError, NotADirectoryError):
            return False
        except OSError:  # no se sabe: que lo diga `listar`
            return True

    def _todos(self):
        """(lo apuntado de cada uno, {id: por qué} de los que no se puede leer)."""
        hallados, ilegibles = [], {}
        if self.carpeta is None:
            return hallados, ilegibles
        try:
            nombres = sorted(os.listdir(self.carpeta))
        except (FileNotFoundError, NotADirectoryError):
            return hallados, ilegibles
        except OSError as error:
            raise Fallo(t("No se puede leer {ruta}: {motivo}", ruta=self.carpeta, motivo=error.strerror or error)) from error
        for nombre in filter(_ID.fullmatch, nombres):
            try:
                apunte = self._leer(nombre)
            except Ilegible as fallo:
                ilegibles[nombre] = str(fallo)
                continue
            if apunte:
                hallados.append(apunte)
        return hallados, ilegibles

    def _del_proyecto(self, proyecto, identificador):
        _exigir_id(identificador)
        apunte = self._leer(identificador)
        if not apunte or not _misma(apunte.get("ruta"), proyecto.ruta):
            raise Fallo(t("«{proyecto}» no tiene ese agente de OpenCode.", proyecto=proyecto.nombre))
        return apunte

    def _como_acabo(self, identificador):
        """(resultado de systemd, cuándo acabó en segundos), o (None, None) si no consta. De un `fin` vacío o que no es texto
        solo consta cuándo: se escribe una vez, al pararse la unidad."""
        fin = self._suya(identificador) / "fin"
        try:
            cuando = fin.stat().st_mtime
            texto = fin.read_text(encoding="utf-8")
        except OSError:
            return None, None
        except ValueError:
            return None, cuando
        return (texto.split() or [None])[0], cuando

    def como_se_paro(self, identificador):
        """(por qué, cuándo) se paró, de lo que apuntó systemd (`informe.TOPE`, `SOLO` u `OTRO`), o (None, None) si no consta."""
        resultado, cuando = self._como_acabo(identificador)
        if resultado is None:
            return None, None
        if resultado in ("signal", "success"):  # el SIGKILL de «Parar», o de otro
            return informe.OTRO, cuando
        if resultado != "timeout":
            return informe.SOLO, cuando
        # Al apagar el equipo también acaba en `timeout`, porque no se para con SIGTERM: del tope, solo si le dio tiempo.
        try:
            apunte = self._leer(identificador) or {}
        except Ilegible:  # no se sabe cuándo empezó
            return None, None
        desde, tope = apunte.get("desde"), apunte.get("tope")
        antes = informe._numero(desde) and informe._numero(tope) and cuando - desde < tope * 60
        return (informe.OTRO if antes else informe.TOPE), cuando

    # ---------- Órdenes ----------

    def _correr(self, orden, directorio=None, espera=servicios.ESPERA_DE_CONSULTA):
        try:
            resultado = self.ejecutar(orden, directorio=directorio, espera=espera)
        except OSError as error:
            raise Fallo(t("No se pudo ejecutar «{orden}»: {error}.", orden=orden[0], error=error.strerror or error)) from error
        if resultado.codigo is None:
            raise Fallo(t("«{orden}» no ha contestado a tiempo.", orden=f"{Path(orden[0]).name} {orden[1]}"))
        return resultado

    def _git(self, *argumentos, donde, espera=servicios.ESPERA_DE_CONSULTA):
        return self._correr(["git", "-C", str(donde), *argumentos], espera=espera)

    def _copias_para_ssh(self, suya):
        """(copia, original) de cada fichero de root que `ssh` lee y que dentro de la unidad rechazaría: allí lo de root
        sale como de `nobody`, y da «Bad owner or permissions» aunque nadie más pueda escribirlo. Una copia de la persona le
        vale, y dice lo mismo. Cuáles son lo dice `ssh`, que sigue los `Include`. Si algo de esto falla, el agente se lanza
        igual: solo le faltará `ssh`."""
        try:  # una dirección y no un nombre, para que no lo busque en la red
            dicho = self._correr(["ssh", "-G", "-v", "127.0.0.1"]).error
        except Fallo:
            return []
        leidos = [hallado[1] for hallado in map(_LEIDO_POR_SSH.fullmatch, dicho.splitlines()) if hallado]
        copias = []
        for original in dict.fromkeys(Path(ruta).resolve() for ruta in leidos if Path(ruta) != SSH_PRINCIPAL):
            copia = suya / "ssh" / f"{len(copias)}.conf"
            if set(f"{copia}{original}") & set("\"'\\"):  # con comillas, systemd (255 y 262) no arranca la unidad
                continue
            with contextlib.suppress(OSError):
                datos = original.stat()
                if datos.st_uid != 0 or datos.st_mode & 0o022:  # lo que `ssh` rechaza también fuera se queda como está
                    continue
                copia.parent.mkdir(exist_ok=True)
                copia.write_bytes(original.read_bytes())
                copia.chmod(0o600)  # con un umask de 002, el grupo podría escribirla y `ssh` la rechazaría
                copias.append((copia, original))
        return copias

    def _activos(self, identificadores):
        """Cuáles tienen su unidad en marcha (o arrancando, o parándose)."""
        if not identificadores:
            return set()
        resultado = self._correr(["systemctl", "--user", "is-active", *(unidad(i) for i in identificadores)])
        estados = resultado.salida.split()
        if len(estados) != len(identificadores):
            raise Fallo(t("systemctl no ha dicho cómo están los agentes: {motivo}", motivo=servicios.motivo(resultado)))
        return {i for i, estado in zip(identificadores, estados) if estado in ACTIVOS}

    def _deshacer(self, proyecto, identificador, suya, worktree, rama):
        """Quita lo creado para un agente que no ha llegado a arrancar: aún no tiene nada suyo. Que falle un paso no quita
        los demás. Se empieza por parar su unidad: que systemd no contestara a tiempo no quiere decir que no arrancara."""
        for paso in (
            lambda: self._correr(["systemctl", "--user", "kill", "--signal=KILL", unidad(identificador)]),
            lambda: self._git("worktree", "remove", "--force", str(worktree), donde=proyecto.ruta),
            lambda: self._git("branch", "-D", rama, donde=proyecto.ruta),
        ):
            with contextlib.suppress(Fallo):
                paso()
        shutil.rmtree(suya, ignore_errors=True)

    # ---------- Lo que pide el panel ----------

    def lanzar(self, proyecto, configuracion, tarea, modelo, apuntar=lambda lo_suyo: None):
        if tarea.hecha or not tarea.auto:
            raise Fallo(t("El agente solo toma tareas abiertas marcadas con #auto."))
        if not modelo:
            raise Fallo(t("OpenCode no tiene modelo: el agente no se lanza con uno que elija OpenCode por su cuenta."))
        nombre = agentes.worktree(tarea.primera)
        worktree = Path(proyecto.ruta) / ".claude" / "worktrees" / nombre
        rama = f"worktree-{nombre}"
        if worktree.exists():
            raise Fallo(
                t(
                    "Esa tarea ya tiene el worktree de un agente anterior ({worktree}). Revisa su rama y borra ese agente "
                    "antes de lanzar otro.", worktree=worktree)
            )
        identificador = self.nuevo_id()
        while self._suya(identificador).exists() or informe.hay_apunte(configuracion.datos, identificador):
            identificador = self.nuevo_id()

        base = self._git("rev-parse", "HEAD", donde=proyecto.ruta)
        if base.codigo != 0:
            raise Fallo(t("No se pudo saber de qué commit sale su worktree: {motivo}", motivo=servicios.motivo(base)))
        comun = self._git("rev-parse", "--path-format=absolute", "--git-common-dir", donde=proyecto.ruta)
        if comun.codigo != 0 or not comun.salida.strip():
            raise Fallo(t("No se pudo saber dónde guarda git sus commits: {motivo}", motivo=servicios.motivo(comun)))
        original = self._git("symbolic-ref", "--short", "-q", "HEAD", donde=proyecto.ruta)
        try:
            creado = self._git("worktree", "add", "-b", rama, str(worktree), "HEAD", donde=proyecto.ruta, espera=ESPERA_DE_LANZAMIENTO)
        except Fallo:  # cortado a medias. Con `-d`, no `-D`: si la rama ya estaba y tiene commits, no se pierden
            for paso in (("worktree", "remove", "--force", str(worktree)), ("branch", "-d", rama)):
                with contextlib.suppress(Fallo):
                    self._git(*paso, donde=proyecto.ruta)
            raise
        if creado.codigo != 0:
            raise Fallo(t("No se pudo crear su worktree: {motivo}", motivo=servicios.motivo(creado)))

        suya = self._suya(identificador)
        try:
            afirmaciones, guardado = informe.rutas(proyecto.notas, configuracion.datos, proyecto.nombre, nombre, self.ahora())
            afirmaciones.parent.mkdir(parents=True, exist_ok=True)
            suya.mkdir(parents=True)
            fichero = suya / "instrucciones.md"
            reglas = agentes.instrucciones(proyecto, configuracion, tarea, rutas=(afirmaciones, guardado))
            nombrarse = largo("ponerse-nombre", orden=vivo.orden_de_nombrar())
            fichero.write_text(f"{reglas.rstrip()}\n\n{nombrarse}", encoding="utf-8")
            apunte = {
                "id": identificador,
                "proyecto": proyecto.nombre,
                "ruta": str(proyecto.ruta),
                "worktree": str(worktree),
                "rama": rama,
                "base": base.salida.strip(),
                "rama_original": original.salida.strip() if original.codigo == 0 else None,
                "nombre": agentes.nombre_de_sesion(proyecto.nombre, tarea.primera),
                "tarea": agentes.titulo(tarea.primera),
                "modelo": modelo,
                "tope": configuracion.tope_agente,
                "desde": self.reloj(),
            }
            boveda._escribir(suya / "agente.json", json.dumps(apunte, ensure_ascii=False, indent=1))

            conf = configuracion_del_agente(fichero, configuracion.boveda, afirmaciones)
            orden = orden_de_lanzamiento(
                identificador, suya, worktree, self.opencode, modelo, apunte["nombre"], agentes.encargo(proyecto, tarea),
                configuracion.tope_agente, conf, self.entorno,
                rutas_escribibles(
                    worktree, comun.salida.strip(), configuracion.boveda, afirmaciones, suya, self.datos, self.entorno
                ),
                afirmaciones, self._copias_para_ssh(suya),
            )
            lo_suyo = {
                "tope": configuracion.tope_agente, "modelo": modelo, "afirmaciones": str(afirmaciones), "informe": str(guardado),
            }
            apuntar(lo_suyo)
            resultado = self._correr(orden, directorio=str(worktree), espera=ESPERA_DE_LANZAMIENTO)
            if resultado.codigo != 0:
                raise Fallo(t("No se pudo arrancar su unidad de systemd: {motivo}", motivo=servicios.motivo(resultado)))
        except BaseException:
            self._deshacer(proyecto, identificador, suya, worktree, rama)
            raise
        return {"id": identificador, **lo_suyo}

    def listar(self, proyecto):
        """Los agentes de OpenCode del proyecto, también los que ya acabaron; el más reciente, primero. Los que tienen
        ilegible lo apuntado salen en todos: de qué proyecto son lo decía ese fichero."""
        apuntes, ilegibles = self._todos()
        suyos = [apunte for apunte in apuntes if _misma(apunte.get("ruta"), proyecto.ruta)]
        activos = self._activos([*(apunte["id"] for apunte in suyos), *ilegibles])
        lista = [self._ilegible(identificador, motivo, identificador in activos) for identificador, motivo in ilegibles.items()]
        for apunte in suyos:
            vivo = apunte["id"] in activos
            resultado, _ = (None, None) if vivo else self._como_acabo(apunte["id"])
            if vivo:
                estado = "trabajando"
            elif resultado == "success":
                estado = "terminado"
            else:  # el tope, «Parar», un fallo, o una unidad que ya no está y de la que no consta cómo acabó
                estado = "parado"
            sesion = self._sesion_de(apunte)
            lista.append({
                "id": apunte["id"],
                "nombre": apunte.get("nombre", ""),
                "tarea": apunte.get("tarea", ""),
                "auto": True,
                "estado": estado,
                "vivo": vivo,
                "desde": _fecha(apunte["desde"]) if informe._numero(apunte.get("desde")) else "",
                "rama": apunte.get("rama"),
                "sesion": sesion,
                "adjuntable": bool(sesion) and not vivo,
            })
        return sorted(lista, key=lambda agente: agente["desde"], reverse=True)

    def _ilegible(self, identificador, motivo, vivo):
        """Uno del que solo se sabe lo que no estaba en su `agente.json`: su unidad, cómo acabó y cuándo se lanzó."""
        resultado, _ = (None, None) if vivo else self._como_acabo(identificador)
        try:  # se escriben justo antes de lanzarlo, y no se vuelven a tocar
            desde = _fecha((self._suya(identificador) / "instrucciones.md").stat().st_mtime)
        except OSError:
            desde = ""
        return {
            "id": identificador,
            "nombre": "",
            "tarea": "",
            "auto": True,
            "estado": "trabajando" if vivo else {None: "desconocido", "success": "terminado"}.get(resultado, "parado"),
            "vivo": vivo,
            "desde": desde,
            "rama": None,
            "sesion": None,
            "adjuntable": False,
            "ilegible": motivo,
        }

    def _sesion_de(self, apunte):
        if self.datos is None or not apunte.get("worktree"):
            return None
        try:
            return opencode_base.ultima_de_la_carpeta(self.datos, apunte["worktree"])
        except FalloDeHerramienta:
            return None

    def parar(self, proyecto, identificador):
        try:
            self._del_proyecto(proyecto, identificador)
        except Ilegible:  # para pararlo basta su identificador; si puede ser de este proyecto, lo ha mirado el panel
            pass
        # Con SIGKILL al momento: con `systemctl stop` OpenCode no se para hasta el SIGKILL de los 5 s,
        # y systemd lo contaría como el tope (`timeout`).
        resultado = self._correr(["systemctl", "--user", "kill", "--signal=KILL", unidad(identificador)])
        if resultado.codigo != 0:
            raise Fallo(servicios.motivo(resultado))
        for _ in range(int(ESPERA_DE_PARADA / _PAUSA)):
            if not self._activos([identificador]):
                return
            self.dormir(_PAUSA)
        if self._activos([identificador]):
            raise Fallo(t("systemd ha recibido la orden, pero su unidad sigue en marcha."))

    def borrar(self, proyecto, identificador, rama=None):
        """Quita su worktree, su rama y lo apuntado de él. Como con Claude Code: solo si sus commits
        están en otra rama y su worktree no tiene cambios sin commit. Lo que git no sigue se pierde.

        `rama`, la que sabe el panel: solo cuenta con uno ilegible, que sin ella no se borra."""
        ilegible = None
        try:
            apunte = self._del_proyecto(proyecto, identificador)
        except Ilegible as fallo:
            apunte, ilegible = {"id": identificador}, fallo
        if self._activos([identificador]):
            raise Fallo(t("Sigue trabajando: páralo antes de borrarlo."))
        if ilegible:
            apunte |= self._por_su_rama(proyecto, identificador, rama, ilegible)
        rama, repo = apunte.get("rama"), proyecto.ruta
        worktree = Path(apunte.get("worktree") or "")
        existe = bool(rama) and self._git("rev-parse", "--verify", "-q", f"refs/heads/{rama}", donde=repo).codigo == 0
        if existe:
            otras = self._git("for-each-ref", "--contains", rama, "--format=%(refname)", "refs/heads", "refs/remotes", donde=repo)
            if otras.codigo != 0 or not [ref for ref in otras.salida.split() if ref != f"refs/heads/{rama}"]:
                raise Fallo(
                    t(
                        "Su rama `{rama}` tiene commits que no están en ninguna otra rama: mézclala (o bórrala a mano) antes de "
                        "borrar el agente, o se perderían.", rama=rama)
                )
        if apunte.get("worktree") and worktree.is_dir():
            cambios = self._git("status", "--porcelain", "--untracked-files=all", donde=worktree)
            if cambios.codigo != 0 or cambios.salida.strip():
                raise Fallo(t("Su worktree ({worktree}) tiene cambios sin commit: haz commit o descártalos a mano antes de borrarlo.", worktree=worktree))
            quitado = self._git("worktree", "remove", str(worktree), donde=repo)
            if quitado.codigo != 0:
                raise Fallo(t("No se pudo quitar su worktree: {motivo}", motivo=servicios.motivo(quitado)))
        else:
            self._git("worktree", "prune", donde=repo)
        if existe:
            borrada = self._git("branch", "-D", rama, donde=repo)
            if borrada.codigo != 0:
                raise Fallo(t("Se quitó su worktree, pero no su rama: {motivo}", motivo=servicios.motivo(borrada)))
        if ilegible and (sesion := self._sesion_de(apunte)):  # el panel no la conoce, y sin lo apuntado ya no se sabría cuál es
            self.borrar_sesion(proyecto, sesion)
        try:
            shutil.rmtree(self._suya(identificador))
        except OSError as error:
            raise Fallo(t("Se quitaron su worktree y su rama, pero no lo apuntado de él: {error}", error=error)) from error

    def _por_su_rama(self, proyecto, identificador, rama, ilegible):
        """La rama y el worktree de uno ilegible, si el panel sabe la rama: `lanzar` los llama igual. Sin saberla no se
        borra ni lo apuntado: quedarían un worktree y una rama que ya no serían de nadie."""
        nombre = (rama or "").removeprefix("worktree-")
        if not re.fullmatch(r"auto-[\w-]+", nombre):
            raise Fallo(
                t(
                    "{motivo}. Sin eso no se sabe cuál es su worktree, y no se borra nada. Arregla ese fichero o, si no se puede, mira "
                    "en {worktrees} si queda algo suyo y borra a mano la carpeta {carpeta}.",
                    motivo=ilegible, worktrees=Path(proyecto.ruta) / ".claude" / "worktrees", carpeta=self._suya(identificador))
            )
        return {"rama": f"worktree-{nombre}", "worktree": str(Path(proyecto.ruta) / ".claude" / "worktrees" / nombre)}

    def borrar_sesion(self, proyecto, sesion):
        """Borra una conversación de OpenCode del proyecto (de su carpeta o de un worktree de sus agentes);
        devuelve si estaba."""
        if not sesiones.es_id_de_opencode(sesion) or self.datos is None:
            return False
        carpeta = opencode_base.carpeta_de_sesion(self.datos, sesion)
        if carpeta is None:
            return False
        if not agentes.es_del_proyecto(carpeta, proyecto.ruta):
            raise Fallo(t("Esa conversación no es de «{proyecto}».", proyecto=proyecto.nombre))
        resultado = self._correr([self.opencode, "session", "delete", sesion])
        if resultado.codigo != 0:
            if "Session not found" in f"{resultado.salida}\n{resultado.error}":
                return False
            raise Fallo(servicios.motivo(resultado))
        return True

    def _apunte_de_sesion(self, carpeta):
        return next((apunte for apunte in self._todos()[0] if _misma(apunte.get("worktree"), carpeta)), None)

    def transcripcion(self, sesion):
        """Lo que hizo la sesión (`informe.Transcripcion`), con su worktree y cuánto duró, o None si ya no está."""
        if not sesiones.es_id_de_opencode(sesion) or self.datos is None:
            return None
        carpeta = opencode_base.carpeta_de_sesion(self.datos, sesion)
        if carpeta is None:
            return None
        transcripcion = informe.de_opencode(opencode_base.partes_de(self.datos, sesion))
        apunte = self._apunte_de_sesion(carpeta)
        if apunte:
            transcripcion.base = apunte.get("base")
            transcripcion.rama = apunte.get("rama")
            transcripcion.worktree = apunte.get("worktree")
            transcripcion.rama_original = apunte.get("rama_original")
            _, acabo = self._como_acabo(apunte["id"])
            if acabo is not None and informe._numero(apunte.get("desde")):
                transcripcion.duracion = max(0.0, acabo - apunte["desde"])
        return transcripcion

    def registro(self, sesion):
        """Lo que se le encargó, lo que fue diciendo y las herramientas que usó."""
        if not sesiones.es_id_de_opencode(sesion) or self.datos is None:
            return ""
        partes = opencode_base.partes_de(self.datos, sesion)
        texto = "".join(linea + "\n" for creada, _, datos, papel in partes for linea in _lineas(creada, datos, papel))
        return servicios.recortar(texto)

    def orden_de_adjuntar(self, identificador):
        """Abre su sesión en la interfaz de OpenCode, en su worktree, cuando ya no trabaja: dos procesos
        sobre la misma sesión a la vez no se probaron."""
        _exigir_id(identificador)
        if not self.instalada():
            raise NoEstaInstalada("OpenCode")
        apunte = self._leer(identificador)
        if not apunte:
            raise Fallo(t("No hay ningún agente de OpenCode con ese identificador."))
        if self._activos([identificador]):
            raise Fallo(t("Sigue trabajando: su sesión se puede abrir cuando acabe."))
        sesion = self._sesion_de(apunte)
        if not sesion:
            raise Fallo(t("OpenCode no tiene la sesión de ese agente."))
        modelo = ["-m", apunte["modelo"]] if apunte.get("modelo") else []
        return [self.opencode, *modelo, "-s", sesion, apunte["worktree"]]


def _misma(carpeta, otra):
    return isinstance(carpeta, str) and bool(carpeta) and os.path.realpath(carpeta) == os.path.realpath(otra)
