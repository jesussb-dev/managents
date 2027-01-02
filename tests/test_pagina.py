"""Lo de la página que se puede probar sin navegador: partir los textos que luego se pintan y qué se pregunta con un registro abierto."""

import json
import shutil
import subprocess
import unittest
from pathlib import Path

from managents import agentes, idioma

WEB = Path(idioma.__file__).with_name("web")
MD = WEB / "md.js"
DE_MENTIRA = Path(__file__).with_name("pagina_de_mentira.mjs")


@unittest.skipUnless(shutil.which("node"), "hace falta node")
class ConNode(unittest.TestCase):
    def llamar(self, funcion, *argumentos):
        guion = "const m = await import(process.argv[1]); console.log(JSON.stringify(m[process.argv[2]](...JSON.parse(process.argv[3]))));"
        resultado = subprocess.run(
            [shutil.which("node"), "--input-type=module", "-e", guion, MD.as_uri(), funcion, json.dumps(argumentos)],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        return json.loads(resultado.stdout)


class ElTituloDeUnaTarea(ConNode):
    def comprobar(self, texto, titulo, detalle):
        with self.subTest(texto):
            self.assertEqual(self.llamar("separarTitulo", texto), [titulo, detalle])

    def test_acaba_donde_empieza_el_detalle(self):
        self.comprobar("Visto el borrado con el real: parado el servicio, va", "Visto el borrado con el real", "parado el servicio, va")
        self.comprobar("Descripción en inglés; PR `#20`, fusionada", "Descripción en inglés", "PR `#20`, fusionada")
        self.comprobar("Ver la letra a 15 px (el usuario)", "Ver la letra a 15 px", "(el usuario)")
        self.comprobar("Cambiar la cabecera. Después, probarla", "Cambiar la cabecera", "Después, probarla")

    def test_un_parentesis_a_media_frase_sigue_en_el_titulo(self):
        self.comprobar("Grabado el panel (`--demo`) con vídeo: 3 min", "Grabado el panel (`--demo`) con vídeo", "3 min")
        self.comprobar("Cambiar la cabecera (la (vieja) de antes); PR", "Cambiar la cabecera", "(la (vieja) de antes); PR")

    def test_no_se_corta_dentro_de_codigo_comillas_o_parentesis(self):
        self.comprobar("Quitar de la lista `a: b; c` y «esto: aquello» ya", "Quitar de la lista `a: b; c` y «esto: aquello» ya", "")
        self.comprobar("Leer con calma **lo de aquí: todo** entero", "Leer con calma **lo de aquí: todo** entero", "")

    def test_ni_tras_una_palabra_suelta_ni_en_una_abreviatura(self):
        self.comprobar("Informe: un `git grep` sin nada ya no engaña", "Informe: un `git grep` sin nada ya no engaña", "")
        self.comprobar("Probar en otro sitio, p. ej. en un portátil", "Probar en otro sitio, p. ej. en un portátil", "")


class ElMarkdown(ConNode):
    def listas(self, texto):
        """Los elementos de sus listas, como «nivel número texto»; igual que en las pruebas de `escritorio/src/md.rs`."""
        guion = """
globalThis.Node = class { constructor() { this.hijos = []; this.className = ''; this.atributos = {}; }
  append(...h) { this.hijos.push(...h); } setAttribute(k, v) { this.atributos[k] = v; }
  get childNodes() { return this.hijos; } get textContent() { return this.hijos.map((h) => h.textContent ?? h).join(''); } };
const nodo = (etiqueta) => Object.assign(new Node(), { etiqueta });
globalThis.document = { createElement: nodo, createDocumentFragment: nodo, createTextNode: (t) => t };
const { markdown } = await import(process.argv[1]);
const items = (n) => (n.etiqueta === 'li' ? [n] : (n.hijos ?? []).flatMap(items));
console.log(JSON.stringify(items(markdown(process.argv[2])).map((li) => {
  const numero = li.atributos['data-numero'];
  return `${li.className.replace('nivel-', '') || 0} ${numero === undefined ? '-' : `${numero}.`} ${li.textContent}`;
})));"""
        resultado = subprocess.run(
            [shutil.which("node"), "--input-type=module", "-e", guion, MD.as_uri(), texto], capture_output=True, text=True, timeout=30
        )
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        return json.loads(resultado.stdout)

    def test_el_nivel_de_una_lista_no_depende_de_como_se_sangre(self):
        for sangria in ("  ", "    ", "\t"):
            with self.subTest(sangria):
                texto = "- a\n>- b\n>>- c\n>>>- d\n>- [ ] e\n>  sigue\n- [x] f".replace(">", sangria)
                self.assertEqual(self.listas(texto), ["0 - a", "1 - b", "2 - c", "3 - d", "1 - [ ] e sigue", "0 - [x] f"])
        # Lo que sigue a un texto sin sangría empieza de nuevo; tras una línea en blanco, no.
        self.assertEqual(self.listas("- a\n\n  - b\n\n    texto\n\n  - c\n\nFin\n\n  - d"), ["0 - a", "1 - b", "1 - c", "0 - d"])
        self.assertEqual(self.listas("".join("  " * n + "- x\n" for n in range(8)))[7], "5 - x")

    def test_cada_lista_anidada_lleva_su_cuenta(self):
        texto = "1. a\n   - b\n   - c\n2. d\n   1. e\n   2. f\n\n3. g\n- h\n  7. i\n  7. j"
        self.assertEqual(self.listas(texto), [
            "0 1. a", "1 - b", "1 - c", "0 2. d", "1 1. e", "1 2. f", "0 3. g", "0 - h", "1 7. i", "1 8. j"])

    def test_las_sublistas_de_una_entrada_de_la_bitacora_van_aparte(self):
        def elementos(texto):
            leidos = self.llamar("elementosDeLista", texto)
            return leidos and [(e["texto"], e["debajo"]) for e in leidos]

        self.assertEqual(elementos("- Hecho: x\n  y\n- Pendiente: z"), [("Hecho: x y", ""), ("Pendiente: z", "")])
        self.assertEqual(elementos("- Hecho:\n\t- a\n\t  sigue\n\n\t\t1. b\n - Pendiente: z"),
                         [("Hecho:", "\t- a\n\t  sigue\n\t\t1. b\n"), ("Pendiente: z", "")])
        self.assertIsNone(elementos("- a\nsuelto"))

    def test_nombrar_un_comentario_no_esconde_nada(self):
        """Un informe con `<!--` en una afirmación y `-->` en otra enseñaba las dos sin lo de en medio."""
        guion = """
globalThis.Node = class { constructor() { this.hijos = []; } append(...h) { this.hijos.push(...h); } setAttribute() {}
  get childNodes() { return this.hijos; } get textContent() { return this.hijos.map((h) => h.textContent ?? h).join(' '); } };
globalThis.document = { createElement: () => new Node(), createDocumentFragment: () => new Node(), createTextNode: (t) => t };
const { markdown } = await import(process.argv[1]);
console.log(markdown(process.argv[2]).textContent);"""
        texto = "- Usa `<!--`\n- ✗ No pasa\n\nNi `-->`"
        resultado = subprocess.run(
            [shutil.which("node"), "--input-type=module", "-e", guion, MD.as_uri(), texto], capture_output=True, text=True, timeout=30
        )
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertEqual(resultado.stdout.split(), ["Usa", "<!--", "✗", "No", "pasa", "Ni", "-->"])


class LasEntradasDeUnRegistro(ConNode):
    def entradas(self, texto):
        return [tuple(e.get(c, "") for c in ("clase", "hora", "nombre", "texto")) for e in self.llamar("entradasDeRegistro", texto, idioma.en_todos("Encargo:"))]

    def test_reconoce_lo_que_escribe_agentes(self):
        def linea(tipo, bloque):
            return "\n".join(agentes._lineas({"type": tipo, "message": {"content": [bloque]}, "timestamp": "2026-12-24T10:00:00Z"}))

        texto = "\n".join([
            linea("user", {"type": "text", "text": "Haz la tarea"}),
            linea("assistant", {"type": "text", "text": "Miro esto:\n\n- uno\n- dos"}),
            linea("assistant", {"type": "tool_use", "name": "Bash", "input": {"command": "ls: aquí"}}),
            linea("user", {"type": "tool_result", "is_error": True, "content": "Exit code 1"}),
        ])
        hora = texto[1:9]
        self.assertEqual(self.entradas(texto), [
            ("encargo", hora, "Encargo", "Haz la tarea"),
            ("texto", hora, "", "Miro esto:\n\n- uno\n- dos"),
            ("herramienta", hora, "Bash", "ls: aquí"),
            ("error", hora, "", "Exit code 1"),
        ])

    def test_uno_conservado_en_el_otro_idioma(self):
        self.assertEqual(self.entradas("[10:00:00] Request: do it"), [("encargo", "10:00:00", "Request", "do it")])

    def test_sin_horas_cada_linea_es_una_entrada(self):
        self.assertEqual(self.entradas("Hola\n▸ Read: a.py\n"), [("texto", "", "", "Hola"), ("herramienta", "", "Read", "a.py")])

    def test_uno_recortado_que_empieza_a_media_frase(self):
        self.assertEqual(self.entradas("resto de algo\n[10:00:00] Sigo"), [("texto", "", "", "resto de algo"), ("texto", "10:00:00", "", "Sigo")])


@unittest.skipUnless(shutil.which("node"), "hace falta node")
class ConLaPagina(unittest.TestCase):
    """Con la página entera en un documento de mentira: lo que se comprueba está en `pagina_de_mentira.mjs`."""

    def comprobar(self, prueba):
        orden = [shutil.which("node"), "--no-warnings", str(DE_MENTIRA), str(WEB), prueba]
        resultado = subprocess.run(orden, capture_output=True, text=True, timeout=60)
        self.assertEqual(resultado.returncode, 0, resultado.stderr)


class ElRegistroQueNoContesta(ConLaPagina):
    def test_no_para_la_vigilancia_ni_acumula_consultas(self):
        self.comprobar("colgado no para la vigilancia")

    def test_lo_dice_en_la_ventana_y_se_recupera(self):
        self.comprobar("lo dice y se recupera")

    def test_su_respuesta_tardia_no_se_pinta_en_el_de_otro(self):
        self.comprobar("cerrar y abrir otro")

    def test_cerrar_la_ventana_corta_su_consulta(self):
        self.comprobar("cerrar la corta")

    def test_cambiar_de_proyecto_la_cierra_y_la_corta(self):
        self.comprobar("cambiar de proyecto")


class LosAgentes(ConLaPagina):
    def test_del_parado_se_dice_por_que_paro_solo_si_consta(self):
        self.comprobar("por qué paró un agente")


class LasOrdenesQueNoContestan(ConLaPagina):
    def test_la_de_un_servicio_devuelve_sus_botones_y_no_dice_que_haya_fallado(self):
        self.comprobar("orden a un servicio")

    def test_la_de_un_agente_tambien_y_pregunta_como_esta(self):
        self.comprobar("orden a un agente")

    def test_si_se_cumple_mientras_se_espera_se_vuelve_a_leer_el_proyecto(self):
        self.comprobar("conservar se nota sin respuesta")

    def test_la_que_tarda_lo_que_puede_tardar_no_se_da_por_perdida(self):
        self.comprobar("una orden lenta")

    def test_la_que_falla_dice_el_motivo_del_servidor(self):
        self.comprobar("una orden que falla")

    def test_la_de_lanzar_un_agente_no_ofrece_otro_hasta_saber_si_salio(self):
        self.comprobar("lanzar un agente")

    def test_la_de_volver_a_fusionar_devuelve_los_botones(self):
        self.comprobar("reintentar la fusión")

    def test_la_de_aprobar_lo_dice_en_su_ventana_y_lo_quita_al_saberse(self):
        self.comprobar("aprobar los cambios")

    def test_la_de_marcar_una_tarea_devuelve_la_casilla(self):
        self.comprobar("marcar una tarea")

    def test_si_lo_que_no_llega_es_el_proyecto_lo_dice(self):
        self.comprobar("leer el proyecto")


class LasArchivadasQueNoContestan(ConLaPagina):
    def test_la_ventana_se_cierra_y_lo_dice(self):
        self.comprobar("archivadas sin respuesta")

    def test_lo_que_llega_tarde_ni_cierra_ni_pisa_lo_que_hay(self):
        self.comprobar("archivadas que llegan tarde")

    def test_cerrar_la_ventana_corta_su_consulta(self):
        self.comprobar("cerrar corta las archivadas")
