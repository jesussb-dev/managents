import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from managents import cambios, informe, servicios

AUTOR = {"GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@a", "GIT_COMMITTER_NAME": "a", "GIT_COMMITTER_EMAIL": "a@a"}


class Cambios(unittest.TestCase):
    """Con git de verdad, en un repo desechable."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.raiz = Path(tmp.name)
        self.repo = self.raiz / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")

    def git(self, *argumentos):
        orden = ["git", "-C", str(self.repo), *argumentos]
        return subprocess.run(orden, check=True, capture_output=True, text=True, env={**os.environ, **AUTOR}).stdout.strip()

    def commit(self, **ficheros):
        """Un commit con esos ficheros (`None` lo borra; los bytes, tal cual) y su hash."""
        for nombre, contenido in ficheros.items():
            ruta = self.repo / nombre
            if contenido is None:
                ruta.unlink()
            else:
                ruta.write_bytes(contenido if isinstance(contenido, bytes) else contenido.encode("utf-8"))
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "x")
        return self.git("rev-parse", "HEAD")

    def leer(self, base, punta, ruta, antes=None):
        return cambios.de_fichero(self.repo, base, punta, ruta, antes)

    def test_las_lineas_llevan_su_tipo_y_sus_numeros(self):
        base = self.commit(a="".join(f"{n}\n" for n in range(1, 31)))
        punta = self.commit(a="".join(f"{n}\n" for n in range(1, 31)).replace("\n5\n", "\ncinco\ny medio\n").replace("\n25\n", "\n"))
        cambio = self.leer(base, punta, "a")
        self.assertEqual(len(cambio.trozos), 2)
        self.assertEqual(
            cambio.trozos[0][1],
            [(" ", 2, 2, "2"), (" ", 3, 3, "3"), (" ", 4, 4, "4"), ("-", 5, None, "5"), ("+", None, 5, "cinco"),
             ("+", None, 6, "y medio"), (" ", 6, 7, "6"), (" ", 7, 8, "7"), (" ", 8, 9, "8")],
        )
        self.assertIn(("-", 25, None, "25"), cambio.trozos[1][1])
        self.assertEqual((cambio.notas, cambio.recortado), ([], False))

    def test_una_linea_que_parece_una_cabecera_es_una_linea(self):
        base = self.commit(a="-- hola\n@@ -1 +1 @@\nfin\n")
        punta = self.commit(a="++ adiós\nfin\n")
        ((_, lineas),) = self.leer(base, punta, "a").trozos
        self.assertEqual([(l[0], l[3]) for l in lineas], [("-", "-- hola"), ("-", "@@ -1 +1 @@"), ("+", "++ adiós"), (" ", "fin")])

    def test_sin_salto_al_final(self):
        ((_, lineas),) = self.leer(self.commit(a="uno"), self.commit(a="dos"), "a").trozos
        self.assertEqual([l[0] for l in lineas], ["-", "\\", "+", "\\"])

    def test_lo_invisible_se_ve_y_no_parte_la_linea(self):
        base = self.commit(a="x\n")
        punta = self.commit(a="x\nuno\r\nd\x0co\x1b[31ms\n\u202etres\u2028\tcuatro\n")
        ((_, lineas),) = self.leer(base, punta, "a").trozos
        self.assertEqual([l[3] for l in lineas], ["x", "uno␍", "d␌o␛[31ms", "⟨U+202E⟩tres⟨U+2028⟩\tcuatro"])

    def test_los_nombres_raros_se_encuentran_y_no_son_patrones(self):
        base = self.commit()
        raros = ["canción nueva.txt", "tab\ty\nsalto", "*.txt", ":(top)x", "-rf"]
        punta = self.commit(**{nombre: f"{nombre}!\n" for nombre in raros})
        lista = cambios.ficheros(self.repo, base, punta)
        self.assertEqual(sorted(f[2] for f in lista), sorted(raros))
        for nombre in raros:
            with self.subTest(nombre):
                cambio = self.leer(base, punta, nombre)
                self.assertEqual("\n".join(l[3] for l in cambio.trozos[0][1]), cambios.visible(f"{nombre}!").replace("␊", "\n"))
                self.assertEqual(cambio.notas, ["Fichero nuevo."])
        self.assertEqual(cambios.nombre("b\n", "a"), "a → b␊")

    def test_un_renombrado_ensena_solo_lo_que_cambia(self):
        base = self.commit(viejo="".join(f"{n}\n" for n in range(20)))
        self.git("mv", "viejo", "nuevo")
        with (self.repo / "nuevo").open("a") as fichero:
            fichero.write("más\n")
        punta = self.commit()
        self.assertEqual(cambios.ficheros(self.repo, base, punta), [("1", "0", "nuevo", "viejo")])
        cambio = self.leer(base, punta, "nuevo", "viejo")
        self.assertEqual([l[3] for l in cambio.trozos[0][1] if l[0] != " "], ["más"])
        self.assertEqual(cambio.notas, ["Cambia de nombre."])

    def test_sin_lineas_dice_por_que(self):
        base = self.commit(b=b"x\0y", p="p\n", v="", t="t\n")
        (self.repo / "p").chmod(0o755)
        (self.repo / "enlace").symlink_to("/etc/hostname")
        punta = self.commit(b=b"x\0z", vacio="", v=None, t=None)
        for ruta, notas, trozos in (
            ("b", ["Git lo trata como binario: no hay líneas que enseñar."], 0),
            ("p", ["Cambian sus permisos: 100644 → 100755."], 0),
            ("vacio", ["Fichero nuevo.", "Está vacío."], 0),
            ("v", ["Fichero borrado.", "Está vacío."], 0),
            ("t", ["Fichero borrado."], 1),
            ("enlace", ["Fichero nuevo.", "Es un enlace simbólico: su contenido es adónde apunta."], 1),
            ("no-esta", ["Git no da ninguna línea de este fichero."], 0),
        ):
            with self.subTest(ruta):
                cambio = self.leer(base, punta, ruta)
                self.assertEqual((cambio.notas, len(cambio.trozos)), (notas, trozos))

    def test_lo_que_no_cabe_se_recorta_y_se_dice(self):
        base = self.commit()
        punta = self.commit(
            justo="x\n" * cambios.MAS_LINEAS, largo="x\n" * (cambios.MAS_LINEAS + 1), ancho="x" * (cambios.LARGO_DE_LINEA + 1), enorme="é" * 800_000,
        )
        for ruta, recortado in (("justo", False), ("largo", True), ("ancho", True), ("enorme", True)):
            with self.subTest(ruta):
                self.assertEqual(self.leer(base, punta, ruta).recortado, recortado)
        self.assertEqual(len(self.leer(base, punta, "largo").trozos[0][1]), cambios.MAS_LINEAS)

    def test_si_la_salida_llega_cortada_se_dice(self):
        parche = "@@ -1,3 +1,3 @@\n uno\n-dos\n"
        cambio = cambios.leer_parche(parche)
        self.assertEqual((cambio.recortado, len(cambio.trozos[0][1])), (True, 2))
        self.assertEqual(cambios.leer_cuentas("1\t0\ta\0001\t0\tcorta"), [("1", "0", "a", None)])
        self.assertEqual(cambios.leer_cuentas("1\t0\ta\0001\t0\t\0viejo\0"), [("1", "0", "a", None)])

    def test_cortada_a_mitad_de_la_ultima_linea_tambien(self):
        base = self.commit()
        punta = self.commit(a="uno\ndos y tres\n")
        entera = servicios.ejecutar(["git", "-C", str(self.repo), *cambios._PARCHE, base, punta, "--", "a"]).salida
        with mock.patch.object(servicios, "LECTURA_MAXIMA", len(entera) - 5):
            cambio = self.leer(base, punta, "a")
        self.assertEqual((cambio.trozos[0][1][-1][3], cambio.recortado), ("dos y ", True))

    def test_la_configuracion_de_git_no_cambia_lo_que_se_lee_ni_ejecuta_nada(self):
        base = self.commit(a="uno\n\nfin\n", viejo="igual\n" * 5)
        self.git("mv", "viejo", "nuevo")
        punta = self.commit(a="dos\n\nfin\n", **{".gitattributes": "a diff=raro\n"})
        esperado = (cambios.ficheros(self.repo, base, punta), self.leer(base, punta, "a"))
        rastro = self.raiz / "EJECUTADO"
        ajena = {
            "diff.external": f"touch {rastro}; false",
            "diff.raro.textconv": f"touch {rastro}; tr a-z A-Z <",
            "color.ui": "always",
            "diff.noprefix": "true",
            "diff.renames": "false",
            "diff.context": "0",
            "diff.suppressBlankEmpty": "true",
        }
        entorno = {"GIT_CONFIG_COUNT": str(len(ajena))}
        for i, (clave, valor) in enumerate(ajena.items()):
            entorno.update({f"GIT_CONFIG_KEY_{i}": clave, f"GIT_CONFIG_VALUE_{i}": valor})
        with mock.patch.dict(os.environ, entorno):
            # Que la configuración llega: sin las opciones de `cambios`, git ejecuta lo ajeno.
            servicios.ejecutar(["git", "-C", str(self.repo), "diff", base, punta])
            self.assertTrue(rastro.exists())
            rastro.unlink()
            self.assertEqual((cambios.ficheros(self.repo, base, punta), self.leer(base, punta, "a")), esperado)
        self.assertFalse(rastro.exists())

    def test_borrada_la_rama_siguen_estando_y_sin_los_commits_lo_dice(self):
        base = self.commit(a="uno\n")
        self.git("switch", "-q", "-c", "suya")
        punta = self.commit(a="dos\n")
        self.git("switch", "-q", "main")
        self.git("branch", "-q", "-D", "suya")
        self.assertTrue(cambios.esta(self.repo, punta))
        self.assertEqual((cambios.commits(self.repo, base, punta), len(self.leer(base, punta, "a").trozos)), (1, 1))
        self.assertFalse(cambios.esta(self.repo, "0" * 40))
        with self.assertRaises(cambios.Fallo):
            cambios.ficheros(self.repo, base, "0" * 40)

    def test_cuenta_lo_mismo_que_el_informe(self):
        base = self.commit(a="uno\ndos\n")
        self.git("switch", "-q", "-c", "suya")
        punta = self.commit(a="uno\n", **{"ñ": "x\ny\n"})
        rama = informe.de_git(self.repo, base, "suya")
        self.assertEqual((rama.base, rama.punta), (base, punta))
        self.assertEqual(rama.ficheros, cambios.ficheros(self.repo, base, punta))
        for mas, menos, ruta, antes in rama.ficheros:
            tipos = [l[0] for _, lineas in self.leer(base, punta, ruta, antes).trozos for l in lineas]
            self.assertEqual((tipos.count("+"), tipos.count("-")), (int(mas), int(menos)))


if __name__ == "__main__":
    unittest.main()
