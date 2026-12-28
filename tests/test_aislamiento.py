import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from managents import aislamiento, config, servicios
from tests.test_servicios import Maquina


class Comprobar(unittest.TestCase):
    def setUp(self):
        self.maquina = Maquina()

    def motivo(self):
        with self.assertRaises(aislamiento.NoSePuede) as error:
            aislamiento.comprobar(self.maquina.ejecutar)
        return str(error.exception)

    def test_prueba_a_aislar_de_verdad_y_no_solo_si_estan_instalados(self):
        aislamiento.comprobar(self.maquina.ejecutar)
        self.assertEqual([paso["orden"][0] for paso in self.maquina.ordenes], ["bwrap", "socat"])
        self.assertIn("--unshare-net", self.maquina.ordenes[0]["orden"])

    def test_si_falta_un_programa_dice_que_paquete_instalar(self):
        for programa, paquete in (("bwrap", "bubblewrap"), ("socat", "socat")):
            with self.subTest(programa):
                self.maquina.respuestas.clear()
                self.maquina.responder([programa], FileNotFoundError(2, "No existe"))
                self.assertIn(f"falta «{programa}»: instala el paquete {paquete}.", self.motivo())

    def test_si_el_sistema_no_le_deja_cuenta_por_que(self):
        for respuesta, dicho in (
            (servicios.Resultado(1, "", "bwrap: setting up uid map: Permission denied\n"), "setting up uid map: Permission denied"),
            (servicios.Resultado(None, "", ""), "no ha contestado a tiempo"),
            (PermissionError(13, "Permiso denegado"), "Permiso denegado"),
        ):
            with self.subTest(dicho):
                self.maquina.responder(["bwrap"], respuesta)
                self.assertRegex(self.motivo(), f"no deja a «bwrap» hacerlo: .*{dicho}")


class Ajustes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.raiz = Path(tmp.name).resolve()
        casa = mock.patch.object(Path, "home", return_value=self.raiz)
        casa.start()
        self.addCleanup(casa.stop)
        self.configuracion = config.Configuracion(
            boveda=self.raiz / "Boveda", proyectos=self.raiz / "Projects", sesiones=self.raiz / "sesiones",
            cache=self.raiz / ".cache/managents", datos=self.raiz / "datos",
        )
        self.proyecto = config.Proyecto("Demo", self.raiz / "Projects/Demo", None, {}, True)
        self.controles = [self.raiz / ruta for ruta in ("datos/reglas", "Boveda/Agente", "Boveda/.git", ".cache/managents")]
        self.sesion = self.raiz / "run"
        for carpeta in (*self.controles, self.proyecto.ruta / ".claude", self.sesion):
            carpeta.mkdir(parents=True)
        self.locales = self.proyecto.ruta / ".claude/settings.local.json"
        self.locales.write_text("{}")

    def ajustes(self, **entorno):
        entorno = {"XDG_RUNTIME_DIR": str(self.sesion)} | entorno
        return aislamiento.ajustes(self.proyecto, self.configuracion, self.raiz / "datos/agentes", entorno)

    def test_no_hay_forma_de_seguir_sin_aislar(self):
        aislado = self.ajustes()["sandbox"]
        self.assertIs(aislado["enabled"], True)
        self.assertIs(aislado["failIfUnavailable"], True)
        self.assertIs(aislado["allowUnsandboxedCommands"], False)
        self.assertIs(aislado["autoAllowBashIfSandboxed"], False)

    def test_los_controles_no_los_toca_ni_una_orden_ni_una_edicion(self):
        ajustes = self.ajustes()
        for carpeta in self.controles:
            self.assertIn(str(carpeta), ajustes["sandbox"]["filesystem"]["denyWrite"])
            self.assertIn(f"Edit(/{carpeta}/**)", ajustes["permissions"]["deny"])
            self.assertTrue(f"Edit(/{carpeta}/**)".startswith("Edit(//"))
        self.assertIn(str(self.locales), ajustes["sandbox"]["filesystem"]["denyWrite"])
        for fichero in (self.locales, config.RUTA, self.raiz / ".claude/settings.json"):
            self.assertIn(f"Edit(/{fichero})", ajustes["permissions"]["deny"])

    def test_tampoco_los_ajustes_de_claude_si_estan_en_otra_carpeta(self):
        self.assertIn(f"Edit(/{self.raiz}/otra/settings.json)", self.ajustes(CLAUDE_CONFIG_DIR=str(self.raiz / "otra"))["permissions"]["deny"])

    def test_lo_que_no_existe_no_se_tapa(self):
        """Claude Code deja un fichero vacío en cada ruta prohibida que no existe, mientras dura la orden."""
        self.locales.unlink()
        self.assertNotIn(str(self.locales), self.ajustes()["sandbox"]["filesystem"]["denyWrite"])

    def test_un_control_detras_de_un_enlace_se_protege_por_las_dos_rutas(self):
        (self.raiz / "Boveda/Agente").rename(self.raiz / "skills")
        (self.raiz / "Boveda/Agente").symlink_to(self.raiz / "skills")
        ajustes = self.ajustes()
        for ruta in (self.raiz / "Boveda/Agente", self.raiz / "skills"):
            self.assertIn(str(ruta), ajustes["sandbox"]["filesystem"]["denyWrite"])
            self.assertIn(f"Edit(/{ruta}/**)", ajustes["permissions"]["deny"])

    def test_escribe_en_lo_suyo_y_en_las_caches(self):
        puede = self.ajustes()["sandbox"]["filesystem"]["allowWrite"]
        for ruta in ("datos/agentes", ".cache", ".npm", ".m2/repository"):
            self.assertIn(str(self.raiz / ruta), puede)
        self.assertNotIn(str(self.raiz), puede)
        self.assertIn(str(self.raiz / "otra"), self.ajustes(XDG_CACHE_HOME=str(self.raiz / "otra"))["sandbox"]["filesystem"]["allowWrite"])

    def test_no_llega_al_panel_ni_lee_su_llave(self):
        ajustes = self.ajustes()
        for carpeta in (self.sesion / "managents", self.raiz / ".cache/managents"):
            self.assertTrue(carpeta.is_dir())  # la de la sesión la crea: no se puede tapar una que aún no existe
            self.assertIn(str(carpeta), ajustes["sandbox"]["filesystem"]["denyRead"])
            self.assertIn(f"Read(/{carpeta}/**)", ajustes["permissions"]["deny"])
        self.assertLessEqual({"127.0.0.1", "localhost"}, set(ajustes["sandbox"]["network"]["deniedDomains"]))

    def test_sin_carpeta_de_sesion_no_hay_llave_que_tapar(self):
        for entorno in ({"XDG_RUNTIME_DIR": ""}, {"XDG_RUNTIME_DIR": str(self.raiz / "no-existe")}):
            with self.subTest(entorno):
                self.assertEqual(self.ajustes(**entorno)["sandbox"]["filesystem"]["denyRead"], [str(self.raiz / ".cache/managents")])
        self.assertFalse(os.path.exists(self.raiz / "no-existe"))


if __name__ == "__main__":
    unittest.main()
