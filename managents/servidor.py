"""Panel web local: API JSON y ficheros estáticos, solo en 127.0.0.1.

El navegador nunca envía órdenes: solo el nombre de un proyecto, un identificador y una acción.
La única excepción son las teclas hacia una terminal que el propio panel abrió: qué se ejecuta en
ella lo sigue componiendo el servidor.
Toda la API exige el token de este arranque y se comprueban `Host` y `Origin`.
"""

import argparse
import contextlib
import functools
import hmac
import html
import json
import os
import queue
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from managents import adjuntados, agentes, alta, avisos, baja, boveda, cambios, config, demo, editor, encuentro, fusion, guardian, idioma, informe, lanzador, nombrar, nombres, puerta, reglas, servicios, sesiones, terminales, vivo
from managents.cuota import a_json as cuota_a_json
from managents.herramientas import FalloDeHerramienta, NoEstaInstalada, codex_cuota, detectar
from managents.herramientas.claude_code import ClaudeCode
from managents.herramientas.opencode import OpenCode
from managents.idioma import marca, t
from managents.libro import Libro
from managents.precalentar import Precalentado

WEB = Path(__file__).parent / "web"
TIPOS = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".woff2": "font/woff2",
}


def _estaticos():
    """Lista cerrada de lo que se sirve: los ficheros de la web que hay al arrancar."""
    mapa = {
        "/" + ruta.relative_to(WEB).as_posix(): (ruta, TIPOS[ruta.suffix])
        for ruta in WEB.rglob("*")
        if ruta.is_file() and ruta.suffix in TIPOS
    }
    mapa["/"] = mapa["/index.html"]
    return mapa


ESTATICOS = _estaticos()
_HUECO_DE_PAGINA = re.compile(rb"\{\{(.+?)\}\}")
# Los campos de la bitácora a los que la página pone icono. Se reconocen en cualquier idioma.
CAMPOS_DE_BITACORA = (
    marca("Hecho"),
    marca("Comprobado"),
    marca("Pendiente"),
    marca("Seguir por"),
    marca("Rama y commit"),
    marca("Motivo"),
    marca("Pregunta"),
)
CUERPO_MAXIMO = 65_536
ENTRADAS_DE_BITACORA = 5
CARACTERES_POR_TOKEN = 3.6
ESPERA_DE_PARADA = 5  # segundos que se mira si un agente acaba de pararse cuando la orden de pararlo ha fallado
PAUSA_DE_PARADA = 0.5
LATIDO = 15  # segundos sin sucesos tras los que el flujo de las terminales manda un latido
ESPERA_DE_ENVIO = 30  # segundos que el flujo espera a una página que no lee antes de retirarla
FILAS = terminales.FILAS
COLUMNAS = terminales.COLUMNAS
# Los estilos en línea se admiten por xterm.js, que inserta sus propias hojas de estilo.
POLITICA = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; "
    "img-src 'self' data:; font-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


USO_VIGENTE = 10  # segundos que se recuerda lo usado en 5 horas por una herramienta sin cuota (la página lo pide al acabar cada turno)


class Fallo(Exception):
    def __init__(self, estado, mensaje):
        super().__init__(mensaje)
        self.estado = estado
        self.mensaje = mensaje


def _montar_opencode(detectada, configuracion):
    return OpenCode(
        modelo=detectada.modelo, ejecutable=detectada.ejecutable, datos=configuracion.opencode, agentes=configuracion.datos / "opencode-agentes"
    )


# Cómo se monta cada herramienta que `detectar.detectar` puede encontrar, por su nombre.
ADAPTADORES = {"opencode": _montar_opencode}


def _usa_la_carpeta(metodo):
    """Lo que deja algo en marcha en un proyecto (su nombre, lo primero): mientras empieza, no se puede borrar. Lo que mire
    `_en_marcha` tiene que empezar por aquí; si no, entre que se mira y se mueve la carpeta, se cuela."""
    @functools.wraps(metodo)
    def con_turno(self, nombre, *argumentos, **mas):
        with baja.en_uso(self._buscar(nombre).ruta):
            return metodo(self, nombre, *argumentos, **mas)
    return con_turno


class Panel:
    """Lo que el panel sabe hacer, sin HTTP.

    Solo guarda una cosa, las terminales que tiene abiertas (y lo que su vigía va viendo de
    cada sesión); lo demás lo lee cada vez.
    """

    def __init__(
        self,
        configuracion,
        lanzar=lanzador.lanzar,
        hoy=None,
        claude="claude",
        operador=None,
        encargado=None,
        abiertas=None,
        herramienta=None,
        vigia=None,
        libro=None,
        detectadas=(),
    ):
        self.configuracion = configuracion
        self.libro = libro or Libro(configuracion.datos / "libro.jsonl")
        self.nombres = nombres.Nombres(configuracion.datos / "nombres.json")  # los que pone la persona
        self.propuestos = nombres.Nombres(configuracion.datos / "nombres-propuestos.json")  # los que se ponen los agentes
        self.lanzar = lanzar
        self.hoy = hoy or (lambda: date.today().isoformat())
        self.operador = operador or servicios.Operador()
        # La herramienta de agentes: todo lo que depende de ella pasa por aquí. `claude` y `encargado`
        # solo sirven para montar la de Claude Code cuando no se da otra.
        self.herramienta = herramienta or ClaudeCode(claude=claude, encargado=encargado)
        # Las demás herramientas que hay en el equipo (`detectar.detectar`, al arrancar), solo para
        # abrir sesiones (`abrir_sesion`). Las que no se pueden usar se enseñan con su motivo.
        self.otras = {d.nombre: ADAPTADORES[d.nombre](d, configuracion) for d in detectadas if d.disponible}
        self.no_disponibles = {d.nombre: d.motivo for d in detectadas if not d.disponible}
        # Las que no están, o no se pueden usar: solo para los agentes que dejaran (`_con_agentes`).
        self.sin_usar = [
            montar(detectar.Detectada(nombre, configuracion.herramientas.get(nombre, {}).get("ejecutable", nombre)), configuracion)
            for nombre, montar in ADAPTADORES.items() if nombre not in self.otras
        ]
        self.abiertas = abiertas or terminales.Terminales()
        self.vigia = vigia or vivo.Vigia(self._publicar_vivo, avisar=self._avisar_de_sesion, nombrar=self.proponer_nombre)
        self.avisos = avisos.Avisos(configuracion.datos)  # sin escritorio hasta `empezar_a_avisar`
        self.vigia_de_agentes = avisos.VigiaDeAgentes(
            lambda: [proyecto.nombre for proyecto in config.descubrir(configuracion)],
            lambda nombre: self._los_que_contestan(self._buscar(nombre), reciente=True),
            lambda nombre, agente: self.avisos.de_agente(nombre, agente, (self._pestana_de(agente) or {}).get("id")),
        )
        self.adjuntados = adjuntados.Adjuntados(lambda id: any(una["id"] == id and una["viva"] for una in self.abiertas.lista()))
        self.fusiones = fusion.Fusiones(
            configuracion.datos, lambda *orden, **mas: self.operador.ejecutar(*orden, **mas), puerta_de=self._puerta_de, al_acabar=self._al_acabar_de_fusionar)
        self._usos = {}  # herramienta → (cuándo se calculó, uso de 5 horas)
        self._cierre_uso = threading.Lock()
        self._bitacora = threading.Lock()  # dos agentes que acaban a la vez no se pisan la entrada
        self._lanzamiento = threading.Lock()
        self._lanzando = set()  # (proyecto, rama) de los agentes que se están lanzando ahora
        self._apertura = threading.Lock()  # mirar si una sesión ya está abierta y abrirla, de una vez
        self.precalentados = {}  # herramienta → Precalentado (`precalentar`)
        self._informes = {}  # agente → (estado, fin de su sesión) del informe que ya está guardado

    def precalentar(self, ejecutar=subprocess.run):
        """Al arrancar, en segundo plano: lo que las herramientas tienen que instalar para sus plugins."""
        for nombre, otra in self.otras.items():
            orden = getattr(otra, "orden_de_precalentar", None)
            if orden and otra.capacidades.en_vivo:
                self.precalentados[nombre] = Precalentado(orden(), ejecutar=ejecutar)
                self.precalentados[nombre].empezar()

    def empezar_a_avisar(self, escritorio):
        """Desde ahora, avisos de escritorio: de las sesiones abiertas aquí y de los agentes de cualquier proyecto."""
        self.avisos = avisos.Avisos(self.configuracion.datos, escritorio)
        self.vigia_de_agentes.empezar()

    def _avisar_de_sesion(self, identificador, suceso):
        for terminal in self.abiertas.lista():
            if terminal["id"] == identificador and terminal["viva"]:
                self.avisos.de_sesion(terminal, suceso)

    def ver_avisos(self):
        return self.avisos.estado()

    def poner_avisos(self, activos):
        try:
            self.avisos.poner(activos)
        except OSError as error:
            raise Fallo(500, t("No se pudo guardar: {error}", error=error.strerror or error)) from error
        return self.avisos.estado()

    def mirar(self, quien, terminal):
        """Una ventana dice qué terminal tiene delante, si alguna: de esa no se avisa."""
        self.avisos.mirar(quien, terminal)
        return {"hecho": True}

    def _buscar(self, nombre, para_verlo=False):
        """El proyecto. Si su ficha no se puede leer no se sabe cuál es su carpeta: solo se da `para_verlo`."""
        for proyecto in config.descubrir(self.configuracion):
            if proyecto.nombre == nombre:
                if proyecto.fallo and not para_verlo:
                    raise Fallo(409, proyecto.fallo)
                return proyecto
        raise Fallo(404, t("No hay ningún proyecto llamado «{nombre}».", nombre=nombre))

    def _todas_las_sesiones(self, proyecto):
        """Las sesiones del proyecto de todas las herramientas, la más reciente primero, y lo que no se
        pudo leer. De paso, su coste y el de los agentes autónomos pasan al libro, que no se pierde al
        borrarlas."""
        las_sesiones = list(self.herramienta.listar_sesiones(proyecto, self.configuracion))
        avisos, ilegibles = [], set()
        for otra in self.otras.values():
            if otra.capacidades.listar_sesiones:
                try:
                    las_sesiones.extend(otra.listar_sesiones(proyecto, self.configuracion))
                except FalloDeHerramienta as error:
                    avisos.append(str(error))
                    ilegibles.add(otra.nombre)
        las_sesiones.sort(key=lambda sesion: sesion.fecha, reverse=True)
        puestos, propuestos = self.nombres.todos(), self.propuestos.todos()
        for sesion in las_sesiones:
            sesion.nombre = puestos.get(sesion.id) or ("" if sesion.a_mano else propuestos.get(sesion.id, ""))
        self.volcar(proyecto, las_sesiones)
        for herramienta in self._con_agentes():
            de_agentes = getattr(herramienta, "sesiones_de_agentes", None)
            # Los agentes autónomos no se reanudan desde la lista, pero su coste es del proyecto. Si ya no
            # se pudo leer su lista, lo de sus agentes tampoco: el aviso ya está.
            if de_agentes and herramienta.nombre not in ilegibles:
                try:
                    self.volcar(proyecto, de_agentes(proyecto, self.configuracion))
                except FalloDeHerramienta as error:
                    avisos.append(str(error))
        return las_sesiones, avisos

    def _sesiones(self, proyecto):
        return self._todas_las_sesiones(proyecto)[0]

    def volcar(self, proyecto, las_sesiones):
        ahora = time.time()
        for sesion in las_sesiones:
            if sesion.coste is not None:
                self._anotar(proyecto.nombre, sesion.herramienta, sesion.id, sesion.coste, None, ahora)

    def _anotar(self, *datos):
        """El libro es un registro auxiliar: si no se puede escribir (disco lleno, sin permiso), se
        cuenta en la terminal y el panel sigue."""
        try:
            self.libro.anotar(*datos)
        except OSError as error:
            print(t("managents: no se pudo anotar en el libro de coste: {error}", error=error), file=sys.stderr)

    def cuotas(self, ahora=None):
        """Lo que queda de la cuota de cada herramienta que sabe decirlo."""
        ahora = time.time() if ahora is None else ahora
        lista = []
        for herramienta in [self.herramienta, *self.otras.values()]:
            if herramienta.capacidades.cuota:
                cuota = herramienta.cuota(self.configuracion, ahora)
                lista.append({"nombre": herramienta.nombre, "cuota": cuota_a_json(cuota, ahora), "uso_5h": None})
        for herramienta in self.otras.values():
            uso = self._uso_5h(herramienta, ahora) if hasattr(herramienta, "uso_5h") else None
            if uso is not None:
                lista.append({"nombre": herramienta.nombre, "cuota": None, "uso_5h": uso})
        if (self.configuracion.codex / "sessions").is_dir():
            cuota = codex_cuota.leer_cuota(self.configuracion.codex, ahora)
            lista.append({"nombre": "codex", "cuota": cuota_a_json(cuota, ahora), "uso_5h": None})
        return {"herramientas": lista}

    def _uso_5h(self, herramienta, ahora):
        """Lo usado en 5 horas por una herramienta sin cuota propia; se recuerda unos segundos, porque la
        franja lo pide en cada recarga, al cambiar de sesión y al acabar cada turno."""
        with self._cierre_uso:
            visto = self._usos.get(herramienta.nombre)
            if visto is None or ahora - visto[0] >= USO_VIGENTE:
                visto = (ahora, herramienta.uso_5h(ahora))
                self._usos[herramienta.nombre] = visto
            return visto[1]

    def costes(self):
        """El coste acumulado por proyecto, del libro: no depende de que sigan las sesiones."""
        self._volcar_codex(config.descubrir(self.configuracion))
        return {"proyectos": self.libro.totales()}

    def volcar_todo(self):
        """Anota lo que ya hay en disco: al arrancar, antes de que alguien lo borre."""
        proyectos = config.descubrir(self.configuracion)
        for proyecto in proyectos:
            self._sesiones(proyecto)
        self._volcar_codex(proyectos)

    def _volcar_codex(self, proyectos):
        # Codex no tiene precio en sus registros: del libro solo entran los tokens.
        de_la_ruta = {os.path.realpath(proyecto.ruta): proyecto.nombre for proyecto in proyectos}
        for uso in codex_cuota.uso_de_sesiones(self.configuracion.codex):
            nombre = de_la_ruta.get(os.path.realpath(uso.proyecto_ruta))
            if nombre:
                self._anotar(nombre, "codex", uso.sesion, None, uso.tokens, uso.instante)

    def _tareas(self, proyecto):
        return boveda.leer_tareas(boveda.leer(proyecto.notas / "Tareas.md")) if proyecto.notas else []

    def _archivadas(self, proyecto):
        return boveda.leer_hechas(boveda.leer(proyecto.notas / "Tareas-hechas.md")) if proyecto.notas else []

    def _tareas_para_la_pagina(self, proyecto):
        """Las tareas, con la rama que tendría un agente que se lanzara ahora (`rama`: el suyo, en la lista de agentes, es
        el que la lleva en `rama_de_su_tarea`) y, en las que esperan revisión, el informe de su agente: el conservado
        en la bóveda (`informe`, su fichero) o, si el último lanzamiento aún no se ha conservado, su borrador
        (`borrador`, el agente)."""
        tareas = self._tareas(proyecto)
        en_revision = [tarea.primera for tarea in tareas if tarea.revisar]

        def por_su_tarea(hallados):
            suyos = {}
            for nombre, rama, que in hallados:
                posibles = agentes.tareas_posibles(rama, nombre, en_revision)
                if len(posibles) == 1:
                    suyos[posibles.pop()] = que
            return suyos

        guardados = por_su_tarea(informe.guardados(proyecto.notas)) if en_revision else {}
        borradores = por_su_tarea(informe.borradores(self.configuracion.datos, proyecto.nombre)) if en_revision else {}
        lista = []
        for tarea in tareas:
            rama = agentes.rama_de_tarea(tarea.primera)
            guardado, borrador = guardados.get(rama), borradores.get(rama)
            if borrador and guardado and (informe.cuando_de(guardado) or "") > borrador[1]:
                borrador = None
            de_su_agente = {"informe": None, "borrador": None}
            if tarea.revisar:
                de_su_agente = {"informe": None if borrador else guardado, "borrador": borrador[0] if borrador else None}
            lista.append({**asdict(tarea), "rama": rama, **de_su_agente})
        return lista

    def _definidos(self, proyecto):
        return self.configuracion.servicios.get(proyecto.nombre, [])

    def _basico(self, proyecto):
        cabecera = proyecto.cabecera
        return {
            "nombre": proyecto.nombre,
            "resumen": proyecto.fallo or cabecera.get(f"resumen_{idioma.actual()}") or cabecera.get("resumen", ""),
            "estado": proyecto.cabecera.get("estado", ""),
            "ruta": str(proyecto.ruta),
            "existe": proyecto.existe,
            "tiene_ficha": proyecto.notas is not None,
            "servicios": len(self._definidos(proyecto)),
        }

    def proyectos(self):
        lista = []
        for proyecto in config.descubrir(self.configuracion):
            las_sesiones = self._sesiones(proyecto)
            basico = self._basico(proyecto)
            try:
                abiertas = sum(not tarea.hecha for tarea in self._tareas(proyecto))
            except boveda.NotaIlegible as error:  # es cosa de este proyecto, y se dice en él: los demás salen igual
                abiertas, basico["resumen"] = 0, str(error)
            lista.append(
                {
                    **basico,
                    "tareas_abiertas": abiertas,
                    "sesiones": len(las_sesiones),
                    "planetas": len(sesiones.planetas(las_sesiones)),
                    "ultima_actividad": las_sesiones[0].fecha if las_sesiones else None,
                }
            )
        return {
            "proyectos": lista,
            "aviso_contexto": self.configuracion.aviso_contexto,
            "carpeta": str(self.configuracion.proyectos),
        }

    def proyecto(self, nombre):
        proyecto = self._buscar(nombre, para_verlo=True)
        las_sesiones, avisos = self._todas_las_sesiones(proyecto)
        agente = self.configuracion.boveda / "Agente"
        if proyecto.notas:
            leidas = [proyecto.notas / nota for nota in ("Ficha.md", "Tareas.md", "Tareas-hechas.md", "Bitacora.md")]
            for nota in (*leidas, agente / "Reglas.md", agente / "Lecciones" / f"{boveda.LECCIONES_SIEMPRE}.md"):
                if boveda.en_otra_codificacion(nota):
                    avisos.append(t("{ruta} no está en UTF-8. ManAgents la lee igual, pero otros programas pueden ver mal las tildes: guárdala en UTF-8.", ruta=nota))

        def si_se_lee(hacer, si_no):
            """Lo que falta por una nota que no se puede leer se queda vacío, y arriba se dice cuál es y por qué."""
            try:
                return hacer()
            except boveda.NotaIlegible as error:
                if str(error) not in avisos:
                    avisos.append(str(error))
                return si_no

        informes = informe.lista(proyecto.notas)
        ilegibles = [guardado["ilegible"] for guardado in informes if guardado["ilegible"]]
        if len(ilegibles) > 1:  # cuáles y por qué, en la lista
            avisos.append(t("No se pueden leer {cuantos} de los informes guardados.", cuantos=len(ilegibles)))
        else:
            avisos.extend(ilegibles)

        datos = {
            **self._basico(proyecto),
            "sesiones": [{**asdict(sesion), "titulo": sesion.nombre or sesion.titulo, "borrable": sesion.herramienta in self._borrables()} for sesion in las_sesiones],
            "planetas": sesiones.planetas(las_sesiones),
            "aviso_sesiones": avisos,
            "tareas": si_se_lee(lambda: self._tareas_para_la_pagina(proyecto), []),
            "archivadas": len(si_se_lee(lambda: self._archivadas(proyecto), [])),
            "informes": informes,
            "ficha": "",
            "bitacora": [],
            "arranque": None,
            "notas": None,
            "editor": None,
            "seguir_por": None,
            "herramientas": self._herramientas_de_sesion(),
            "herramienta": self._herramienta_por_defecto(proyecto),
        }
        if proyecto.notas:
            cabecera, ficha = boveda.leer_cabecera(si_se_lee(lambda: boveda.leer(proyecto.notas / "Ficha.md"), ""))
            entradas = boveda.leer_bitacora(si_se_lee(lambda: boveda.leer(proyecto.notas / "Bitacora.md"), ""), ENTRADAS_DE_BITACORA)
            resumen = si_se_lee(
                lambda: boveda.construir_resumen(
                    proyecto.nombre,
                    proyecto.notas,
                    boveda.leer(agente / "Reglas.md"),
                    self.configuracion.tope_resumen,
                    boveda.lecciones_de(self.configuracion.boveda),
                ),
                None,
            )
            datos.update(
                ficha=boveda.sin_comentarios(ficha),
                actualizada=cabecera.get("actualizada", ""),
                bitacora=[asdict(entrada) for entrada in entradas],
                arranque=resumen and {
                    "caracteres": len(resumen),
                    "tokens": round(len(resumen) / CARACTERES_POR_TOKEN),
                    "tope": self.configuracion.tope_resumen,
                },
                notas=str(proyecto.notas),
                editor=editor.boton(self.configuracion.editor, proyecto.notas / "Ficha.md"),
            )
            paso, debajo = boveda.seguir_por(entradas[0].cuerpo) if entradas else ("", "")
            if paso or debajo:
                datos["seguir_por"] = {"texto": paso, "debajo": debajo, "entrada": entradas[0].titulo}
        return datos

    def abrir_notas(self, nombre):
        """Con la orden de la configuración. Si es un enlace, lo abren la página o la aplicación."""
        proyecto = self._con_ficha(nombre)
        orden = self.configuracion.editor
        if not isinstance(orden, list):
            raise Fallo(409, t("No hay ninguna orden configurada para abrir las notas."))
        try:
            editor.abrir(orden, proyecto.notas / "Ficha.md")
        except editor.NoSeAbre as error:
            raise Fallo(500, str(error)) from error
        return {"abierto": True}

    def _borrables(self):
        return {h.nombre for h in (self.herramienta, *self.otras.values()) if h.capacidades.borrar}

    def borrar_sesion(self, nombre, sesion):
        """Borra una conversación de la lista del proyecto. Su coste ya está en el libro (se anota al
        listarla) y se queda allí; una que el panel tiene abierta no se toca."""
        proyecto = self._buscar(nombre)
        if not sesiones.es_id(sesion) and not sesiones.es_id_de_opencode(sesion):
            raise Fallo(404, t("«{proyecto}» no tiene esa conversación.", proyecto=proyecto.nombre))
        encontrada = next((s for s in self._sesiones(proyecto) if s.id == sesion), None)
        if encontrada is None:
            raise Fallo(404, t("«{proyecto}» no tiene esa conversación.", proyecto=proyecto.nombre))
        if self.abiertas.de_sesion(sesion):
            raise Fallo(409, t("Esa conversación está abierta en el panel: ciérrala antes de borrarla."))
        herramienta = self.herramienta if encontrada.herramienta == self.herramienta.nombre else self.otras.get(encontrada.herramienta)
        if not (herramienta and herramienta.capacidades.borrar):
            raise Fallo(409, t("Las conversaciones de esa herramienta no se borran desde el panel."))
        try:
            herramienta.borrar_sesion(proyecto, self.configuracion, sesion)
        except OSError as error:
            raise Fallo(500, t("No se pudo borrar la conversación: {error}", error=error.strerror or error)) from error
        except FalloDeHerramienta as fallo:
            raise Fallo(500, t("No se pudo borrar la conversación: {fallo}", fallo=fallo)) from fallo
        self._olvidar_nombres(sesion)
        return {"borrada": sesion}

    def _herramientas_de_sesion(self):
        """Con qué se puede abrir una sesión nueva: Claude Code, las que hay en el equipo y, para que
        se vea por qué, las que hay pero no se pueden usar."""
        todas = [self.herramienta, *self.otras.values()]
        return [
            *({"nombre": h.nombre, "continuar_ultima": h.capacidades.continuar_ultima, "disponible": True, "motivo": None} for h in todas),
            *({"nombre": nombre, "continuar_ultima": False, "disponible": False, "motivo": motivo} for nombre, motivo in self.no_disponibles.items()),
        ]

    def _herramienta_por_defecto(self, proyecto):
        """La de la ficha del proyecto; si no está o ya no existe, la de la configuración."""
        for nombre in (proyecto.cabecera.get("herramienta"), self.configuracion.herramienta):
            if nombre == self.herramienta.nombre or nombre in self.otras:
                return nombre
        return self.herramienta.nombre

    def _con_ficha(self, nombre):
        proyecto = self._buscar(nombre)
        if not proyecto.notas:
            raise Fallo(409, t("«{nombre}» todavía no tiene ficha en la bóveda.", nombre=nombre))
        return proyecto

    def marcar_tarea(self, nombre, linea, texto, hecha):
        proyecto = self._con_ficha(nombre)
        try:
            boveda.marcar_tarea(proyecto.notas / "Tareas.md", linea, texto, hecha)
        except boveda.TareaNoEncontrada:
            raise Fallo(409, t("Esa tarea ya no está en Tareas.md. Se ha vuelto a cargar la lista.")) from None
        return {"tareas": self._tareas_para_la_pagina(proyecto)}

    def archivar(self, nombre):
        proyecto = self._con_ficha(nombre)
        movidas = boveda.archivar_hechas(proyecto.notas, self.hoy())
        return {"movidas": movidas, "archivadas": len(self._archivadas(proyecto)), "tareas": self._tareas_para_la_pagina(proyecto)}

    def archivadas(self, nombre):
        return {"archivadas": [asdict(hecha) for hecha in self._archivadas(self._con_ficha(nombre))]}

    def _abrir(self, proyecto, orden):
        """Fuera del panel: en la terminal de la configuración (Konsole)."""
        if not proyecto.existe:
            raise Fallo(409, t("La carpeta {ruta} no existe. Corrige «ruta» en la ficha.", ruta=proyecto.ruta))
        try:
            self.lanzar(self.configuracion, proyecto.ruta, orden)
        except OSError as error:
            raise Fallo(500, t("No se pudo abrir la terminal: {error}", error=error)) from error
        return {"abierta": True}

    def _publicar_vivo(self, identificador, resumen):
        """Lo que el vigía ve de una sesión va a su terminal; falso si ya no está abierta."""
        sesion = resumen.get("sesion")
        try:
            cambia = self.abiertas.anotar(identificador, resumen, sesion=sesion, titulo_de_nueva=self._titulo_de_nueva)
        except terminales.NoExiste:
            return False
        if cambia:
            self._nombre_de_la_nueva(identificador, sesion)
        return True

    def _nombre_de_la_nueva(self, identificador, sesion):
        """La terminal ha pasado a otra conversación."""
        try:
            if suyo := self.nombres.de(sesion):  # se ha vuelto a una que ya lo tenía (`/resume`)
                self.abiertas.nombrar(identificador, suyo)
            # Se le puso antes de su primer mensaje, o la conversación nació de otra con `/clear` o `/new`: lo hereda.
            elif nombre := self.abiertas.nombre_de(identificador):
                self._guardar_nombre(sesion, nombre)
            if propuesto := self.propuestos.de(sesion):  # el propuesto no se hereda: la nueva se pondrá el suyo
                self.abiertas.titular(identificador, propuesto)
        except terminales.NoExiste:  # se ha cerrado mientras tanto
            pass

    def proponer_nombre(self, identificador, texto):
        """El que se pone el propio agente desde su sesión (nombrar.py). Queda por debajo del de la persona."""
        nombre = self._recortado(texto)
        if not nombre:
            return
        try:
            terminal = self.abiertas.titular(identificador, nombre)
        except terminales.NoExiste:
            return
        if terminal["sesion"]:
            self._guardar_nombre(terminal["sesion"], nombre, self.propuestos)

    def _titulo_de(self, sesion):
        """El que enseña una sesión al abrirla si la persona no le ha puesto nombre en el panel."""
        return (not sesion.a_mano and self.propuestos.de(sesion.id)) or sesion.titulo or t("Sin título")

    def _titulo_de_nueva(self, proyecto, herramienta):
        """El de una sesión que aún no tiene el suyo."""
        de_otra = f" · {herramienta}" if herramienta not in (None, self.herramienta.nombre) else ""
        return f"{proyecto} · {self.hoy()}{de_otra}"

    def _guardar_nombre(self, sesion, nombre, donde=None):
        """Sin que un fallo al escribirlo tumbe lo demás: la pestaña ya lo enseña. Devuelve si se pudo."""
        try:
            (donde or self.nombres).poner(sesion, nombre)
        except OSError as error:
            print(t("managents: no se pudo guardar el nombre de la sesión: {error}", error=error), file=sys.stderr)
            return False
        return True

    def _olvidar_nombres(self, sesion):
        for donde in (self.nombres, self.propuestos):
            self._guardar_nombre(sesion, "", donde)

    @staticmethod
    def _recortado(texto):
        """El nombre que se pone un agente: a él no se le puede devolver un error, así que se arregla."""
        return nombres.limpiar(texto)[: nombres.LARGO].rstrip()

    @staticmethod
    def _nombre_valido(texto):
        nombre = nombres.limpiar(texto)
        if len(nombre) > nombres.LARGO:
            raise Fallo(400, t("El nombre no puede pasar de {n} caracteres.", n=nombres.LARGO))
        return nombre

    def nombrar_terminal(self, identificador, texto):
        """El nombre que la persona pone a la sesión de una pestaña; vacío, vuelve el automático. Una nueva de
        OpenCode no tiene conversación hasta su primer mensaje: se guarda entonces (`_publicar_vivo`)."""
        nombre = self._nombre_valido(texto)
        try:
            terminal = self.abiertas.nombrar(identificador, nombre)
        except terminales.NoExiste as error:
            raise Fallo(404, t("Esa terminal ya no está abierta.")) from error
        if terminal["sesion"] and not self._guardar_nombre(terminal["sesion"], nombre):
            raise Fallo(500, t("El nombre vale para esta pestaña, pero no se pudo guardar."))
        return {"titulo": terminal["titulo"]}

    def _nombrar_agente(self, proyecto, agente, texto):
        nombre = self._nombre_valido(texto)
        if not agente.get("sesion"):
            raise Fallo(409, t("El agente aún no ha empezado su conversación: inténtalo en un momento."))
        if not self._guardar_nombre(agente["sesion"], nombre):
            raise Fallo(500, t("No se pudo guardar el nombre."))
        if abierta := self._pestana_de(agente):
            self.abiertas.nombrar(abierta["id"], nombre)
        return {"agentes": self._como_quedan(proyecto)}

    def _abrir_dentro(self, proyecto, titulo, componer, sesion=None, con_nombre=False):
        """Dentro del panel: en una terminal propia, que la página pinta. `con_nombre`: ya lo tiene, no se le pide otro.

        `componer(ajustes)` da la orden: la sesión lleva sus propios ganchos, que apuntan lo que
        toca para «En vivo»; el vigía la sigue desde ya.
        """
        if not proyecto.existe:
            raise Fallo(409, t("La carpeta {ruta} no existe. Corrige «ruta» en la ficha.", ruta=proyecto.ruta))
        ajustes = avisos = None
        try:
            ajustes, avisos = self.herramienta.preparar_ganchos(self.configuracion, con_nombre=con_nombre)
            terminal = self.abiertas.abrir(
                proyecto.nombre,
                titulo,
                proyecto.ruta,
                componer(ajustes),
                sesion=sesion,
                entorno=self.herramienta.entorno_de_sesion(),
                herramienta=self.herramienta.nombre,
                nombre=self.nombres.de(sesion),
            )
        except OSError as error:
            for fichero in (ajustes, avisos):
                if fichero:
                    fichero.unlink(missing_ok=True)
            raise Fallo(500, t("No se pudo abrir la terminal: {error}", error=error)) from error
        self.vigia.seguir(
            terminal["id"],
            avisos,
            proyecto.ruta,
            self.herramienta.carpeta_de_sesiones(proyecto, self.configuracion),
            ajustes=ajustes,
            sesion=sesion,
            aviso=self.configuracion.aviso_contexto,
        )
        return {"terminal": terminal}

    def _abrir_con_otra(self, proyecto, otra, continuar, fuera, reanudar=None, titulo=None):
        """Sesión de otra herramienta (OpenCode): nueva, la última de la carpeta (`continuar`) o una
        concreta (`reanudar`, con su `titulo`). Reanudar una ya abierta lleva a su terminal."""
        if continuar and not otra.capacidades.continuar_ultima:
            raise Fallo(409, t("{otra} no sabe continuar la última sesión.", otra=otra.nombre))
        precalentado = self.precalentados.get(otra.nombre)
        segundos = precalentado.cargando() if precalentado and not fuera else None
        if segundos is not None:
            # Dentro, la sesión carga sus plugins y se quedaría en blanco mientras se instalan: la
            # página enseña una barra de carga y vuelve a pedirla. En Konsole no hay plugin.
            return {"cargando": {"herramienta": otra.nombre, "segundos": round(segundos)}}
        hoy = self.hoy()
        resumen = lanzador.guardar_resumen(proyecto, self.configuracion, nombrar=not fuera and otra.capacidades.en_vivo)
        if fuera:
            return self._abrir(
                proyecto, otra.orden_de_sesion(proyecto, self.configuracion, resumen, hoy, continuar=continuar, reanudar=reanudar)
            )
        if not proyecto.existe:
            raise Fallo(409, t("La carpeta {ruta} no existe. Corrige «ruta» en la ficha.", ruta=proyecto.ruta))
        if continuar and otra.capacidades.listar_sesiones:
            # Dentro, «la última de la carpeta» se abre por su identificador: así la terminal sabe qué
            # sesión es («Volver») y no se abre dos veces. Sin lista que leer, `--continue`.
            try:
                ultima = next(iter(otra.listar_sesiones(proyecto, self.configuracion)), None)
            except FalloDeHerramienta:
                ultima = None
            if ultima is not None:
                continuar, reanudar, titulo = False, ultima.id, self._titulo_de(ultima)
        if reanudar is None:
            return self._dentro_con_otra(proyecto, otra, resumen, hoy, self._titulo_de_nueva(proyecto.nombre, otra.nombre), continuar)
        with self._apertura:
            abierta = self.abiertas.de_sesion(reanudar)
            if abierta:
                return {"terminal": abierta}
            return self._dentro_con_otra(proyecto, otra, resumen, hoy, titulo or t("Sin título"), False, reanudar)

    @staticmethod
    def _lo_de_antes(otra, sesion):
        """Lo que ya había en esa conversación, para «En vivo». Si no se puede leer empieza vacío, pero la sesión se abre."""
        try:
            return otra.antes_de_reanudar(sesion)
        except FalloDeHerramienta as error:
            print(f"managents: {error}", file=sys.stderr)
            return None

    def _dentro_con_otra(self, proyecto, otra, resumen, hoy, titulo, continuar, reanudar=None):
        avisos = antes = None
        if reanudar is not None and otra.capacidades.en_vivo:
            antes = self._lo_de_antes(otra, reanudar)
        try:
            if otra.capacidades.en_vivo:
                _, avisos = otra.preparar_ganchos(self.configuracion)
            orden = otra.orden_de_sesion(
                proyecto, self.configuracion, resumen, hoy, continuar=continuar, avisos=avisos, reanudar=reanudar
            )
            terminal = self.abiertas.abrir(
                proyecto.nombre,
                titulo,
                proyecto.ruta,
                orden,
                sesion=reanudar,
                entorno=self.herramienta.entorno_de_sesion(),
                herramienta=otra.nombre,
                nombre=self.nombres.de(reanudar),
            )
        except OSError as error:
            if avisos:
                avisos.unlink(missing_ok=True)
            raise Fallo(500, t("No se pudo abrir la terminal: {error}", error=error)) from error
        if avisos:
            self.vigia.seguir(
                terminal["id"], avisos, proyecto.ruta, None, sesion=reanudar, aviso=self.configuracion.aviso_contexto, antes=antes
            )
        return {"terminal": terminal}

    @_usa_la_carpeta
    def abrir_sesion(self, nombre, reanudar=None, fuera=False, herramienta=None, continuar=False):
        """Sesión nueva o reanudada: dentro del panel o, con `fuera`, en Konsole.

        Dentro, la nueva nace con su identificador y reanudar una ya abierta lleva a su terminal.
        `herramienta` elige con cuál; sin ella, la del proyecto. Al reanudar, la de la propia sesión.
        """
        proyecto = self._con_ficha(nombre)
        sesion = None
        if reanudar is not None:
            sesion = next((s for s in self._sesiones(proyecto) if s.id == reanudar), None)
            if sesion is None:
                # La que acaba de nacer de un `/clear` no está en la lista hasta su primer turno.
                abierta = None if fuera else self.abiertas.de_sesion(reanudar)
                if abierta and abierta["proyecto"] == proyecto.nombre:
                    return {"terminal": abierta}
                raise Fallo(404, t("Esa sesión no es de este proyecto."))
            if herramienta is not None and herramienta != sesion.herramienta:
                raise Fallo(409, t("Esa sesión es de {herramienta}.", herramienta=sesion.herramienta))
            herramienta = sesion.herramienta
        herramienta = herramienta or self._herramienta_por_defecto(proyecto)
        if herramienta != self.herramienta.nombre:
            if herramienta in self.no_disponibles:
                raise Fallo(409, t("{herramienta} no se puede usar: {motivo}", herramienta=herramienta, motivo=self.no_disponibles[herramienta]))
            if herramienta not in self.otras:
                raise Fallo(404, t("No hay ninguna herramienta llamada «{herramienta}» en este equipo.", herramienta=herramienta))
            titulo = self._titulo_de(sesion) if sesion else None
            return self._abrir_con_otra(proyecto, self.otras[herramienta], continuar, fuera, reanudar=reanudar, titulo=titulo)
        if continuar:
            raise Fallo(409, t("{herramienta} no sabe continuar la última sesión.", herramienta=herramienta))
        try:
            reglas.reponer(proyecto, self.configuracion)
        except (reglas.NoSePuede, OSError, subprocess.SubprocessError) as error:
            raise Fallo(500, t("No se pudieron reponer los controles de las reglas: {error}", error=error)) from error
        hoy = self.hoy()
        nueva = str(uuid.uuid4()) if reanudar is None and not fuera else None
        resumen = lanzador.guardar_resumen(proyecto, self.configuracion)

        def componer(ajustes=None):
            return self.herramienta.orden_de_sesion(
                proyecto, self.configuracion, resumen, hoy, reanudar=reanudar, nueva=nueva, ajustes=ajustes
            )

        if fuera:
            return self._abrir(proyecto, componer())
        if reanudar is None:
            return self._abrir_dentro(proyecto, self._titulo_de_nueva(proyecto.nombre, None), componer, sesion=nueva)
        with self._apertura:
            abierta = self.abiertas.de_sesion(reanudar)
            if abierta:
                return {"terminal": abierta}
            return self._abrir_dentro(proyecto, self._titulo_de(sesion), componer, sesion=reanudar, con_nombre=bool(sesion.a_mano or sesion.nombre))

    def elegir_idioma(self, codigo):
        """El del ManAgents entero, desde ya y para los próximos arranques. Las sesiones abiertas siguen."""
        if codigo not in idioma.IDIOMAS:
            raise Fallo(400, t("No hay textos en ese idioma."))
        try:
            idioma.elegir(self.configuracion.datos, codigo)
        except OSError as error:
            raise Fallo(500, t("No se pudo guardar el idioma: {error}", error=error.strerror or error)) from error
        return {"idioma": codigo}

    def crear_proyecto(self, nombre, resumen, tarea):
        try:
            return {"proyecto": alta.crear(self.configuracion, nombre, resumen, tarea, self.hoy())}
        except alta.NoSePuede as error:
            raise Fallo(error.codigo, str(error)) from error

    def _en_marcha(self, proyecto):
        """(impedimentos, avisos): lo que el proyecto tiene abierto y se quedaría sin su carpeta."""
        impedimentos, avisos = [], []
        for terminal in self.abiertas.lista():
            if terminal["viva"] and terminal["proyecto"] == proyecto.nombre:
                impedimentos.append(t("Tiene una sesión abierta en el panel: «{titulo}». Ciérrala antes.", titulo=terminal["titulo"]))
        try:
            for agente in self._agentes(proyecto):
                if agente["vivo"] or agente["estado"] == "trabajando":
                    impedimentos.append(t("Tiene un agente en marcha: «{tarea}». Páralo antes.", tarea=agente["tarea"] or agente["id"]))
                elif agente.get("ilegible"):
                    avisos.append(t("Agente «{tarea}»: {detalle}", tarea=agente["tarea"] or agente["id"], detalle=agente["ilegible"]))
        except Fallo as fallo:
            impedimentos.append(fallo.mensaje)
        for servicio in self._estados(proyecto) if proyecto.existe else []:
            if servicio["estado"] in ("en_marcha", "arrancando", "parando", "incompleto"):
                impedimentos.append(t("El servicio «{servicio}» está en marcha: páralo antes.", servicio=servicio["nombre"]))
            elif servicio["estado"] in ("desconocido", "externo"):
                avisos.append(t("Servicio «{servicio}»: {detalle}", servicio=servicio["nombre"], detalle=servicio["detalle"]))
        try:
            for una in self.fusiones.de_proyecto(proyecto.nombre, proyecto.ruta):
                impedimentos.append(t("Se está fusionando el trabajo de un agente: «{tarea}». Espera a que acabe, o pulsa «Dejar de fusionar».", tarea=self._titulo_de_fusion(una)))
        except OSError as error:
            impedimentos.append(t("No se sabe si se está fusionando algo suyo: {error}", error=error.strerror or error))
        return impedimentos, avisos

    def revisar_baja(self, nombre):
        """Qué se borraría, qué conviene saber antes y qué lo impide. No toca nada."""
        proyecto = self._buscar(nombre)
        impedimentos, avisos = self._en_marcha(proyecto)
        return {
            "proyecto": proyecto.nombre,
            "carpeta": str(proyecto.ruta) if proyecto.existe else None,
            "notas": str(proyecto.notas) if proyecto.notas else None,
            "impedimentos": baja.impedimentos(self.configuracion, proyecto) + impedimentos,
            "avisos": baja.avisos(proyecto) + avisos,
        }

    def borrar_proyecto(self, nombre, confirmacion):
        """A la papelera, con su nombre escrito por la persona. Lo comprueba todo otra vez: desde que se
        abrió la ventana ha podido cambiar. Su coste se anota antes y se queda en el libro."""
        try:
            with baja.a_solas(self._buscar(nombre).ruta):  # que nada suyo empiece entre que se mira y se mueve
                proyecto = self._buscar(nombre)  # otro ha podido borrarlo justo antes
                impedimentos, _ = self._en_marcha(proyecto)
                if impedimentos:
                    raise Fallo(409, " ".join(impedimentos))
                self._sesiones(proyecto)
                self._volcar_codex([proyecto])
                return {"borrado": proyecto.nombre, "papelera": baja.borrar(self.configuracion, proyecto, confirmacion)}
        except baja.NoSePuede as error:
            raise Fallo(error.codigo, str(error)) from error

    def _controles(self, nombre):
        proyecto = self._buscar(nombre)
        if not proyecto.existe:
            raise Fallo(409, t("Esta carpeta no existe: corrige «ruta» en la ficha."))
        return proyecto, reglas.Controles(proyecto, self.configuracion, claude=self.herramienta.claude)

    def revisar_reglas(self, nombre):
        """Los controles que tiene puestos de verdad, mirándolo ahora. No toca nada."""
        proyecto, controles = self._controles(nombre)
        try:
            revisado = reglas.revisar(controles)
            try:
                revisado |= {"reglas": reglas.lista(controles), "rota": ""}
            except guardian.ReglaRota as error:  # los controles se ven igual: están puestos y lo rechazan todo
                revisado |= {"reglas": [], "rota": str(error)}
        except (reglas.NoSePuede, OSError) as error:
            raise Fallo(409, str(error)) from error
        return {"proyecto": proyecto.nombre, **revisado, "desactivar": shlex.join(["managents", "reglas", "desactivar", proyecto.nombre])}

    def activar_reglas(self, nombre):
        """Solo activar: el agente tiene la misma cuenta que la persona y podría llamar aquí. Lo que afloja un control
        (desactivar, apagar una regla, permitir, decir qué pruebas valen) va solo por la terminal, donde el guardián se lo rechaza."""
        _, controles = self._controles(nombre)
        try:
            controles.activar()
            hecho = reglas.al_activar(controles)
        except (reglas.NoSePuede, OSError) as error:
            raise Fallo(409, str(error)) from error
        return {**self.revisar_reglas(nombre), "hecho": hecho}

    def encender_regla(self, nombre, regla):
        """Solo encender, por lo mismo: apagar una va por la terminal."""
        _, controles = self._controles(nombre)
        try:
            controles.poner_regla(regla, True)
        except (reglas.NoSePuede, guardian.ReglaRota, OSError) as error:
            raise Fallo(409, str(error)) from error
        return self.revisar_reglas(nombre)

    @_usa_la_carpeta
    def definir_proyecto(self, nombre):
        """La sesión que pregunta y completa las notas. Va aparte del alta: si no se abre, el proyecto ya está."""
        proyecto = self._con_ficha(nombre)
        hoy, nueva = self.hoy(), str(uuid.uuid4())
        resumen = lanzador.guardar_resumen(proyecto, self.configuracion)

        def componer(ajustes=None):
            return self.herramienta.orden_de_definir(proyecto, self.configuracion, resumen, hoy, nueva=nueva, ajustes=ajustes)

        return self._abrir_dentro(proyecto, t("Definir · {proyecto}", proyecto=proyecto.nombre), componer, sesion=nueva, con_nombre=True)

    @_usa_la_carpeta
    def crear_ficha(self, nombre, fuera=False):
        proyecto = self._buscar(nombre)
        if proyecto.notas:
            raise Fallo(409, t("«{nombre}» ya tiene ficha en la bóveda.", nombre=nombre))

        def componer(ajustes=None):
            return self.herramienta.orden_de_ficha(proyecto, self.configuracion, ajustes=ajustes)

        if fuera:
            return self._abrir(proyecto, componer())
        return self._abrir_dentro(proyecto, t("Ficha · {proyecto}", proyecto=proyecto.nombre), componer, con_nombre=True)

    def _con_terminal(self, accion, *argumentos):
        try:
            accion(*argumentos)
        except terminales.NoExiste:
            raise Fallo(404, t("Esa terminal ya no está abierta.")) from None
        except terminales.Terminada:
            raise Fallo(409, t("Esa sesión ya terminó.")) from None
        return {"hecho": True}

    def teclear(self, identificador, texto):
        """Las teclas van tal cual a una terminal que el propio panel abrió."""
        return self._con_terminal(self.abiertas.escribir, identificador, texto.encode("utf-8", "replace"))

    def redimensionar(self, identificador, filas, columnas):
        return self._con_terminal(self.abiertas.redimensionar, identificador, filas, columnas)

    def cerrar_terminal(self, identificador):
        hecho = self._con_terminal(self.abiertas.cerrar, identificador)
        self.vigia.soltar(identificador)
        self.adjuntados.soltar(identificador)
        return hecho

    def parar(self):
        """Ninguna sesión sobrevive al panel (se recuperan con «Reanudar»), ni sus ganchos. Una fusión a medias
        sigue por donde iba al volver a abrirlo."""
        self.fusiones.parar()
        self.vigia_de_agentes.parar()
        self.adjuntados.parar()
        self.abiertas.cerrar_todas()
        self.vigia.parar()
        self.avisos.parar()

    def parar_servicios(self):
        """Para los servicios de todos los proyectos. Solo lo usa la demostración: los de verdad siguen
        en marcha al cerrar el panel."""
        for proyecto in config.descubrir(self.configuracion):
            for servicio in self._definidos(proyecto):
                try:
                    self.operador.parar(proyecto, servicio)
                except servicios.Fallo:
                    pass  # no estaba en marcha, o este equipo no tiene systemd

    def _estados(self, proyecto):
        """A todos a la vez: si docker y systemd no contestan, se espera el tope de una consulta y no la suma. La página
        da por perdida la respuesta a los 20 segundos (`TOPE_DE_SERVICIOS`)."""
        definidos = self._definidos(proyecto)
        if not definidos:
            return []
        with ThreadPoolExecutor(len(definidos)) as a_la_vez:
            return list(a_la_vez.map(lambda servicio: self.operador.estado(proyecto, servicio), definidos))

    def _servicio(self, proyecto, identificador):
        for servicio in self._definidos(proyecto):
            if servicio.id == identificador:
                return servicio
        raise Fallo(404, t("«{proyecto}» no tiene ese servicio en la configuración de ManAgents.", proyecto=proyecto.nombre))

    def servicios(self, nombre):
        return {"servicios": self._estados(self._buscar(nombre))}

    @_usa_la_carpeta
    def actuar(self, nombre, identificador, accion):
        """Arranca o para un servicio. La orden sale de la configuración, no de la petición."""
        proyecto = self._buscar(nombre)
        servicio = self._servicio(proyecto, identificador)
        acciones = {  # acción → (quién la hace, qué se dice si falla)
            "arrancar": (self.operador.arrancar, marca("No se pudo arrancar «{servicio}»: {fallo}")),
            "parar": (self.operador.parar, marca("No se pudo parar «{servicio}»: {fallo}")),
        }
        if accion not in acciones:
            raise Fallo(400, t("La acción debe ser «arrancar» o «parar»."))
        if not proyecto.existe:
            raise Fallo(409, t("La carpeta {ruta} no existe. Corrige «ruta» en la ficha.", ruta=proyecto.ruta))
        actuar, no_se_pudo = acciones[accion]
        try:
            resultado = actuar(proyecto, servicio)
        except servicios.Fallo as fallo:
            raise Fallo(500, t(no_se_pudo, servicio=servicio.nombre, fallo=fallo)) from fallo
        return {**resultado, "servicios": self._estados(proyecto)}

    def registro(self, nombre, identificador):
        proyecto = self._buscar(nombre)
        servicio = self._servicio(proyecto, identificador)
        try:
            return {"registro": self.operador.registro(proyecto, servicio)}
        except servicios.Fallo as fallo:
            raise Fallo(500, t("No se pudo leer el registro de «{servicio}»: {fallo}", servicio=servicio.nombre, fallo=fallo)) from fallo

    def _con_agentes(self):
        """Las herramientas por las que se pregunta; la de siempre, la primera. También la que ya no se puede usar pero dejó
        agentes: siguen siendo del proyecto, y puede haber alguno en marcha."""
        dejadas = [h for h in self.sin_usar if h.nombre not in self.otras and h.hay_alguno()]
        return [h for h in (self.herramienta, *self.otras.values()) if h.capacidades.agente] + dejadas

    def _las_que_lanzan(self):
        """Con las que se puede lanzar un agente ahora."""
        return [h for h in (self.herramienta, *self.otras.values()) if h.capacidades.agente and h.instalada()]

    def _de_agentes(self, nombre):
        """La herramienta de un agente, por su nombre (el que lleva cada agente de la lista)."""
        for herramienta in self._con_agentes():
            if herramienta.nombre == nombre:
                return herramienta
        raise Fallo(400, t("Esa herramienta no lanza agentes en este equipo."))

    def _agentes(self, proyecto):
        """Todos sus agentes. Si alguna herramienta no contesta es un fallo: con los que faltan no se puede decidir nada."""
        lista, fallos = self._los_que_contestan(proyecto)
        if fallos:
            raise self._no_contestan(fallos)
        return lista

    @staticmethod
    def _no_contestan(fallos):
        motivos = "; ".join(fallo["motivo"] for fallo in fallos)
        return Fallo(500, t("No se pudo preguntar por las sesiones en segundo plano: {fallo}", fallo=motivos))

    def _los_que_contestan(self, proyecto, reciente=False):
        """(agentes, fallos): los de las herramientas que contestan y, de cada una que no, su nombre y el motivo. Con algún
        fallo la lista está a medias: que un agente no salga en ella no quiere decir que no lo haya. La que no está instalada
        no cuenta como fallo. `reciente`: es para enseñarla, no para decidir (`herramientas.base`)."""
        if not proyecto.existe:
            return [], []
        lista, fallos = [], []
        for herramienta in self._con_agentes():
            try:
                suyos = self._los_de(proyecto, herramienta, reciente)
            except FalloDeHerramienta as fallo:
                fallos.append({"herramienta": herramienta.nombre, "motivo": str(fallo)})
                continue
            for agente in suyos:
                agente["herramienta"] = herramienta.nombre
                agente.setdefault("adjuntable", True)
            lista.extend(suyos)
        lista.sort(key=lambda agente: agente["desde"], reverse=True)
        puestos = self.nombres.todos()
        for agente in lista:
            self._reconocer(proyecto, agente)
        lista = [agente for agente in lista if not self._es_de_otro(proyecto, agente)]
        try:
            tareas = self._tareas(proyecto) if any(agente["auto"] for agente in lista) else []
        except boveda.NotaIlegible:  # la página ya lo dice, y tampoco hay tareas con las que emparejarlos
            tareas = []
        for agente in lista:
            posibles = self._tareas_de(agente, tareas)
            agente["rama_de_su_tarea"] = posibles.pop() if len(posibles) == 1 else None
            propuesto = self._nombre_propuesto(agente)
            agente["nombre"] = agente.get("ilegible") or puestos.get(agente.get("sesion"), "") or propuesto
            if propuesto:
                self._titular_pestana(agente)
            quieto = agente.pop("quieto", False)
            # Una sesión que ya había acabado su turno y se paró después (el tope llega aunque no
            # trabaje) no está «parada sin acabar»: Claude Code la da por parada igual.
            if agente["estado"] == "parado":
                transcripcion = self._transcripcion(agente)
                if transcripcion and transcripcion.turno_acabado:
                    agente.update(estado="terminado", sesion_parada=True)
                _, final, paro = self._la_parada(agente, *informe.lo_apuntado(self.configuracion.datos, agente["id"]), transcripcion)
                agente["paro"] = informe.por_que_paro(paro, final)
            # Despertada al adjuntarla: Claude Code dice que trabaja, pero está esperando a que se le conteste.
            elif agente["estado"] == "trabajando" and quieto:
                transcripcion = self._transcripcion(agente)
                if transcripcion and transcripcion.turno_acabado:
                    agente["estado"] = "esperando"
        return lista, fallos

    def _los_de(self, proyecto, herramienta, reciente):
        try:
            return herramienta.listar_agentes(proyecto, reciente=reciente)
        except NoEstaInstalada as falta:
            return self._los_que_dejo(proyecto, herramienta, falta)

    def _los_que_dejo(self, proyecto, herramienta, falta):
        """Los agentes de una herramienta que ya no está, de lo que ManAgents apuntó al lanzarlos: no se sabe cómo van, pero no es
        que no los haya, y al que le quede tope puede estar en marcha. El que ya no tiene worktree es que se borró."""
        worktrees = Path(proyecto.ruta) / ".claude" / "worktrees"
        ultimos = {}  # rama → el último lanzado en ella: los demás se borraron antes
        for identificador, apunte in informe.apuntados(self.configuracion.datos, proyecto.nombre):
            rama, lanzado = informe.rama_apuntada(apunte), informe.segundos_de(apunte.get("lanzado")) or 0
            if rama and lanzado >= ultimos.get(rama, (0,))[0]:
                ultimos[rama] = (lanzado, identificador, apunte)
        suyos = {
            identificador: (lanzado, apunte, rama) for rama, (lanzado, identificador, apunte) in ultimos.items()
            if apunte.get("herramienta", self.herramienta.nombre) == herramienta.nombre and (worktrees / rama.removeprefix("worktree-")).is_dir()
        }
        en_marcha = herramienta.con_tope(suyos)
        return [
            {
                "id": identificador, "nombre": "", "tarea": apunte.get("tarea") or "", "auto": True, "estado": "desconocido",
                "vivo": identificador in en_marcha, "desde": agentes._fecha(lanzado * 1000) if lanzado else "", "rama": rama,
                "sesion": None, "adjuntable": False,
                "ilegible": t(
                    "{falta} Para quitar este agente sin él, en la carpeta del proyecto: {orden}", falta=falta,
                    orden=f"git worktree remove .claude/worktrees/{rama.removeprefix('worktree-')}"),
            }
            for identificador, (lanzado, apunte, rama) in suyos.items()
        ]

    def _reconocer(self, proyecto, agente):
        """Si lo lanzó ManAgents, para qué tarea y en qué rama, de lo que apuntó al lanzarlo: el nombre de su sesión, del que
        se deducía, lleva la tarea recortada y se puede cambiar desde dentro (`/rename`)."""
        apunte, fallo = informe.lo_apuntado(self.configuracion.datos, agente["id"])
        if not fallo and "proyecto" not in apunte and agente["rama"]:
            agente["rama"] = self._rama_de_su_worktree(proyecto, agente)
            apunte = self._recuperar_apunte(proyecto, agente) or apunte
        if apunte.get("tarea") and apunte.get("proyecto") == proyecto.nombre:
            rama = informe.rama_apuntada(apunte) or agente["rama"]
            if not rama and not agente.get("ilegible"):  # la de uno ilegible decide qué worktree se borra: no se deduce
                rama = agentes.rama_de_antes(apunte["tarea"])
            agente.update(auto=True, tarea=apunte["tarea"], rama=rama)

    def _es_de_otro(self, proyecto, agente):
        """Uno ilegible no dice de qué proyecto es, y sale en todos menos si ManAgents apuntó que es de otro que sigue ahí."""
        if not agente.get("ilegible"):
            return False
        suyo = informe.lo_apuntado(self.configuracion.datos, agente["id"])[0].get("proyecto")
        return suyo != proyecto.nombre and suyo in [otro.nombre for otro in config.descubrir(self.configuracion)]

    def _rama_de_su_worktree(self, proyecto, agente):
        """Sin proceso (parado, o recién caído), su sesión sale con la carpeta del repo, y del nombre solo se deduce la rama de antes
        de las huellas, que dos tareas que empiezan igual comparten. La suya la dice su transcripción; sin ella, se queda la deducida."""
        if agente["rama"] != agentes.rama_de_antes(agente["tarea"]):
            return agente["rama"]
        transcripcion = self._transcripcion(agente)
        suyo = transcripcion.worktree if transcripcion else None
        return agentes.rama_de(agente["nombre"], proyecto.nombre, suyo) if agentes.es_del_proyecto(suyo, proyecto.ruta) else agente["rama"]

    def _recuperar_apunte(self, proyecto, agente):
        """El de un agente que se lanzó sin que llegara a escribirse con su identificador (ManAgents se cerró entre medias, o
        falló la escritura): lo que se apuntó antes de lanzar en su rama. Vacío si no hay nada."""
        datos = self.configuracion.datos
        apunte = informe.lanzamiento_a_medias(datos, proyecto.nombre, agente["rama"])
        if apunte:
            try:
                informe.apuntar(datos, agente["id"], apunte)
                informe.olvidar_lanzamiento(datos, proyecto.nombre, agente["rama"])
                if self._transcripcion(agente):  # el borrador que se hiciera sin él no lleva su rama ni sus afirmaciones
                    informe.borrador(datos, agente["id"]).unlink(missing_ok=True)
                    self._informes.pop(agente["id"], None)
            except OSError:  # se vuelve a intentar en la siguiente consulta, y en esta ya se sabe
                pass
        return apunte

    @staticmethod
    def _tareas_de(agente, tareas):
        """Las que pueden ser la suya (`agentes.tareas_posibles`): más de una, solo con un agente de antes de las huellas."""
        return agentes.tareas_posibles(agente["rama"], agente["tarea"], [tarea.primera for tarea in tareas]) if agente["auto"] else set()

    def _nombre_propuesto(self, agente):
        """El que se ha puesto el propio agente (nombrar.py): está en su fichero, junto a sus afirmaciones, hasta que se
        borra. Los que no lanza ManAgents no tienen."""
        apunte, _ = informe.lo_apuntado(self.configuracion.datos, agente["id"])
        if not apunte.get("afirmaciones"):
            return ""
        try:
            with open(vivo.fichero_de_nombre(apunte["afirmaciones"]), encoding="utf-8", errors="replace") as fichero:
                return self._recortado(fichero.read(nombrar.LARGO_MAXIMO))
        except OSError:  # aún no se lo ha puesto
            return ""

    def _titular_pestana(self, agente):
        """Que su pestaña, si la tiene, lleve el nombre que se ha puesto: puede hacerlo con ella abierta."""
        abierta = self._pestana_de(agente)
        if abierta and abierta["titulo"] != agente["nombre"]:
            try:
                self.abiertas.titular(abierta["id"], agente["nombre"])
            except terminales.NoExiste:
                pass

    def _transcripcion(self, agente):
        leer = getattr(self._de_agentes(agente["herramienta"]), "transcripcion_de_agente", None)
        if not (leer and agente.get("sesion")):
            return None
        try:
            return leer(self.configuracion, agente["sesion"])
        except (FalloDeHerramienta, OSError):
            return None

    def _agente(self, proyecto, identificador, reciente=False):
        """Una sesión en segundo plano de este proyecto; las de otros no se tocan desde aquí."""
        agente = self._si_esta(proyecto, identificador, reciente)
        if agente is None:
            raise Fallo(404, t("«{proyecto}» no tiene esa sesión en segundo plano.", proyecto=proyecto.nombre))
        return agente

    def _si_esta(self, proyecto, identificador, reciente=False):
        """El agente, o None si no lo hay. Si no sale y alguna herramienta no contesta, no se sabe: es un fallo."""
        lista, fallos = self._los_que_contestan(proyecto, reciente)
        agente = next((uno for uno in lista if uno["id"] == identificador), None)
        if agente is None and fallos:
            raise self._no_contestan(fallos)
        return agente

    def agentes(self, nombre, parcial=False, reciente=False):
        """`parcial`: si una herramienta no contesta, vale con los agentes de las demás. Tiene que pedirlo quien sepa leer
        `fallos`: una aplicación de antes daría por borrados los que faltan."""
        proyecto = self._buscar(nombre)
        lista, fallos = self._los_que_contestan(proyecto, reciente)
        if fallos and not (parcial and len(fallos) < len(self._con_agentes())):
            raise self._no_contestan(fallos)
        for agente in lista:
            agente["conservado"] = self._conservado(proyecto, agente) if agente["auto"] else False
            agente["fusion"] = self.fusiones.para_la_pagina(agente["id"])
            if agente.get("ilegible"):  # su borrador saldría sin lo que hizo
                continue
            if agente["auto"] and agente["estado"] != "trabajando" and not agente["conservado"]:
                transcripcion = self._transcripcion(agente)
                clave = (self._estado_del_informe(agente), transcripcion.fin if transcripcion else None, agente.get("paro"))
                if self._informes.get(agente["id"]) == clave:
                    continue
                try:
                    texto, _ = self._informe(proyecto, agente)
                    if not boveda.leer_cabecera(texto)[0].get("falta"):  # si le falta algo, se vuelve a mirar
                        self._informes[agente["id"]] = clave
                except OSError as error:  # que no se pueda guardar no tumba la lista
                    print(t("managents: no se pudo guardar el informe del agente {id}: {error}", id=agente['id'], error=error), file=sys.stderr)
        return {"agentes": lista, "fallos": fallos, "tope": self.configuracion.tope_agente, "modelos": self._opciones_de_agente()}

    def _opciones_de_agente(self):
        """Con qué se puede lanzar: los modelos de cada herramienta, cada uno con la suya. Por defecto,
        el de la herramienta de siempre o, si no está instalada, el de la primera que lo esté."""
        opciones, lanzan = [], self._las_que_lanzan()
        for herramienta in lanzan:
            for opcion in herramienta.opciones_de_modelo(self.configuracion):
                defecto = opcion["defecto"] and herramienta is lanzan[0]
                opciones.append({**opcion, "herramienta": herramienta.nombre, "defecto": defecto})
        return opciones

    @_usa_la_carpeta
    def lanzar_agente(self, nombre, linea, texto, modelo=None, herramienta=None):
        """Lanza el agente autónomo sobre una tarea `#auto`, que se lee de la bóveda; con la herramienta
        de siempre si no se dice otra."""
        herramienta = self.herramienta if herramienta is None else self._de_agentes(herramienta)
        if modelo is not None and modelo not in herramienta.modelos:
            raise Fallo(400, t("Ese modelo no está entre los que puede usar el agente."))
        lanzan = self._las_que_lanzan()
        if herramienta not in lanzan:
            motivo = self.no_disponibles.get(herramienta.nombre) or str(NoEstaInstalada(herramienta.titulo))
            # Sin ninguna, también por qué no vale la que sí está.
            raise Fallo(409, " ".join(dict.fromkeys([motivo, *([] if lanzan else self.no_disponibles.values())])))
        proyecto = self._con_ficha(nombre)
        if not proyecto.existe:
            raise Fallo(409, t("La carpeta {ruta} no existe. Corrige «ruta» en la ficha.", ruta=proyecto.ruta))
        tareas = self._tareas(proyecto)
        candidatas = [tarea for tarea in tareas if tarea.texto == texto and tarea.linea == linea] or [
            tarea for tarea in tareas if tarea.texto == texto
        ]
        if len(candidatas) != 1:
            raise Fallo(409, t("Esa tarea ya no está en Tareas.md. Se ha vuelto a cargar la lista."))
        (tarea,) = candidatas
        if tarea.hecha or not tarea.auto:
            raise Fallo(409, t("El agente solo toma tareas abiertas marcadas con #auto."))
        rama = agentes.rama_de_tarea(tarea.primera)
        apunte = {}

        def apuntar(lo_suyo):
            """Antes de lanzarlo: si después falla algo, `_recuperar_apunte` sabe de quién es el que quedó en marcha."""
            nuevo = {
                "proyecto": proyecto.nombre,
                "herramienta": herramienta.nombre,
                "tarea": agentes.titulo(tarea.primera),
                "lanzado": datetime.now().astimezone().isoformat(timespec="seconds"),
                **lo_suyo,
            }
            try:
                informe.apuntar_lanzamiento(self.configuracion.datos, nuevo)
            except OSError as error:
                raise FalloDeHerramienta(t("no se pudo apuntar qué tarea lleva. {error}", error=error)) from error
            apunte.update(nuevo)

        suyo = (proyecto.nombre, rama)
        with self._lanzamiento:
            if suyo in self._lanzando:
                raise Fallo(409, t("El agente de esa tarea ya se está lanzando."))
            self._lanzando.add(suyo)
        try:
            for agente in self._agentes(proyecto):
                if agente["rama_de_su_tarea"] == rama:
                    raise Fallo(409, t("Esa tarea ya tiene un agente. Para lanzar otro, borra antes ese."))
                if rama in self._tareas_de(agente, tareas):
                    raise Fallo(409, t(
                        "Hay un agente en la rama `{rama}` que puede ser el de esta tarea o el de otra que empieza igual. Revísalo y "
                        "bórralo antes de lanzar otro.", rama=agente["rama"]))
            try:
                lanzado = herramienta.lanzar_agente(proyecto, self.configuracion, tarea, modelo=modelo, apuntar=apuntar)
            except Exception as fallo:
                if apunte and not isinstance(fallo, agentes.SinRespuesta):  # si se cortó, puede salir en la lista más tarde
                    self._deshacer_lanzamiento(proyecto, rama, tareas)
                raise
        except FalloDeHerramienta as fallo:
            raise Fallo(500, t("No se pudo lanzar el agente: {fallo}", fallo=fallo)) from fallo
        finally:
            with self._lanzamiento:
                self._lanzando.discard(suyo)
        self.vigia_de_agentes.seguir(proyecto.nombre, lanzado["id"])
        try:  # qué ficheros son de este lanzamiento: con eso se encuentra después su informe
            informe.apuntar(self.configuracion.datos, lanzado["id"], apunte)
            informe.olvidar_lanzamiento(self.configuracion.datos, proyecto.nombre, rama)
        except OSError as error:  # ya está en marcha, y queda lo que se apuntó antes: `_recuperar_apunte`
            print(t("managents: se lanzó el agente {id}, pero aún no se pudo completar su apunte: {error}", id=lanzado["id"], error=error), file=sys.stderr)
        return {**lanzado, "agentes": self._como_quedan(proyecto)}

    def _deshacer_lanzamiento(self, proyecto, rama, tareas):
        """Quita lo apuntado antes de un lanzamiento que falló, salvo que haya quedado un agente (sin tope se para, pero sigue en
        la lista, y puede no dejarse parar) o que no se pueda saber: entonces es suyo."""
        try:
            if not any(rama in self._tareas_de(agente, tareas) for agente in self._agentes(proyecto)):
                informe.olvidar_lanzamiento(self.configuracion.datos, proyecto.nombre, rama)
        except (Fallo, OSError):
            pass

    def _como_quedan(self, proyecto):
        """La lista de `agentes` después de hacer algo con uno. None si ahora no se puede leer: lo pedido ya está
        hecho, y contestar con un error haría pensar que no."""
        try:
            return self.agentes(proyecto.nombre)["agentes"]
        except Fallo:
            return None

    @_usa_la_carpeta
    def actuar_sobre_agente(self, nombre, identificador, accion, commit=None, fuera=False, texto=""):
        """`texto`: con «nombrar», el nombre."""
        if accion not in ("parar", "adjuntar", "conservar", "borrar", "fusionar", "dejar", "nombrar"):
            raise Fallo(400, t("La acción debe ser «lanzar», «parar», «adjuntar», «conservar», «fusionar», «dejar», «nombrar» o «borrar»."))
        proyecto = self._buscar(nombre)
        agente = self._agente(proyecto, identificador)
        if accion == "conservar":
            return self._conservar(proyecto, agente)
        if accion == "borrar":
            return self._borrar_agente(proyecto, agente)
        if accion == "fusionar":
            return self._aprobar(proyecto, agente, commit)
        if accion == "dejar":
            return self._dejar_de_fusionar(proyecto, agente)
        if accion == "nombrar":
            return self._nombrar_agente(proyecto, agente, texto)
        herramienta = self._de_agentes(agente["herramienta"])
        try:
            if accion == "parar":
                self._parar_agente(proyecto, agente, herramienta)
                return {"agentes": self._como_quedan(proyecto)}
            return self._adjuntar(proyecto, agente, herramienta, fuera)
        except FalloDeHerramienta as fallo:
            if accion == "parar":
                raise Fallo(500, t("No se pudo parar la sesión: {fallo}", fallo=fallo)) from fallo
            raise Fallo(500, t("No se pudo adjuntar la sesión: {fallo}", fallo=fallo)) from fallo

    def _parar_agente(self, proyecto, agente, herramienta):
        """Se apunta y se deja de seguir antes de pararlo, y se deshace si no se paró: en cuanto está parado, otra consulta
        puede hacer el borrador de su informe, que ya no se rehace, o avisar de que ha acabado.

        Que la orden falle o no conteste a tiempo no dice que no se parara: manda cómo está el agente. Si no se puede saber,
        el apunte se queda (es verdad que se pidió, y solo se lee si acaba parado) y se le sigue, que el aviso sacará de dudas."""
        self.vigia_de_agentes.olvidar(agente["id"])
        antes = self._apuntar_parada_de_ahora(agente["id"])
        try:
            herramienta.parar_agente(proyecto, agente["id"])
        except Exception as fallo:
            parado = self._se_ha_parado(proyecto, agente, herramienta, ESPERA_DE_PARADA)
            if parado:
                print(t("managents: la orden de parar el agente {id} falló, pero se ha parado: {error}", id=agente["id"], error=fallo), file=sys.stderr)
                return
            if parado is False:
                self._apuntar_parada(agente["id"], antes)
            self.vigia_de_agentes.recuperar(agente["id"])
            if parado is None:
                raise Fallo(
                    500, t("No se sabe si el agente se ha parado. Míralo en la lista antes de volver a intentarlo: {fallo}", fallo=fallo)
                ) from fallo
            raise

    @staticmethod
    def _se_ha_parado(proyecto, agente, herramienta, espera):
        """Si `agente`, tal como estaba, se ha parado; None si no se puede saber, o si ya no sale en la lista. Se mira hasta
        `espera` segundos: la parada puede llegar poco después de que se corte la orden."""
        def en_pie(uno):  # el que espera una respuesta puede no tener proceso, y al pararlo deja de esperarla
            return uno["vivo"] or uno["estado"] == "esperando"

        if not en_pie(agente):
            return False  # ya no lo estaba: no ha sido ahora
        hasta = time.monotonic() + espera
        while True:
            try:
                ahora = next((uno for uno in herramienta.listar_agentes(proyecto) if uno["id"] == agente["id"]), None)
                parado = None if ahora is None else not en_pie(ahora)
            except Exception:
                parado = None
            if parado or time.monotonic() >= hasta:
                return parado
            time.sleep(PAUSA_DE_PARADA)

    def _apuntar_parada_de_ahora(self, identificador):
        """Devuelve lo que había apuntado, por si hay que deshacerlo."""
        antes = informe.lo_apuntado(self.configuracion.datos, identificador)[0].get("parado_a_mano")
        self._apuntar_parada(identificador, datetime.now().astimezone().isoformat(timespec="milliseconds"))
        return antes

    def _apuntar_parada(self, identificador, momento):
        """Sin que un fallo al escribirlo impida pararlo, que es lo que se ha pedido."""
        try:
            informe.anotar_parada(self.configuracion.datos, identificador, momento)
        except OSError as error:
            print(t("managents: no se pudo apuntar que el agente {id} se paró a mano: {error}", id=identificador, error=error), file=sys.stderr)

    @contextlib.contextmanager
    def _despertando(self, agente):
        """Adjuntarse a uno parado lo despierta: por qué se paró antes ya no cuenta. Se apunta antes de abrirlo, para no pisar
        lo que pase después, y se deshace si no se abre."""
        datos = self.configuracion.datos

        def apuntar(momento):
            try:
                informe.anotar_despertar(datos, agente["id"], momento)
            except OSError as error:
                print(t("managents: no se pudo apuntar que se despertó al agente {id}: {error}", id=agente["id"], error=error), file=sys.stderr)

        antes = informe.lo_apuntado(datos, agente["id"])[0].get("despertado")
        apuntar(datetime.now().astimezone().isoformat(timespec="milliseconds"))
        try:
            yield
        except Exception:
            apuntar(antes)
            raise

    def _pestana_de(self, agente):
        """La pestaña viva con ese agente dentro, si la hay. Las de OpenCode se conocen por su sesión."""
        return self.abiertas.de_agente(agente["id"]) or (self.abiertas.de_sesion(agente["sesion"]) if agente.get("sesion") else None)

    def _adjuntar(self, proyecto, agente, herramienta, fuera):
        """Su sesión, en una pestaña del panel o, con `fuera`, en Konsole. Si ya está en una pestaña, esa.

        A los que lanza ManAgents se les pone antes el tope entero: uno parado despierta sin ninguno. Con la
        pestaña abierta se va renovando (`Adjuntados`)."""
        orden = herramienta.orden_de_adjuntar(agente["id"])
        sigue = hasattr(herramienta, "renovar_tope")  # el agente, al cerrar la pestaña
        if not proyecto.existe:
            raise Fallo(409, t("La carpeta {ruta} no existe. Corrige «ruta» en la ficha.", ruta=proyecto.ruta))
        if sigue and agente["auto"]:
            herramienta.poner_tope(agente["id"], self.configuracion.tope_agente, self.configuracion.datos)
        despertando = self._despertando(agente) if sigue and agente["auto"] and not agente["vivo"] else contextlib.nullcontext()
        cambia = getattr(herramienta, "han_cambiado", lambda: None)
        if fuera:
            with despertando:
                abierta = self._abrir(proyecto, orden)
            cambia()
            return abierta
        with self._apertura:
            abierta = self._pestana_de(agente)
            if abierta:
                return {"terminal": abierta}
            try:
                with despertando:
                    terminal = self.abiertas.abrir(
                        proyecto.nombre,
                        self._nombre_propuesto(agente) or agente["tarea"] or t("Sesión en segundo plano"),
                        proyecto.ruta,
                        orden,
                        sesion=agente.get("sesion"),
                        entorno=self.herramienta.entorno_de_sesion(),
                        herramienta=herramienta.nombre,
                        agente=agente["id"] if sigue else None,
                        de_agente=True,
                        nombre=self.nombres.de(agente.get("sesion")),
                    )
            except OSError as error:
                raise Fallo(500, t("No se pudo abrir la terminal: {error}", error=error)) from error
        cambia()
        if sigue and agente["auto"]:
            self.adjuntados.seguir(
                terminal["id"],
                lambda: herramienta.renovar_tope(agente["id"], self.configuracion.tope_agente, self.configuracion.datos))
        if agente.get("sesion"):
            self._seguir_adjuntada(terminal["id"], proyecto, agente, herramienta)
        return {"terminal": terminal}

    def _seguir_adjuntada(self, terminal, proyecto, agente, herramienta):
        """«En vivo» de la pestaña de un agente. No lleva los ganchos: lo que se sabe sale de su transcripción o, con
        OpenCode, de su base, que se vuelve a mirar cada tanto."""
        raiz = Path(proyecto.ruta)
        if agente["rama"]:
            raiz = raiz / ".claude" / "worktrees" / agente["rama"].removeprefix("worktree-")
        transcripciones = antes = releer = None
        if herramienta is self.herramienta:
            transcripciones = sesiones.carpeta_de_sesiones(raiz, self.configuracion.sesiones)
        else:
            antes = self._lo_de_antes(herramienta, agente["sesion"])
            if antes:  # si ya no se pudo, no se insiste
                def releer():
                    return self._lo_de_antes(herramienta, agente["sesion"])
        self.vigia.seguir(
            terminal,
            self.configuracion.cache / "vivo" / f"{terminal}.sin-ganchos",
            raiz,
            transcripciones,
            sesion=agente["sesion"],
            aviso=self.configuracion.aviso_contexto,
            antes=antes,
            releer=releer,
        )

    def _borrar_agente(self, proyecto, agente):
        """Quita la sesión en segundo plano, su worktree (con `claude rm`) y su conversación. Lo conservado
        en `Informes/` se queda; el borrador y las afirmaciones, no. Uno que ya terminó pero sigue vivo
        se para antes; uno que trabaja, no se toca."""
        if agente["estado"] == "trabajando":
            raise Fallo(409, t("El agente sigue trabajando: páralo antes de borrarlo."))
        if self.fusiones.en_curso(agente["id"]):
            raise Fallo(409, t("Su trabajo se está fusionando: para borrarlo, espera a que acabe o pulsa «Dejar de fusionar»."))
        if self._pestana_de(agente):
            raise Fallo(409, t("Su sesión está abierta en una pestaña: ciérrala antes de borrarlo."))
        # Mientras no salía en la lista se pudo lanzar otro en su rama, y el worktree sería ya de ese.
        if agente.get("ilegible") and any(
            otro["rama"] == agente["rama"] and otro["id"] != agente["id"] for otro in self._agentes(proyecto)
        ):
            agente["rama"] = None
        herramienta = self._de_agentes(agente["herramienta"])
        de_agentes = getattr(herramienta, "sesiones_de_agentes", None)
        if de_agentes:  # que su coste quede en el libro antes de que desaparezca su conversación
            self.volcar(proyecto, de_agentes(proyecto, self.configuracion))
        try:
            if agente["vivo"]:  # si luego no se deja borrar, se queda parado
                self._parar_agente(proyecto, agente, herramienta)
            self._quitar_agente(proyecto, agente, herramienta)
        except FalloDeHerramienta as fallo:
            raise Fallo(409, t("No se pudo borrar el agente: {fallo}", fallo=fallo)) from fallo
        apunte, fallo = informe.lo_apuntado(self.configuracion.datos, agente["id"])
        if fallo:
            print(t("managents: se borró el agente {id}, pero pueden quedar sus afirmaciones en los datos de ManAgents: {error}", id=agente["id"], error=fallo), file=sys.stderr)
        try:
            if agente.get("sesion"):
                herramienta.borrar_sesion(proyecto, self.configuracion, agente["sesion"])
            informe.borrador(self.configuracion.datos, agente["id"]).unlink(missing_ok=True)
            informe.marca_del_tope(self.configuracion.datos, agente["id"]).unlink(missing_ok=True)
            if apunte.get("afirmaciones"):
                Path(apunte["afirmaciones"]).unlink(missing_ok=True)
                vivo.fichero_de_nombre(apunte["afirmaciones"]).unlink(missing_ok=True)
        except (OSError, FalloDeHerramienta) as error:
            raise Fallo(500, t("Se quitó el agente, pero no su conversación: {error}", error=getattr(error, 'strerror', None) or error)) from error
        if agente.get("sesion"):
            self._olvidar_nombres(agente["sesion"])
        self._informes.pop(agente["id"], None)
        self.fusiones.olvidar(agente["id"])
        return {"agentes": self._como_quedan(proyecto)}

    def _quitar_agente(self, proyecto, agente, herramienta):
        """A uno que espera una respuesta sin proceso, la herramienta puede tener que pararlo para quitarlo
        (`agentes.Agentes.borrar`): se apunta, por si luego no lo quita."""
        sin_proceso = agente["estado"] == "esperando" and not agente["vivo"]
        antes = self._apuntar_parada_de_ahora(agente["id"]) if sin_proceso else None
        try:
            herramienta.borrar_agente(proyecto, agente["id"], agente.get("rama"))
        except Exception:
            # Una sola mirada: casi siempre es que se ha negado, sin pararlo.
            if sin_proceso and self._se_ha_parado(proyecto, agente, herramienta, 0) is False:
                self._apuntar_parada(agente["id"], antes)
            raise

    def _estado_del_informe(self, agente):
        return "parado" if agente.get("sesion_parada") else agente["estado"]

    def _la_parada(self, agente, apunte, fallo, transcripcion):
        """(a_mano, final, quién lo paró) del último final del agente: `informe.de_la_parada` y `quien_lo_paro`. Si no se
        puede averiguar, no consta: ni la lista ni el informe se quedan sin salir por eso."""
        estado = self._estado_del_informe(agente)
        if not agente["auto"]:  # las de la persona no llevan tope: de lo que duraron no se deduce que las parara
            transcripcion = None
        try:
            como = getattr(self._de_agentes(agente["herramienta"]), "como_se_paro", None)
            final, cuando = como(self.configuracion, agente["id"]) if como else (None, None)
            if agente.get("fallido"):  # lo dice su herramienta, y ya estaba parado cuando saltara el tope o se pulsara «Parar»
                final, cuando = informe.SOLO, None
            a_mano, final = informe.de_la_parada(apunte, fallo, final, cuando)
            tope = apunte.get("tope") or self.configuracion.tope_agente
            return a_mano, final, informe.quien_lo_paro(estado, transcripcion, tope, a_mano, final)
        except Exception:
            return None, None, informe.quien_lo_paro(estado, None, None, None)

    def _ruta_del_informe(self, proyecto, agente, apunte):
        """Dónde está conservado o irá al conservarlo: la que se le dio al lanzarlo o, si no consta (es de antes, o no se
        puede leer su apunte), la del que ya se conservó o una con su fecha de inicio."""
        if not proyecto.notas:
            return None
        if apunte.get("informe"):
            return Path(apunte["informe"])
        ya_conservado = informe.conservado_de(proyecto.notas, agente["id"])
        if ya_conservado:
            return ya_conservado
        momento = informe.segundos_de(agente.get("desde"))
        nombre = (agente.get("rama") or "").removeprefix("worktree-") or agente["id"]
        cuando = datetime.fromtimestamp(momento) if momento is not None else datetime.now()
        worktree = f"{nombre}-{agente['id']}"
        return informe.rutas(proyecto.notas, self.configuracion.datos, proyecto.nombre, worktree, cuando)[1]

    def _conservado(self, proyecto, agente):
        apunte, _ = informe.lo_apuntado(self.configuracion.datos, agente["id"])
        ruta = self._ruta_del_informe(proyecto, agente, apunte)
        try:
            return bool(ruta) and informe.conservado(boveda.leer(ruta))
        except boveda.NotaIlegible:  # si está ahí, en la bóveda sigue; por qué no se lee se dice al abrirlo
            return os.path.lexists(ruta)

    def _hechos_de_git(self, proyecto, agente, transcripcion):
        """(`informe.Rama`, worktree, fin de su sesión): lo que git sabe de su rama hasta que acabó."""
        rama = agente.get("rama") or (transcripcion.rama if transcripcion else None)
        worktree = transcripcion.worktree if transcripcion and transcripcion.worktree else None
        if worktree is None and rama and rama.startswith("worktree-"):
            worktree = str(Path(proyecto.ruta) / ".claude" / "worktrees" / rama.removeprefix("worktree-"))
        fin = informe.segundos_de(transcripcion.fin) if transcripcion else None
        hechos = informe.de_git(
            proyecto.ruta, transcripcion.base if transcripcion else None, rama, worktree, None if fin is None else fin + 120
        )
        return hechos, worktree, fin

    def _informe(self, proyecto, agente):
        """(texto, estado): `conservado` (el de la bóveda, que ya no cambia), `trabajando` (calculado al
        vuelo), `borrador` (en los datos de ManAgents; no se rehace mientras ni su estado, ni quién lo paró, ni su sesión,
        ni el idioma cambien, y si su sesión ya no está se queda el que había; al que le falta algo que no se pudo leer,
        sí: `informe.por_rehacer`) o `guardado` (uno que dejó en la bóveda el ManAgents de antes, cuando ya no queda de
        dónde rehacerlo). Lo que no se pueda leer y le falte, lo dice él. `NotaIlegible` si es el propio informe el que no se
        lee, salvo un borrador con su sesión: se compone otra vez, sin guardarlo encima."""
        apunte, fallo = informe.lo_apuntado(self.configuracion.datos, agente["id"])
        definitivo = self._ruta_del_informe(proyecto, agente, apunte)
        en_la_boveda = boveda.leer(definitivo) if definitivo else ""
        if informe.conservado(en_la_boveda):
            return en_la_boveda, "conservado"
        if agente.get("ilegible"):  # se enseña el que hubiera, sin rehacerlo: saldría sin lo que hizo
            previo = boveda.leer(informe.borrador(self.configuracion.datos, agente["id"]))
            if not previo:
                raise boveda.NotaIlegible(agente["ilegible"])
            return previo, "borrador"
        transcripcion = self._transcripcion(agente)
        estado = self._estado_del_informe(agente)
        trabajando = agente["estado"] == "trabajando"
        a_mano, final, paro = self._la_parada(agente, apunte, fallo, transcripcion)
        borrador = None if trabajando else informe.borrador(self.configuracion.datos, agente["id"])
        if borrador is not None:
            try:
                previo = boveda.leer(borrador)
            except boveda.NotaIlegible:
                if transcripcion is None:  # lo que midió de ella solo está ahí
                    raise
                previo, borrador = "", None
            cabecera = boveda.leer_cabecera(previo)[0]
            hecho_con = (cabecera.get("estado"), cabecera.get("fin"), cabecera.get("idioma", idioma.ORIGEN))
            vale = previo and not informe.por_rehacer(cabecera, transcripcion is not None, fallo)
            # Se le despertó y volvió a pararse sin escribir nada: solo cambia quién lo paró. Uno de antes no lo lleva apuntado.
            vale = vale and (transcripcion is None or fallo or cabecera.get("paro", paro) == paro)
            if vale and (transcripcion is None or hecho_con == (estado, transcripcion.fin or "", idioma.actual())):
                if transcripcion is not None and "punta" not in cabecera:  # de antes de que se apuntara
                    hechos_de_git = self._hechos_de_git(proyecto, agente, transcripcion)[0]
                    if hechos_de_git.punta:
                        previo = informe.con_su_rama(previo, hechos_de_git)
                        informe.guardar(borrador, previo)
                return previo, "borrador"
            if transcripcion is None and en_la_boveda:
                return en_la_boveda, "guardado"
        hechos_de_git, worktree, fin = self._hechos_de_git(proyecto, agente, transcripcion)
        ruta_de_afirmaciones = apunte.get("afirmaciones")
        afirmaciones, pendientes, falta = [], [], ""
        if fallo:
            falta = informe.ROTO if isinstance(fallo, informe.ApunteRoto) else informe.SIN_LEER
            problema = t(
                "No se pudo leer lo que ManAgents apuntó de este agente: faltan sus afirmaciones, puede faltar su entrada en la "
                "bitácora y no consta con qué tope se lanzó. {error}", error=fallo)
            # Dónde se le pidió dejarlas no consta: si las escribió, no es escribir fuera de sitio.
            suyas = [ruta for ruta in (transcripcion.escritos if transcripcion else []) if self._son_afirmaciones(ruta)]
            ruta_de_afirmaciones = suyas[-1] if suyas else None
        else:
            try:
                afirmaciones, pendientes, problema = informe.leer_afirmaciones(ruta_de_afirmaciones)
            except boveda.NotaIlegible as error:
                falta, problema = informe.SIN_LEER, t("Faltan sus afirmaciones y lo que dejó para la bitácora. {error}", error=error)
            try:
                if not trabajando:
                    self._apuntar_en_bitacora(proyecto, agente, fin, hechos_de_git)
            except OSError as error:  # tampoco si no se deja escribir: el informe sale igual
                if not falta:
                    sin_entrada = t("Su entrada en la bitácora no se pudo apuntar. {error}", error=error)
                    falta, problema = informe.SIN_LEER, f"{problema} {sin_entrada}" if problema else sin_entrada
        try:
            tareas, sin_tareas = self._tareas(proyecto), None
        except boveda.NotaIlegible as error:
            tareas, sin_tareas = [], error
        posibles = self._tareas_de(agente, tareas)
        de_la_tarea = [tarea for tarea in tareas if agentes.rama_de_tarea(tarea.primera) in posibles]
        # La bitácora nombra el informe por su nombre en la bóveda aunque aún no esté allí.
        nombrado = Path(apunte["informe"]).name if apunte.get("informe") else None
        texto = informe.componer(
            informe.Datos(
                agente=agente["id"],
                proyecto=proyecto.nombre,
                tarea=agente["tarea"],
                estado=estado,
                tope=apunte.get("tope") or self.configuracion.tope_agente,
                transcripcion=transcripcion,
                rama=hechos_de_git,
                afirmaciones=afirmaciones,
                pendientes=pendientes,
                problema=problema,
                worktree=worktree,
                boveda=str(self.configuracion.boveda),
                bitacora=str(proyecto.notas / "Bitacora.md") if proyecto.notas else "",
                tarea_ahora=sin_tareas or (informe.VARIAS if len(posibles) > 1 else de_la_tarea[-1] if de_la_tarea else None),
                a_mano=a_mano,
                final=final,
                guardado=nombrado or (definitivo.name if definitivo is not None and not trabajando and not fallo else None),
                sesion=agente.get("sesion"),
                generado=datetime.now().strftime("%Y-%m-%d %H:%M"),
                ruta_de_afirmaciones=ruta_de_afirmaciones,
                falta=falta,
            )
        )
        if borrador is not None:
            informe.guardar(borrador, texto)
        return texto, "trabajando" if trabajando else "borrador"

    def _son_afirmaciones(self, ruta):
        return Path(ruta).parent == self.configuracion.datos / "agentes" and ruta.endswith(".afirmaciones.json")

    def _apuntar_en_bitacora(self, proyecto, agente, fin, rama):
        """Escribe, una sola vez, la entrada de un agente que ya no trabaja, con lo que dejó para ella. La escribe
        ManAgents y no el agente: varios a la vez leían el fichero y lo reescribían entero, y se perdían entradas.
        Si no se puede leer lo que dejó o si ya está puesta, `NotaIlegible`: no se sabe si toca escribirla. Si lo que no se puede
        es escribirla, otro `OSError`."""
        datos = self.configuracion.datos
        with self._bitacora:
            apunte = informe.leer_apunte(datos, agente["id"]) or {}
            hecho, pregunta = informe.leer_entrada(apunte.get("afirmaciones"))
            if not (proyecto.notas and apunte.get("informe") and (hecho or pregunta)) or apunte.get("en_la_bitacora"):
                return
            cuando = datetime.now() if fin is None else datetime.fromtimestamp(fin)
            boveda.anadir_a_bitacora(
                proyecto.notas / "Bitacora.md",
                informe.entrada(cuando.strftime("%Y-%m-%d"), agente["tarea"], hecho, pregunta, apunte["informe"], rama),
                salvo_si=Path(apunte["informe"]).name,  # la ha podido escribir el agente u otro ManAgents
            )
            informe.anotar_entrada(datos, agente["id"])

    def _en_la_boveda(self, proyecto, ruta):
        try:
            return str(Path(ruta).relative_to(proyecto.notas))
        except ValueError:
            return str(ruta)

    def _conservar(self, proyecto, agente):
        """Deja en `Informes/` del proyecto el informe del agente y su registro de ahora: el usuario lo
        ha dado por bueno. Solo de los que lanza ManAgents y ya no trabajan; conservado, no cambia."""
        if not proyecto.notas:
            raise Fallo(409, t("«{proyecto}» todavía no tiene ficha en la bóveda.", proyecto=proyecto.nombre))
        if not agente["auto"]:
            raise Fallo(409, t("Solo se conservan los informes de los agentes que lanza ManAgents."))
        if agente["estado"] == "trabajando":
            raise Fallo(409, t("El agente sigue trabajando: su informe aún puede cambiar. Espera a que acabe."))
        try:
            texto, estado = self._informe(proyecto, agente)
            apunte, fallo = informe.lo_apuntado(self.configuracion.datos, agente["id"])
            ruta = self._ruta_del_informe(proyecto, agente, apunte)
            if estado != "conservado":
                if fallo and not isinstance(fallo, informe.ApunteRoto):  # no se sabe con qué nombre: el que cita la bitácora
                    raise fallo
                if informe.por_rehacer(boveda.leer_cabecera(texto)[0], self._transcripcion(agente) is not None, fallo):
                    raise Fallo(409, t("Al informe le falta algo que ahora no se puede leer, y una vez conservado ya no cambia. Ábrelo para ver qué es y vuelve a intentarlo."))
                registro = self.registro_de_agente(proyecto.nombre, agente["id"], agente)["registro"]
                informe.conservar(ruta, texto, registro or t("La conversación ya no estaba: no queda registro.\n"), datetime.now())
                informe.borrador(self.configuracion.datos, agente["id"]).unlink(missing_ok=True)
        except OSError as error:
            raise Fallo(500, t("No se pudo conservar el informe: {error}", error=error.strerror or error)) from error
        return {"conservado": self._en_la_boveda(proyecto, ruta), "agentes": self._como_quedan(proyecto)}

    def informe_de_agente(self, nombre, identificador):
        proyecto = self._buscar(nombre)
        try:
            agente = self._agente(proyecto, identificador)
        except Fallo as no_sale:
            return self._informe_sin_agente(proyecto, identificador, no_sale)
        if not agente["auto"]:
            raise Fallo(409, t("Solo tienen informe los agentes que lanza ManAgents."))
        texto, estado = self._su_informe(proyecto, agente)
        return self._respuesta_de_informe(proyecto, agente, texto, estado)

    def _su_informe(self, proyecto, agente):
        try:
            return self._informe(proyecto, agente)
        except boveda.NotaIlegible:  # su texto ya dice cuál es y por qué
            raise
        except OSError as error:
            raise Fallo(500, t("No se pudo guardar el informe: {error}", error=error.strerror or error)) from error

    def _respuesta_de_informe(self, proyecto, agente, texto, estado):
        apunte, _ = informe.lo_apuntado(self.configuracion.datos, agente["id"])
        en_la_boveda = estado in ("conservado", "guardado")
        ruta = self._ruta_del_informe(proyecto, agente, apunte) if en_la_boveda else None
        return {
            "informe": informe.sin_cabecera(texto),
            "estado": estado,
            "guardado": self._en_la_boveda(proyecto, ruta) if ruta else None,
        }

    def _informe_sin_agente(self, proyecto, identificador, no_sale):
        texto, estado = self._texto_sin_agente(proyecto, identificador, no_sale)
        return self._respuesta_de_informe(proyecto, {"id": identificador, "estado": "desconocido"}, texto, estado)

    def _texto_sin_agente(self, proyecto, identificador, no_sale):
        """(informe, estado) de un agente que ya no está en la lista (se borró con `claude rm`): su borrador o el
        conservado, si ManAgents lo lanzó para este proyecto. `no_sale`: el fallo al buscarlo; si es que su herramienta no
        contesta, sin informe se dice eso, y no que no lo haya."""
        datos = self.configuracion.datos
        apunte, fallo = informe.lo_apuntado(datos, identificador) if agentes._ID.fullmatch(identificador) else ({}, None)
        if fallo:  # de qué proyecto es lo dicen también sus informes
            conservado = informe.conservado_de(proyecto.notas, identificador)
            # El borrador, solo si hace falta: puede ser otro que no se lea.
            de_quien = None if conservado else boveda.leer_cabecera(boveda.leer(informe.borrador(datos, identificador)))[0].get("proyecto")
            if not conservado and not de_quien:
                raise Fallo(500, str(fallo))
            apunte = {"proyecto": proyecto.nombre if conservado else de_quien, "informe": conservado}
        if apunte.get("proyecto") != proyecto.nombre:
            raise no_sale
        conservado = boveda.leer(Path(apunte["informe"])) if apunte.get("informe") else ""
        if informe.conservado(conservado):
            return conservado, "conservado"
        borrador = boveda.leer(informe.borrador(datos, identificador))
        if not borrador:
            raise Fallo(404, t("Ese agente no dejó informe.")) if no_sale.estado == 404 else no_sale
        return borrador, "borrador"

    # ---- Aprobar y fusionar su rama ----

    def _por_que_no_se_aprueba(self, agente, rama):
        """Por qué no se puede fusionar ahora lo que hizo un agente, o None si se puede."""
        if (self.fusiones.leer(agente["id"]) or {}).get("paso") in (*fusion.EN_CURSO, fusion.FUSIONADA):
            return t("Su trabajo ya está aprobado.")
        if not agente["auto"]:
            return t("Solo se fusiona el trabajo de los agentes que lanza ManAgents.")
        if agente.get("ilegible"):
            return agente["ilegible"]
        if agente["estado"] != "terminado":
            return t("El agente no ha terminado su trabajo.")
        if not rama.existe or not rama.base or not rama.punta:
            return t("Su rama ya no está, o no se sabe de dónde salió.")
        if rama.base == rama.punta:
            return t("El agente no ha dejado ningún commit.")
        if rama.sin_commit:
            return t("Hay cambios sin commit en su worktree: haz commit o descártalos.")
        if rama.posteriores:
            return t("Su rama tiene commits de después de su sesión, que aquí no se ven: fusiónala a mano.")
        return rama.ilegible  # el que se dio por bueno al conservarlo puede ser otro

    def _aprobar(self, proyecto, agente, commit):
        """La persona da por bueno ese commit, el que ha visto en «Cambios». Lo demás lo hace `fusion.Fusiones`."""
        if not (isinstance(commit, str) and commit):
            raise Fallo(400, t("Falta decir qué commit se aprueba."))
        rama = self._que_comparar(proyecto, agente["id"], None)
        motivo = self._por_que_no_se_aprueba(agente, rama)
        if motivo:
            raise Fallo(409, motivo)
        if commit != rama.punta:
            raise Fallo(409, t("La rama del agente ha cambiado: vuelve a abrir sus cambios."))
        situacion = puerta.situacion(proyecto.ruta, self.operador.ejecutar)
        if situacion.caso == puerta.NO_SE_SABE:
            raise Fallo(409, t("No se pudo preguntar a GitHub qué exige para fusionar: {motivo}", motivo=situacion.motivo))
        try:
            self.fusiones.empezar(agente["id"], proyecto.nombre, proyecto.ruta, rama.nombre, rama.base, commit, situacion)
        except fusion.YaEnMarcha:
            raise Fallo(409, t("Su trabajo ya está aprobado.")) from None
        except OSError as error:
            raise Fallo(500, t("No se pudo guardar: {error}", error=error.strerror or error)) from error
        return {"agentes": self._como_quedan(proyecto)}

    def _dejar_de_fusionar(self, proyecto, agente):
        try:
            self.fusiones.dejar(agente["id"])
        except fusion.NoEstaEnCurso:
            raise Fallo(409, t("Su trabajo ya no se está fusionando.")) from None
        except OSError as error:
            raise Fallo(500, t("No se pudo guardar: {error}", error=error.strerror or error)) from error
        return {"agentes": self._como_quedan(proyecto)}

    def _puerta_de(self, estado):
        suya = reglas.Controles(self._buscar(estado["proyecto"]), self.configuracion, claude=self.herramienta.claude).puerta(estado["repo"])
        return suya if suya.activa else None

    def _titulo_de_fusion(self, estado):
        return informe.lo_apuntado(self.configuracion.datos, estado["agente"])[0].get("tarea") or estado["rama"]

    def _al_acabar_de_fusionar(self, estado):
        """Avisa y, si ha entrado, deja hecho lo que la persona haría después: conservar el informe y marcar la tarea."""
        self.avisos.de_fusion(estado, self._titulo_de_fusion(estado))  # lo primero: lo demás puede fallar
        if estado["paso"] != fusion.FUSIONADA:
            return None
        try:
            proyecto = self._buscar(estado["proyecto"])
        except Fallo as fallo:  # ya no está, o su ficha no se puede leer
            print(t("managents: fusionado, pero sin conservar el informe del agente {id}: {error}", id=estado["agente"], error=fallo), file=sys.stderr)
            return t("No se ha podido marcar su tarea en la bóveda: márcala tú.")
        try:
            self._conservar(proyecto, self._agente(proyecto, estado["agente"]))
        except Fallo as fallo:
            print(t("managents: fusionado, pero sin conservar el informe del agente {id}: {error}", id=estado["agente"], error=fallo), file=sys.stderr)
        try:
            tareas = self._tareas(proyecto)
        except boveda.NotaIlegible:
            return t("No se ha podido marcar su tarea en la bóveda: márcala tú.")
        apunte, _ = informe.lo_apuntado(self.configuracion.datos, estado["agente"])
        posibles = agentes.tareas_posibles(estado["rama"], apunte.get("tarea"), [tarea.primera for tarea in tareas])
        suyas = [tarea for tarea in tareas if len(posibles) == 1 and agentes.rama_de_tarea(tarea.primera) in posibles]
        if any(tarea.hecha for tarea in suyas):
            return None
        try:  # si se cambió o se quitó mientras tanto, no se adivina cuál era
            (suya,) = suyas
            boveda.marcar_tarea(proyecto.notas / "Tareas.md", suya.linea, suya.texto, True)
        except (ValueError, OSError, boveda.TareaNoEncontrada):
            return t("No se ha podido marcar su tarea en la bóveda: márcala tú.")
        return None

    def _para_aprobar(self, proyecto, identificador, rama):
        """Lo que necesita el botón de «Cambios»: si se puede, por qué no, y qué va a pasar."""
        agente = self._si_esta(proyecto, identificador)
        if agente is None:
            return None
        motivo = self._por_que_no_se_aprueba(agente, rama)
        try:
            en_github = puerta.remoto_de_github(proyecto.ruta, self.operador.ejecutar) is not None
        except puerta.NoContesta:
            en_github = True  # no se promete una mezcla local: al aprobar se vuelve a mirar y se dice por qué no se puede
        return {
            "proyecto": proyecto.nombre,
            "id": identificador,
            "puede": motivo is None,
            "porque": motivo,
            "github": en_github,
            "ci": bool(rama.punta) and self.fusiones.hay_flujos(proyecto.ruta, rama.punta),
            "estado": self.fusiones.para_la_pagina(identificador),
        }

    # ---- Los cambios de su rama ----

    def cambios(self, nombre, identificador=None, fichero=None):
        """Los ficheros que cambió un agente en su rama, por su id o por su informe guardado. Sin comparación posible,
        `base` y `punta` son None y `aviso` dice por qué; con ellos, `aviso` es que no se pudo leer su informe de la bóveda y
        pueden no ser los suyos. De un agente de la lista, además, si se puede aprobar."""
        proyecto = self._buscar(nombre)
        rama = self._que_comparar(proyecto, identificador, fichero)
        leidos = self._leer_cambios(proyecto, rama)
        se_puede = None if identificador is None or not leidos["punta"] else self._para_aprobar(proyecto, identificador, rama)
        return {**leidos, "aprobar": se_puede}

    @staticmethod
    def _leer_cambios(proyecto, rama):
        de_git, total, aviso = [], 0, None
        if not rama.punta:
            aviso = rama.fallo or t(
                "No consta de qué commit salió la rama ni cuál fue el último del agente: el informe es de antes de que "
                "ManAgents los apuntara, o su conversación ya no está.")
        else:
            try:
                de_git = cambios.ficheros(proyecto.ruta, rama.base, rama.punta)
                total = cambios.commits(proyecto.ruta, rama.base, rama.punta)
            except cambios.Fallo as fallo:
                if all(cambios.esta(proyecto.ruta, commit) for commit in (rama.base, rama.punta)):
                    aviso = t("No se pudo preguntar a git: {fallo}.", fallo=fallo)
                else:
                    aviso = t("Git ya no tiene los commits de este agente: sus cambios no se pueden enseñar.")
        numero = lambda cuenta: int(cuenta) if cuenta.isdigit() else None  # noqa: E731 · «-» en los binarios
        return {
            "rama": rama.nombre,
            "base": None if aviso else rama.base,
            "punta": None if aviso else rama.punta,
            "commits": total,
            "posteriores": rama.posteriores,
            "sin_commit": None if rama.sin_commit is None else len(rama.sin_commit),
            "ficheros": [
                {"ruta": ruta, "nombre": cambios.nombre(ruta, antes), "antes": antes, "mas": numero(mas), "menos": numero(menos)}
                for mas, menos, ruta, antes in de_git
            ],
            "aviso": aviso or (rama.ilegible and t("Estos commits pueden no ser los que apuntó su informe. {error}", error=rama.ilegible)),
        }

    def cambios_de_fichero(self, nombre, ruta, base, punta, identificador=None, fichero=None):
        """Las líneas de uno de esos ficheros. A git solo van la ruta y los commits que salen de `cambios`: los que
        llegan de fuera se comparan con ellos."""
        proyecto = self._buscar(nombre)
        todos = self._leer_cambios(proyecto, self._que_comparar(proyecto, identificador, fichero))
        if not todos["punta"] or (todos["base"], todos["punta"]) != (base, punta):
            raise Fallo(409, t("La rama del agente ha cambiado: vuelve a abrir sus cambios."))
        de_este = next((uno for uno in todos["ficheros"] if uno["ruta"] == ruta), None)
        if de_este is None:
            raise Fallo(404, t("El agente no cambió ese fichero."))
        try:
            cambio = cambios.de_fichero(proyecto.ruta, todos["base"], todos["punta"], ruta, de_este["antes"])
        except cambios.Fallo as fallo:
            raise Fallo(500, t("No se pudo preguntar a git: {fallo}.", fallo=fallo)) from fallo
        return {
            "trozos": [{"cabecera": cabecera, "lineas": lineas} for cabecera, lineas in cambio.trozos],
            "notas": cambio.notas,
            "recortado": cambio.recortado,
        }

    def _que_comparar(self, proyecto, identificador, fichero):
        """La `informe.Rama` con los dos commits: los que apuntó su informe, para que digan lo mismo; mientras trabaja y
        no hay uno conservado, los de su sesión de ahora. También si el de la bóveda no se puede leer, y se apunta en
        `ilegible`: no se sabe cuáles tiene. `NotaIlegible` si solo podían salir de un informe que no se lee."""
        agente, de_su_sesion, ilegible, sin_borrador = None, False, None, None
        if fichero is not None:
            texto = informe.leer_guardado(self._con_ficha(proyecto.nombre).notas, fichero)
            if texto is None:
                raise Fallo(404, t("No hay ningún informe con ese nombre en este proyecto."))
        else:
            try:
                try:
                    agente = self._agente(proyecto, identificador)
                except Fallo as no_sale:
                    texto = self._texto_sin_agente(proyecto, identificador, no_sale)[0]
                else:
                    if not agente["auto"]:
                        raise Fallo(409, t("Solo tienen informe los agentes que lanza ManAgents."))
                    de_su_sesion = agente["estado"] == "trabajando"
                    if de_su_sesion:  # sin componerlo: se pregunta cada poco
                        apunte, _ = informe.lo_apuntado(self.configuracion.datos, agente["id"])
                        definitivo = self._ruta_del_informe(proyecto, agente, apunte)
                        texto = boveda.leer(definitivo) if definitivo else ""
                    else:
                        texto = self._su_informe(proyecto, agente)[0]  # rehace el borrador si su sesión siguió
            except boveda.NotaIlegible as error:
                texto, ilegible, de_su_sesion = "", error, True
            if de_su_sesion and not informe.conservado(texto):
                try:
                    texto = boveda.leer(informe.borrador(self.configuracion.datos, identificador))
                except boveda.NotaIlegible as error:  # solo hace falta si no salen de su sesión
                    texto, sin_borrador = "", error
        cabecera = boveda.leer_cabecera(texto)[0]
        apuntados = informe.commits_de(cabecera)
        if agente is None and not apuntados and not ilegible:  # de un informe de antes: quizá su agente siga en la lista
            agente = self._si_esta(proyecto, cabecera.get("agente"))
            agente = agente if agente and agente["auto"] else None
        rama = informe.Rama(cabecera.get("rama") or None)
        transcripcion = self._transcripcion(agente) if agente else None
        if transcripcion is not None:
            rama = self._hechos_de_git(proyecto, agente, transcripcion)[0]
        if apuntados and (informe.conservado(texto) or not de_su_sesion or not rama.punta) and apuntados != (rama.base, rama.punta):
            despues = 0
            if rama.existe:
                try:
                    despues = cambios.commits(proyecto.ruta, apuntados[1], f"refs/heads/{rama.nombre}")
                except cambios.Fallo:
                    pass  # tampoco se podrán enseñar: lo dice `cambios`
            rama = replace(rama, base=apuntados[0], punta=apuntados[1], posteriores=despues)
        if not rama.punta and (ilegible or sin_borrador):
            raise ilegible or sin_borrador
        return replace(rama, ilegible=str(ilegible) if ilegible else None)

    def informe_guardado(self, nombre, fichero, registro=False):
        proyecto = self._con_ficha(nombre)
        if registro:
            texto = informe.leer_registro(proyecto.notas, fichero)
            if texto is None:
                raise Fallo(404, t("Ese informe no tiene registro conservado."))
            return {"registro": texto}
        texto = informe.leer_guardado(proyecto.notas, fichero)
        if texto is None:
            raise Fallo(404, t("No hay ningún informe con ese nombre en este proyecto."))
        return {
            "informe": informe.sin_cabecera(texto),
            "estado": "conservado" if informe.conservado(texto) else "guardado",
            "guardado": f"{informe.CARPETA}/{fichero}",
        }

    def registro_de_agente(self, nombre, identificador, agente=None):
        agente = agente or self._agente(self._buscar(nombre), identificador, reciente=True)  # con la ventana abierta se pide sin parar
        if agente.get("ilegible"):
            raise Fallo(500, agente["ilegible"])
        if not agente["sesion"]:
            return {"registro": ""}
        try:
            herramienta = self._de_agentes(agente["herramienta"])
            return {"registro": herramienta.registro_de_agente(self.configuracion, agente["sesion"])}
        except FalloDeHerramienta as fallo:
            raise Fallo(500, t("No se pudo leer lo que hizo la sesión: {fallo}", fallo=fallo)) from fallo


def _traducir_pagina(contenido):
    """`index.html` con sus `{{textos}}` en el idioma de ahora: así no se ve primero en otro."""

    def traducido(hueco):
        texto = hueco[1].decode()
        return html.escape(idioma.actual() if texto == "idioma" else t(texto)).encode()

    return _HUECO_DE_PAGINA.sub(traducido, contenido)


def _textos():
    """El catálogo del idioma de ahora y lo que hace falta para usarlo, para la página y para la aplicación."""
    ahora = idioma.actual()
    return {
        "IDIOMA": ahora,
        "REGION": idioma.IDIOMAS[ahora].region,
        "IDIOMAS": {codigo: uno.nombre for codigo, uno in idioma.IDIOMAS.items()},
        "TEXTOS": idioma.catalogo(ahora),
        "CAMPOS_DE_BITACORA": {campo: idioma.en_todos(campo) for campo in CAMPOS_DE_BITACORA},
        "ENCARGOS": idioma.en_todos("Encargo:"),  # cómo empieza un encargo en un registro de cualquier idioma
    }


def _textos_de_la_pagina():
    """El módulo que importa `idioma.js`. Va sin llave, como los demás ficheros: solo lleva textos del repo."""
    return "".join(
        f"export const {nombre} = {json.dumps(valor, ensure_ascii=False)};\n" for nombre, valor in _textos().items()
    ).encode()


def _campo(datos, clave, tipo):
    valor = datos.get(clave)
    if not isinstance(valor, tipo) or isinstance(valor, bool) != (tipo is bool) or valor == "":
        raise Fallo(400, t("Falta «{clave}» o no tiene el tipo esperado.", clave=clave))
    return valor


def _texto(datos, clave):
    """Un texto que puede ir vacío."""
    return "" if datos.get(clave) == "" else _campo(datos, clave, str)


class Manejador(BaseHTTPRequestHandler):
    server_version = "ManAgents"

    def do_GET(self):
        self._atender("GET")

    def do_POST(self):
        self._atender("POST")

    def log_message(self, formato, *argumentos):
        pass

    def handle(self):
        """La página puede cortar la conexión cuando quiera: al recargar, al cerrar la pestaña o si
        el navegador abandona una petición que aún espera. Entonces leer o escribir en ella falla y
        no hay a quién contestar, y no es un fallo de ManAgents: no se cuenta en su terminal.

        Lo que falla dentro del panel no llega hasta aquí (`_atender` lo recoge y responde 500), así
        que un corte de conexión a esta altura es siempre el de la página.
        """
        try:
            super().handle()
        except ConnectionError:
            self.close_connection = True

    def _atender(self, metodo):
        if self.headers.get("Host") not in self.server.hosts:
            return self._json(403, {"error": t("Host no permitido.")})
        origen = self.headers.get("Origin")
        if origen is not None and origen not in self.server.origenes:
            return self._json(403, {"error": t("Origen no permitido.")})

        partes = urlsplit(self.path)
        if not partes.path.startswith("/api/"):
            return self._estatico(partes.path) if metodo == "GET" else self._json(405, {"error": t("Solo GET.")})

        recibido = self.headers.get("X-ManAgents-Token", "").encode("latin-1", "replace")
        if not hmac.compare_digest(recibido, self.server.token.encode()):
            return self._json(403, {"error": t("Falta el token de este arranque.")})
        self._recordar_tamano_del_hueco()
        if metodo == "GET" and partes.path == "/api/terminales/flujo":
            return self._flujo()
        # Solo se recoge lo que falla al preparar la respuesta; si al enviarla la página ya no
        # está, eso no es un fallo del panel y lo trata `handle`.
        try:
            estado, datos = 200, self._api(metodo, partes)
        except Fallo as fallo:
            estado, datos = fallo.estado, {"error": fallo.mensaje}
        except boveda.NotaIlegible as error:
            estado, datos = 500, {"error": str(error)}
        except Exception:
            traceback.print_exc()
            estado, datos = 500, {"error": t("Error interno de ManAgents. El detalle está en su terminal.")}
        self._json(estado, datos)

    def _recordar_tamano_del_hueco(self):
        """La página dice cuánto mide el hueco de su terminal (`filas,columnas`) en cada petición.

        Así la sesión que se abra nace con ese tamaño. Un valor roto se ignora: no es un fallo.
        """
        try:
            filas, columnas = (int(parte) for parte in self.headers.get("X-ManAgents-Tamano", "").split(","))
        except ValueError:
            return
        self.server.panel.abiertas.recordar_tamano(filas, columnas)

    def _api(self, metodo, partes):
        panel = self.server.panel
        if metodo == "GET":
            if partes.path == "/api/proyectos":
                return panel.proyectos()
            if partes.path == "/api/cuota":
                return panel.cuotas()
            if partes.path == "/api/coste":
                return panel.costes()
            if partes.path == "/api/avisos":
                return panel.ver_avisos()
            if partes.path == "/api/textos":
                return {nombre.lower(): valor for nombre, valor in _textos().items()}
            consulta = {clave: valores[0] for clave, valores in parse_qs(partes.query).items()}
            if partes.path == "/api/proyecto":
                return panel.proyecto(_campo(consulta, "nombre", str))
            if partes.path == "/api/archivadas":
                return panel.archivadas(_campo(consulta, "nombre", str))
            if partes.path == "/api/baja":
                return panel.revisar_baja(_campo(consulta, "nombre", str))
            if partes.path == "/api/reglas":
                return panel.revisar_reglas(_campo(consulta, "nombre", str))
            if partes.path == "/api/servicios":
                return panel.servicios(_campo(consulta, "nombre", str))
            if partes.path == "/api/registro":
                return panel.registro(_campo(consulta, "nombre", str), _campo(consulta, "servicio", str))
            if partes.path == "/api/agentes":
                return panel.agentes(_campo(consulta, "nombre", str), parcial=consulta.get("parcial") == "1", reciente=True)
            if partes.path == "/api/agente":
                return panel.registro_de_agente(_campo(consulta, "nombre", str), _campo(consulta, "id", str))
            if partes.path == "/api/informe":
                if "fichero" in consulta:
                    return panel.informe_guardado(
                        _campo(consulta, "nombre", str), _campo(consulta, "fichero", str), registro=consulta.get("registro") == "1"
                    )
                return panel.informe_de_agente(_campo(consulta, "nombre", str), _campo(consulta, "id", str))
            if partes.path == "/api/cambios":
                nombre = _campo(consulta, "nombre", str)
                de_quien = {"fichero": _campo(consulta, "fichero", str)} if "fichero" in consulta else {"identificador": _campo(consulta, "id", str)}
                if "ruta" not in consulta:
                    return panel.cambios(nombre, **de_quien)
                ruta, base, punta = (_campo(consulta, clave, str) for clave in ("ruta", "base", "punta"))
                return panel.cambios_de_fichero(nombre, ruta, base, punta, **de_quien)
            raise Fallo(404, t("No existe."))

        datos = self._cuerpo()
        if partes.path == "/api/terminal":
            return self._terminal(panel, datos)
        if partes.path == "/api/idioma":
            return panel.elegir_idioma(_campo(datos, "idioma", str))
        if partes.path == "/api/avisos":
            return panel.poner_avisos(_campo(datos, "activos", bool))
        if partes.path == "/api/mirando":
            # `terminal` es null cuando no mira ninguna; que falte es un error.
            terminal = None if "terminal" in datos and datos["terminal"] is None else _campo(datos, "terminal", str)
            return panel.mirar(_campo(datos, "quien", str), terminal)
        proyecto = _campo(datos, "proyecto", str)
        if partes.path == "/api/tarea":
            return panel.marcar_tarea(
                proyecto, _campo(datos, "linea", int), _campo(datos, "texto", str), _campo(datos, "hecha", bool)
            )
        if partes.path == "/api/archivar":
            return panel.archivar(proyecto)
        if partes.path == "/api/borrar":
            return panel.borrar_sesion(proyecto, _campo(datos, "sesion", str))
        if partes.path == "/api/sesion":
            reanudar = _campo(datos, "reanudar", str) if "reanudar" in datos else None
            herramienta = _campo(datos, "herramienta", str) if "herramienta" in datos else None
            return panel.abrir_sesion(
                proyecto, reanudar, fuera=datos.get("fuera") is True, herramienta=herramienta,
                continuar=datos.get("continuar") is True,
            )
        if partes.path == "/api/proyecto":
            tarea = _campo(datos, "tarea", str) if datos.get("tarea") else ""
            return panel.crear_proyecto(proyecto, _campo(datos, "resumen", str), tarea)
        if partes.path == "/api/baja":
            return panel.borrar_proyecto(proyecto, _campo(datos, "confirmacion", str))
        if partes.path == "/api/reglas":
            return panel.activar_reglas(proyecto)
        if partes.path == "/api/regla":
            return panel.encender_regla(proyecto, _campo(datos, "regla", str))
        if partes.path == "/api/definir":
            return panel.definir_proyecto(proyecto)
        if partes.path == "/api/notas":
            return panel.abrir_notas(proyecto)
        if partes.path == "/api/ficha":
            return panel.crear_ficha(proyecto, fuera=datos.get("fuera") is True)
        if partes.path == "/api/servicio":
            return panel.actuar(proyecto, _campo(datos, "servicio", str), _campo(datos, "accion", str))
        if partes.path == "/api/agente":
            if _campo(datos, "accion", str) == "lanzar":
                modelo = _campo(datos, "modelo", str) if datos.get("modelo") is not None else None
                herramienta = _campo(datos, "herramienta", str) if datos.get("herramienta") is not None else None
                return panel.lanzar_agente(
                    proyecto, _campo(datos, "linea", int), _campo(datos, "texto", str), modelo=modelo, herramienta=herramienta
                )
            texto = _texto(datos, "nombre") if datos["accion"] == "nombrar" else ""
            return panel.actuar_sobre_agente(
                proyecto, _campo(datos, "id", str), datos["accion"], datos.get("commit"), fuera=datos.get("fuera") is True, texto=texto
            )
        raise Fallo(404, t("No existe."))

    @staticmethod
    def _terminal(panel, datos):
        """Teclas, tamaño o cierre de una terminal abierta. El identificador lo emitió el servidor."""
        identificador = _campo(datos, "id", str)
        accion = datos.get("accion")
        if accion == "teclas":
            return panel.teclear(identificador, _campo(datos, "datos", str))
        if accion == "tamano":
            filas, columnas = _campo(datos, "filas", int), _campo(datos, "columnas", int)
            if not (FILAS[0] <= filas <= FILAS[1] and COLUMNAS[0] <= columnas <= COLUMNAS[1]):
                raise Fallo(400, t("Ese tamaño no es el de una terminal."))
            return panel.redimensionar(identificador, filas, columnas)
        if accion == "cerrar":
            return panel.cerrar_terminal(identificador)
        if accion == "nombre":
            return panel.nombrar_terminal(identificador, _texto(datos, "nombre"))
        raise Fallo(400, t("La acción debe ser «teclas», «tamano», «nombre» o «cerrar»."))

    def _flujo(self):
        """Flujo que no se cierra: una línea JSON por suceso de las terminales abiertas.

        Empieza con la foto de lo que hay. Si la página se va o deja de leer, la escritura falla
        y se la retira; el latido hace que eso se note aunque no pase nada en las terminales.
        Si se atrasa demasiado, las terminales le cortan y aquí se cierra: la página vuelve a
        pedir el flujo y recibe una foto nueva.
        """
        abiertas = self.server.panel.abiertas
        self.close_connection = True
        self.connection.settimeout(ESPERA_DE_ENVIO)
        cola = abiertas.suscribir()
        try:
            self.send_response(200)
            self._cabeceras("application/x-ndjson; charset=utf-8")
            self.send_header("Connection", "close")
            self.end_headers()
            while True:
                try:
                    suceso = cola.get(timeout=LATIDO)
                except queue.Empty:
                    suceso = {"t": "latido"}
                if suceso["t"] == "corte":
                    break
                self.wfile.write(json.dumps(suceso, ensure_ascii=False).encode() + b"\n")
        except OSError:
            pass
        finally:
            abiertas.desuscribir(cola)

    def _cuerpo(self):
        try:
            longitud = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise Fallo(400, t("Content-Length no válido.")) from None
        if not 0 < longitud <= CUERPO_MAXIMO:
            raise Fallo(400, t("El cuerpo falta o es demasiado grande."))
        try:
            crudo = self.rfile.read(longitud)
        except ConnectionError:
            # La página se fue a medias: la respuesta no le llegará, y `handle` no se queja.
            raise Fallo(400, t("La conexión se cortó antes de que llegara el cuerpo.")) from None
        try:
            datos = json.loads(crudo)
        except ValueError:
            raise Fallo(400, t("El cuerpo no es JSON.")) from None
        if not isinstance(datos, dict):
            raise Fallo(400, t("El cuerpo debe ser un objeto JSON."))
        return datos

    def _estatico(self, ruta):
        if ruta == "/textos.js":
            return self._responder(200, TIPOS[".js"], _textos_de_la_pagina())
        if ruta not in ESTATICOS:
            return self._json(404, {"error": t("No existe.")})
        fichero, tipo = ESTATICOS[ruta]
        contenido = fichero.read_bytes()
        self._responder(200, tipo, _traducir_pagina(contenido) if fichero.suffix == ".html" else contenido)

    def _json(self, estado, datos):
        self._responder(estado, "application/json; charset=utf-8", json.dumps(datos, ensure_ascii=False).encode())

    def _responder(self, estado, tipo, contenido):
        self.send_response(estado)
        self._cabeceras(tipo)
        self.send_header("Content-Length", str(len(contenido)))
        self.end_headers()
        self.wfile.write(contenido)

    def _cabeceras(self, tipo):
        self.send_header("Content-Type", tipo)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", POLITICA)


def crear_servidor(panel, token, puerto=0):
    servidor = ThreadingHTTPServer(("127.0.0.1", puerto), Manejador)
    servidor.daemon_threads = True
    puerto = servidor.server_address[1]
    servidor.panel = panel
    servidor.token = token
    servidor.hosts = {f"127.0.0.1:{puerto}", f"localhost:{puerto}"}
    servidor.origenes = {f"http://{host}" for host in servidor.hosts}
    return servidor


def main(argumentos=None):
    idioma.poner(idioma.del_sistema())
    argumentos = sys.argv[1:] if argumentos is None else argumentos
    if argumentos[:1] == ["reglas"]:
        try:
            configuracion = config.cargar()
        except config.ConfiguracionInvalida as error:
            sys.exit(f"managents: {error}")
        idioma.poner(idioma.recordado(configuracion.datos) or idioma.actual())
        sys.exit(reglas.main(argumentos[1:], configuracion))
    analizador = argparse.ArgumentParser(prog="managents", description=t("Panel local para gestionar proyectos."))
    analizador.add_argument("--puerto", "--port", type=int, default=0, help=t("puerto en 127.0.0.1 (por defecto, uno libre)"))
    analizador.add_argument("--no-abrir", "--no-open", action="store_true", help=t("no abrir el navegador"))
    analizador.add_argument(
        "--demo", action="store_true", help=t("probarlo con proyectos inventados, en una carpeta que se borra al salir")
    )
    analizador.add_argument(
        "--escritorio", "--desktop", action="store_true", help=t("lo arranca la aplicación de escritorio: no abre el navegador")
    )
    analizador.add_argument(
        "--encuentro", "--rendezvous", type=Path, metavar="FICHERO",
        help=t("fichero donde apuntar el puerto y la llave para la aplicación de escritorio")
    )
    opciones = analizador.parse_args(argumentos)
    lanzador.quitar_marcas()  # antes de lanzar nada

    if opciones.escritorio:
        # La aplicación lo para con un `kill`: que cierre las sesiones igual que con Ctrl+C.
        signal.signal(signal.SIGTERM, signal.default_int_handler)

    if opciones.demo:
        # Cerrar la ventana de la terminal o un `kill` también tienen que limpiar, como Ctrl+C.
        for senal in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(senal, signal.default_int_handler)
        with tempfile.TemporaryDirectory(prefix="managents-demo-", ignore_cleanup_errors=True) as raiz:
            configuracion, claude = demo.preparar(raiz, datetime.now().astimezone())
            print(t("Demostración: los proyectos, las sesiones y los costes son inventados."))
            _servir(opciones, configuracion, claude, [], al_salir=lambda panel: panel.parar_servicios())
        return

    try:
        configuracion = config.cargar()
    except config.ConfiguracionInvalida as error:
        sys.exit(f"managents: {error}")
    idioma.poner(idioma.recordado(configuracion.datos) or idioma.actual())
    reglas.refrescar(configuracion)
    detectadas, avisos = detectar.detectar(configuracion)
    for aviso in avisos:
        print(f"managents: {aviso}", file=sys.stderr)
    opciones.encuentro = opciones.encuentro or encuentro.ruta()
    _servir(opciones, configuracion, detectar.claude(), detectadas)


def _publicar(opciones, puerto, token):
    """Se apunta para la aplicación de escritorio. La demostración, solo si se le dice dónde: no es la de nadie."""
    if not opciones.encuentro:
        return None
    datos = {
        "puerto": puerto, "llave": token, "pid": os.getpid(), "escritorio": opciones.escritorio,
        "contrato": encuentro.CONTRATO,
    }
    try:
        return encuentro.publicar(opciones.encuentro, datos)
    except OSError as error:
        print(t("managents: la aplicación de escritorio no podrá encontrarlo: {error}", error=error), file=sys.stderr)
        return None


def _servir(opciones, configuracion, claude, detectadas, al_salir=None):
    token = secrets.token_urlsafe(32)
    if configuracion.editor is None:
        configuracion.editor = editor.detectar()
    panel = Panel(configuracion, claude=claude, detectadas=detectadas)
    servidor = crear_servidor(panel, token, opciones.puerto)
    retirar = _publicar(opciones, servidor.server_address[1], token)
    if opciones.escritorio and not retirar:
        # Otro se ha apuntado antes: la aplicación usará ese, y este se quedaría en marcha sin que nadie lo viera.
        servidor.server_close()
        sys.exit(t("managents: ya hay uno en marcha para la aplicación de escritorio."))
    panel.volcar_todo()
    panel.precalentar()
    if not opciones.demo:  # los agentes y las sesiones de la demostración son inventados
        panel.empezar_a_avisar(avisos.Escritorio.del_sistema())
    panel.fusiones.arrancar()  # las que quedaron a medias; después, para que su final se avise
    direccion = f"http://127.0.0.1:{servidor.server_address[1]}/#t={token}"
    if opciones.escritorio:  # lo que se imprime acaba en un fichero de registro: la llave, solo en el que lee la aplicación
        print(t("ManAgents en marcha, para la aplicación de escritorio."), flush=True)
    else:
        print(t("ManAgents en marcha. Ábrelo con este enlace (vale hasta que lo pares con Ctrl+C):\n\n  {direccion}\n", direccion=direccion), flush=True)
    if not (opciones.no_abrir or opciones.escritorio):
        webbrowser.open(direccion)
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        print(t("\nManAgents parado."))
    finally:
        if retirar:
            retirar()
        panel.parar()
        if al_salir:
            al_salir(panel)
        servidor.server_close()
