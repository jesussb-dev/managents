import os
import subprocess
import tempfile
import tomllib
import unittest
import xml.etree.ElementTree as ET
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

    def test_no_llega_a_los_servicios_de_este_equipo_por_sus_otras_direcciones(self):
        """Uno que escuche en todas (como los puertos que publica docker) contesta también en la de la red local o la de docker."""
        red = self.raiz / "net"
        red.mkdir()
        rama = "        |-- {}\n           /{} {}\n"
        (red / "fib_trie").write_text("Local:\n  +-- 0.0.0.0/0 3 0 5\n" + "".join(rama.format(*una) for una in (
            ("127.0.0.0", 8, "host LOCAL"), ("127.0.0.1", 32, "host LOCAL"), ("172.17.0.1", 32, "host LOCAL"), ("192.0.2.0", 24, "link UNICAST"),
            ("192.0.2.7", 32, "host LOCAL"), ("192.0.2.255", 32, "link BROADCAST"))))
        (red / "if_inet6").write_text("fe800000000000000000000000001234 03 40 20 80    wlan0\n")
        equipo = mock.Mock(nodename="mi-equipo")
        with mock.patch.object(aislamiento, "RED", red), mock.patch.object(aislamiento.os, "uname", return_value=equipo):
            vetados = self.ajustes()["sandbox"]["network"]["deniedDomains"]
        self.assertEqual(
            vetados,
            [*aislamiento.ESTE_EQUIPO, "mi-equipo", "mi-equipo.local", "172.17.0.1", "192.0.2.7", "[fe80::1234]"])
        self.assertLessEqual({"127.0.0.2", "127.0.1.1", "0.0.0.0", "[::]", "[::1]"}, set(vetados))

    def test_si_no_se_sabe_que_direcciones_tiene_quedan_las_de_siempre(self):
        with mock.patch.object(aislamiento, "RED", self.raiz / "no-existe"):
            vetados = self.ajustes()["sandbox"]["network"]["deniedDomains"]
        self.assertEqual(vetados[: len(aislamiento.ESTE_EQUIPO)], list(aislamiento.ESTE_EQUIPO))

    def test_sin_carpeta_de_sesion_no_hay_llave_que_tapar(self):
        for entorno in ({"XDG_RUNTIME_DIR": ""}, {"XDG_RUNTIME_DIR": str(self.raiz / "no-existe")}):
            with self.subTest(entorno):
                self.assertEqual(self.ajustes(**entorno)["sandbox"]["filesystem"]["denyRead"], [str(self.raiz / ".cache/managents")])
        self.assertFalse(os.path.exists(self.raiz / "no-existe"))


class Maven(unittest.TestCase):
    """Dentro del aislamiento solo se sale por su proxy, que Maven no mira si no se lo dicen."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.raiz = Path(tmp.name)

    def argumentos(self, fichero=aislamiento.MAVEN, veces=1, **entorno):
        """Lo que vale MAVEN_ARGS en una orden del agente: se ejecuta el gancho y se lee lo que deja, como hace Claude Code."""
        (grupo,) = aislamiento.con_maven({"hooks": {}}, fichero)["hooks"]["SessionStart"]
        de_ordenes = self.raiz / "de las órdenes.sh"
        de_ordenes.unlink(missing_ok=True)
        for _ in range(veces):
            subprocess.run(["/bin/sh", "-c", grupo["hooks"][0]["command"]], env={"CLAUDE_ENV_FILE": str(de_ordenes)}, check=True)
        orden = f'set -eu; . "{de_ordenes}"; printf %s "${{MAVEN_ARGS-sin nada}}"'
        return subprocess.run(["/bin/sh", "-c", orden], env=entorno, check=True, capture_output=True, text=True).stdout

    def test_dentro_usa_el_proxy_del_aislamiento(self):
        suyos = f"-gs {aislamiento.MAVEN} -Daether.connector.basic.threads=1"
        self.assertEqual(self.argumentos(CLOUDSDK_PROXY_PORT="3128"), suyos)

    def test_al_reanudar_la_sesion_no_se_repite(self):
        self.assertEqual(self.argumentos(veces=2, CLOUDSDK_PROXY_PORT="3128").count("-gs"), 1)

    def test_no_quita_lo_que_ya_tuviera_la_persona(self):
        for suyo in ("-gs /su/maven.xml -o", "-o --global-settings=/su/maven.xml"):
            self.assertEqual(self.argumentos(CLOUDSDK_PROXY_PORT="3128", MAVEN_ARGS=suyo), suyo)

    def test_las_opciones_que_ya_tuviera_la_persona_van_detras(self):
        self.assertTrue(self.argumentos(CLOUDSDK_PROXY_PORT="3128", MAVEN_ARGS="-o -q").endswith("threads=1 -o -q"))

    def test_sin_ese_proxy_o_sin_el_fichero_no_cambia_nada(self):
        """Una orden suelta fuera del aislamiento, otro puerto, o una actualización que se ha llevado el fichero."""
        self.assertEqual(self.argumentos(CLOUDSDK_PROXY_PORT=""), "sin nada")
        self.assertEqual(self.argumentos(CLOUDSDK_PROXY_PORT="9999", MAVEN_ARGS="-q"), "-q")
        self.assertEqual(self.argumentos(self.raiz / "no-existe.xml", CLOUDSDK_PROXY_PORT="3128"), "sin nada")

    def test_con_un_espacio_en_la_ruta_no_se_pone(self):
        """`mvn` parte MAVEN_ARGS por los espacios: con media ruta, Maven no arrancaría ni con todo ya bajado."""
        ajustes = {"hooks": {}}
        self.assertEqual(aislamiento.con_maven(ajustes, Path("/una carpeta/maven.xml")), ajustes)

    def test_los_ajustes_llevan_al_proxy_y_conservan_el_bloqueo_de_lo_que_va_sin_cifrar(self):
        de = {"m": "http://maven.apache.org/SETTINGS/1.0.0"}
        ajustes = ET.parse(aislamiento.MAVEN)
        proxy = {una.tag.split("}")[1]: una.text for una in ajustes.find("m:proxies/m:proxy", de)}
        self.assertEqual((proxy["host"], proxy["port"]), ("127.0.0.1", "3128"))  # Maven 3.9 no admite una variable en el puerto
        self.assertEqual(
            (proxy["username"], proxy["password"]), ("${env.CLOUDSDK_PROXY_USERNAME}", "${env.CLOUDSDK_PROXY_PASSWORD}"))
        espejo = ajustes.find("m:mirrors/m:mirror", de)
        self.assertEqual((espejo.findtext("m:mirrorOf", None, de), espejo.findtext("m:blocked", None, de)), ("external:http:*", "true"))

    def test_el_fichero_va_en_el_paquete(self):
        proyecto = tomllib.loads((aislamiento.MAVEN.parents[1] / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertIn(aislamiento.MAVEN.name, proyecto["tool"]["setuptools"]["package-data"]["managents"])


if __name__ == "__main__":
    unittest.main()
