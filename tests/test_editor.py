import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from managents import editor

NOTA = Path("/tmp/Mis notas/Año & más #1/Ficha.md")


class ElBoton(unittest.TestCase):
    def test_un_enlace_lleva_la_ruta_codificada(self):
        self.assertEqual(
            editor.boton("vscode://file{ruta}", NOTA),
            {"texto": "Abrir las notas", "enlace": "vscode://file/tmp/Mis%20notas/A%C3%B1o%20%26%20m%C3%A1s%20%231/Ficha.md"},
        )

    def test_obsidian_conserva_su_nombre(self):
        self.assertEqual(
            editor.boton(editor.OBSIDIAN, Path("/n/Ficha.md")),
            {"texto": "Abrir en Obsidian", "enlace": "obsidian://open?path=/n/Ficha.md"},
        )

    def test_una_orden_no_lleva_enlace(self):
        self.assertEqual(editor.boton(["kate", "{ruta}"], NOTA), {"texto": "Abrir las notas", "enlace": None})

    def test_sin_editor_no_hay_boton(self):
        self.assertIsNone(editor.boton(None, NOTA))


class LaClave(unittest.TestCase):
    def test_lo_que_no_vale_dice_por_que(self):
        for crudo, motivo in (
            ("vscode://file", "{ruta}"),
            (["kate"], "{ruta}"),
            (["{ruta}"], "{ruta}"),
            ("kate {ruta}", "lista"),
            ("", "lista"),
            ([], "lista"),
            ([1, "{ruta}"], "lista"),
            (["", "{ruta}"], "lista"),
            (7, "lista"),
            ("JavaScript:alert('{ruta}')", "javascript"),
            ("file://{ruta}", "file"),
        ):
            with self.subTest(crudo), self.assertRaisesRegex(editor.Invalido, re.escape(motivo)):
                editor.definir(crudo)

    def test_lo_que_vale_queda_igual(self):
        for crudo in (None, editor.OBSIDIAN, "https://notas.example/{ruta}", ["code", "/notas", "{ruta}"]):
            with self.subTest(crudo):
                self.assertEqual(editor.definir(crudo), crudo)


class Detectar(unittest.TestCase):
    def con(self, salida, codigo=0):
        return editor.detectar(lambda orden, **mas: subprocess.CompletedProcess(orden, codigo, salida, ""))

    def test_obsidian_solo_si_el_sistema_sabe_abrir_sus_enlaces(self):
        self.assertEqual(self.con("obsidian.desktop\n"), editor.OBSIDIAN)
        self.assertIsNone(self.con("\n"))
        self.assertIsNone(self.con("", 4))

    def test_sin_xdg_mime_o_si_no_contesta_no_hay_editor(self):
        for error in (FileNotFoundError(), subprocess.TimeoutExpired("xdg-mime", 5)):
            with self.subTest(error):
                self.assertIsNone(editor.detectar(mock.Mock(side_effect=error)))

    def test_si_contesta_algo_que_no_se_puede_leer_no_hay_editor(self):
        self.assertIsNone(editor.detectar(lambda orden, **mas: subprocess.run(["printf", r"\377.desktop"], **mas)))


class Abrir(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.nota = Path(tmp.name) / "Año & más #1" / "Ficha.md"
        self.nota.parent.mkdir()
        self.salida = Path(tmp.name) / "salida"

    def test_la_orden_recibe_la_ruta_tal_cual(self):
        editor.abrir(["sh", "-c", 'printf "%s|%s" "$1" "$2" > "$3"', "x", "{ruta}", "{otra}", str(self.salida)], self.nota)
        self.assertEqual(self.salida.read_text(encoding="utf-8"), f"{self.nota}|{{otra}}")

    def test_si_no_arranca_se_dice(self):
        with self.assertRaisesRegex(editor.NoSeAbre, "no-existe-este-editor"):
            editor.abrir(["no-existe-este-editor", "{ruta}"], self.nota)

    def test_si_falla_nada_mas_abrirlo_se_dice(self):
        with self.assertRaisesRegex(editor.NoSeAbre, "«sh» acabó con el código 3"):
            editor.abrir(["sh", "-c", "exit 3", "x", "{ruta}"], self.nota)

    def test_el_que_se_queda_abierto_no_se_espera_y_se_recoge_al_acabar(self):
        esperas = []

        class Abierto:
            def wait(self, timeout=None):
                esperas.append(timeout)
                if timeout is not None:
                    raise subprocess.TimeoutExpired("kate", timeout)

        with mock.patch("managents.editor.threading.Thread") as hilo:
            editor.abrir(["kate", "{ruta}"], self.nota, lanzar=lambda *orden, **mas: Abierto(), espera=0.5)
        self.assertEqual(esperas, [0.5])
        hilo.call_args.kwargs["target"]()
        self.assertEqual(esperas, [0.5, None])
