"""Los avisos de escritorio: cuándo salen, qué dicen, cómo se mandan y qué pasa al pulsarlos."""

import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from managents import avisos, informe

# Hace de `notify-send`: apunta sus argumentos, da un número y, si se le pide, «pulsa» el botón.
# Con bash y no con sh: el de Ubuntu (dash) no sabe escribir en un descriptor de dos cifras, y el del testigo puede serlo.
NOTIFY = """#!/usr/bin/env bash
if [ "$1" = --help ]; then cat "{raiz}/ayuda"; exit; fi
# Antes de dar el número: en cuanto lo lee, ManAgents ya puede mandarle la señal.
trap 'echo $$ >> "{raiz}/quitados"; exit 0' INT
for uno in "$@"; do
  printf '%s\\n' "$uno"
  case $uno in --activation-token-fd=*) fd=${{uno#*=}} ;; esac
done > "{raiz}/$$.nuevo"
mv "{raiz}/$$.nuevo" "{raiz}/$(date +%s%N).pedido"
echo 41
n=0
while [ $n -lt 200 ]; do
  if [ -f "{raiz}/pulsa" ]; then
    rm "{raiz}/pulsa"
    [ -n "$fd" ] && eval "echo ficha-7 >&$fd"
    echo abrir
    exit
  fi
  sleep 0.05; n=$((n + 1))
done
"""
AYUDA = "--print-id --wait --replace-id=ID --action=[NAME=]Text... --activation-token-fd=FD"
APLICACION = """#!/bin/sh
printf '%s|%s\\n' "$*" "$XDG_ACTIVATION_TOKEN" >> "{raiz}/abierta"
{acaba}
"""


def hasta(condicion, tope=5):
    limite = time.monotonic() + tope
    while not (visto := condicion()):
        if time.monotonic() > limite:
            raise AssertionError("no ha pasado a tiempo")
        time.sleep(0.02)
    return visto


class ElEscritorio(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.raiz = Path(tmp.name)
        self.poner("notify-send", NOTIFY)
        (self.raiz / "ayuda").write_text(AYUDA)
        self.poner("aplicacion", APLICACION, acaba="exit 0")
        self.escritorio = self.uno()

    def poner(self, nombre, guion, **huecos):
        ruta = self.raiz / nombre
        ruta.write_text(guion.format(raiz=self.raiz, **huecos))
        ruta.chmod(0o755)

    def uno(self, programa="notify-send", aplicacion="aplicacion"):
        escritorio = avisos.Escritorio(
            programa=programa and str(self.raiz / programa), aplicacion=lambda: aplicacion and str(self.raiz / aplicacion)
        )
        self.addCleanup(escritorio.parar)
        return escritorio

    def pedidos(self):
        return [fichero.read_text().splitlines() for fichero in sorted(self.raiz.glob("*.pedido"))]

    def test_lleva_titulo_texto_y_boton(self):
        self.escritorio.mostrar("a", "Puerto", "El agente ha terminado", ("proyecto", "Puerto"))
        (pedido,) = self.pedidos()
        self.assertEqual(pedido[-3:], ["--", "Puerto", "El agente ha terminado"])
        self.assertIn("--app-name=ManAgents", pedido)
        self.assertIn("--action=default=Abrir", pedido)  # pulsar en el propio aviso
        self.assertIn("--action=abrir=Abrir", pedido)

    def test_lo_que_parece_marcado_o_una_opcion_se_lee_tal_cual(self):
        self.escritorio.mostrar("a", "-u", "Quitar <b> & «--x»", ("proyecto", "P"))
        (pedido,) = self.pedidos()
        self.assertEqual(pedido[-3:], ["--", "-u", "Quitar &lt;b&gt; &amp; «--x»"])

    def test_el_siguiente_de_lo_mismo_quita_al_anterior_y_el_de_otro_no(self):
        self.escritorio.mostrar("a", "P", "uno", ("proyecto", "P"))
        self.escritorio.mostrar("b", "P", "otro", ("proyecto", "P"))
        uno, otro = self.escritorio._puestos["a"], self.escritorio._puestos["b"]
        self.assertIsNone(uno.poll())
        self.escritorio.mostrar("a", "P", "dos", ("proyecto", "P"))
        # Cerrado con SIGINT, que es como `notify-send` quita su aviso; con otra señal se quedaría puesto.
        self.assertEqual((uno.poll(), (self.raiz / "quitados").read_text().split()), (0, [str(uno.pid)]))
        self.assertIsNone(otro.poll())
        self.assertEqual(len(self.pedidos()), 3)
        # Sustituyéndolo, Plasma no enseña el nuevo si el anterior ya se había retirado de la pantalla.
        self.assertFalse([uno for pedido in self.pedidos() for uno in pedido if uno.startswith("--replace-id")])

    def test_uno_que_no_se_deja_quitar_no_impide_el_siguiente(self):
        self.poner("notify-send", NOTIFY.replace("trap 'echo $$ >> \"{raiz}/quitados\"; exit 0' INT", "trap '' INT"))
        self.escritorio.mostrar("a", "P", "uno", ("proyecto", "P"))
        terco = self.escritorio._puestos["a"]
        self.addCleanup(terco.kill)
        self.escritorio.mostrar("a", "P", "dos", ("proyecto", "P"))
        self.assertIsNone(terco.poll())
        self.assertEqual(len(self.pedidos()), 2)
        self.escritorio._puestos["a"].kill()

    def test_pulsarlo_abre_la_aplicacion_ahi_y_la_trae_delante(self):
        self.escritorio.mostrar("a", "P", "x", ("terminal", "-T1"))
        (self.raiz / "pulsa").touch()
        abierta = hasta(lambda: (self.raiz / "abierta").exists() and (self.raiz / "abierta").read_text())
        self.assertEqual(abierta, "--ver-terminal=-T1|ficha-7\n")
        hasta(lambda: not self.escritorio._puestos)

    def test_una_aplicacion_de_antes_que_no_entiende_adonde_se_abre_sin_mas(self):
        self.poner("aplicacion", APLICACION, acaba='[ $# = 0 ] || exit 2')
        self.escritorio.mostrar("a", "P", "x", ("proyecto", "P"))
        (self.raiz / "pulsa").touch()
        hasta(lambda: (self.raiz / "abierta").exists() and (self.raiz / "abierta").read_text().count("\n") == 2)
        self.assertEqual((self.raiz / "abierta").read_text(), "--ver-proyecto=P|ficha-7\n|ficha-7\n")

    def test_sin_la_aplicacion_no_hay_boton(self):
        self.uno(aplicacion=None).mostrar("a", "P", "x", ("proyecto", "P"))
        (pedido,) = self.pedidos()
        self.assertFalse([uno for uno in pedido if uno.startswith("--action")])
        self.assertEqual(pedido[-2:], ["P", "x"])
        self.assertIn("--wait", pedido)  # sigue vivo, para que el siguiente lo pueda quitar

    def test_un_notify_send_viejo_avisa_sin_boton_y_no_estorba(self):
        (self.raiz / "ayuda").write_text("--app-name=APP_NAME --icon=ICON")
        self.escritorio.mostrar("a", "P", "x", ("proyecto", "P"))
        self.escritorio.mostrar("a", "P", "y", ("proyecto", "P"))
        hasta(lambda: len(self.pedidos()) == 2)
        for pedido in self.pedidos():
            self.assertFalse([uno for uno in pedido if uno.startswith(("--action", "--print-id", "--replace-id", "--activation"))])
        self.assertEqual({pedido[-1] for pedido in self.pedidos()}, {"x", "y"})

    def test_sin_notify_send_no_esta_disponible_y_no_falla(self):
        escritorio = self.uno(programa=None)
        self.assertFalse(escritorio.disponible)
        escritorio.mostrar("a", "P", "x", ("proyecto", "P"))
        self.assertTrue(self.escritorio.disponible)

    def test_uno_que_ya_no_se_puede_ejecutar_no_falla(self):
        self.escritorio.mostrar("a", "P", "x", ("proyecto", "P"))
        (self.raiz / "notify-send").unlink()
        self.escritorio.mostrar("b", "P", "x", ("proyecto", "P"))
        self.assertEqual(len(self.pedidos()), 1)

    def test_al_parar_no_queda_ninguno_esperando(self):
        self.escritorio.mostrar("a", "P", "x", ("proyecto", "P"))
        (puesto,) = self.escritorio._puestos.values()
        self.assertIsNone(puesto.poll())
        self.escritorio.parar()
        self.assertIsNotNone(puesto.wait(5))


TERMINAL = {"id": "T1", "proyecto": "Puerto", "titulo": "Leer el viento", "viva": True}
ESPERA = {"que": "espera", "para": "Bash"}
LANZADO = "2026-12-26T20:00:00.000Z"


class CuandoSeAvisa(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.datos = Path(tmp.name) / "datos"
        self.escritorio = mock.Mock(disponible=True)
        self.ahora = 100.0
        self.avisos = self.unos()

    def unos(self):
        # `hilo=False`: se manda en el sitio, sin cola.
        return avisos.Avisos(self.datos, self.escritorio, reloj=lambda: self.ahora, hoy=lambda: informe.segundos_de(LANZADO) + 720, hilo=False)

    def dichos(self):
        return [llamada.args for llamada in self.escritorio.mostrar.call_args_list]

    def dice(self, suceso, **terminal):
        self.escritorio.mostrar.reset_mock()
        self.avisos.de_sesion({**TERMINAL, **terminal}, suceso)
        ((clave, titulo, texto, destino),) = self.dichos()
        self.assertEqual((clave, destino), ("terminal:T1", ("terminal", "T1")))
        return titulo, texto

    def test_una_sesion_que_espera_dice_para_que(self):
        parado = "Está parado hasta que contestes."
        for para, que, detalle in (
            ("Bash", "Claude pide permiso", f"Quiere ejecutar una orden de terminal. {parado}"),
            ("Write", "Claude pide permiso", f"Quiere cambiar un archivo. {parado}"),
            ("WebFetch", "Claude pide permiso", f"Quiere consultar internet. {parado}"),
            ("mcp__algo__borrar", "Claude pide permiso", parado),
            ("AskUserQuestion", "Claude te pregunta algo", "Está parado hasta que elijas una opción."),
            ("Elicitation", "Claude te pregunta algo", parado),
            ("ExitPlanMode", "Claude tiene un plan listo", "Está parado hasta que lo apruebes o lo cambies."),
            (None, "Claude espera tu respuesta", parado),
        ):
            with self.subTest(para=para):
                self.assertEqual(self.dice({"que": "espera", "para": para}), (f"Puerto · {que}", f"«Leer el viento»\n{detalle}"))

    def test_un_turno_largo_dice_cuanto_ha_trabajado_y_cuanto_ha_cambiado(self):
        for segundos, archivos, detalle in (
            (185, 4, "Ha trabajado 3 min y ha cambiado 4 archivos. Te toca seguir."),
            (61, 1, "Ha trabajado 1 min y ha cambiado un archivo. Te toca seguir."),
            (3900, 0, "Ha trabajado 1 h 05 min. Te toca seguir."),
        ):
            with self.subTest(segundos=segundos):
                self.assertEqual(
                    self.dice({"que": "turno", "segundos": segundos, "archivos": archivos}),
                    ("Puerto · Claude ha terminado", f"«Leer el viento»\n{detalle}"),
                )

    def test_un_turno_que_muere_dice_por_que_y_que_hacer(self):
        cuenta = "Hay un problema con la cuenta o con el pago. Abre la sesión para ver cuál."
        for error, que, detalle in (
            ("rate_limit", "Claude ha llegado al límite de uso", "El turno se ha quedado a medias. Abre la sesión para ver cuándo puede seguir."),
            ("server_error", "Claude se ha parado por un error", "Ha fallado el servicio, no tu proyecto. Suele pasarse pronto: pídele que siga."),
            ("max_output_tokens", "Claude se ha parado por un error", "Su respuesta era demasiado larga. Pídele que siga por partes."),
            ("authentication_failed", "Claude se ha parado por un error", cuenta),
            ("billing_error", "Claude se ha parado por un error", cuenta),
            ("uno_nuevo", "Claude se ha parado por un error", "El turno se ha quedado a medias. Abre la sesión para ver por qué."),
            (None, "Claude se ha parado por un error", "El turno se ha quedado a medias. Abre la sesión para ver por qué."),
        ):
            with self.subTest(error=error):
                self.assertEqual(self.dice({"que": "cortado", "error": error}), (f"Puerto · {que}", f"«Leer el viento»\n{detalle}"))

    def test_en_una_sesion_de_opencode_no_se_habla_de_claude(self):
        turno = {"que": "turno", "segundos": 90, "archivos": 0}
        self.assertEqual(self.dice(turno, herramienta="opencode")[0], "Puerto · OpenCode ha terminado")
        self.assertEqual(self.dice(turno, herramienta="claude-code")[0], "Puerto · Claude ha terminado")

    def test_un_agente_que_termina_espera_o_se_para(self):
        for estado, que, detalle in (
            ("terminado", "Agente terminado", "Ha tardado 12 min. Su informe está listo para revisar."),
            ("esperando", "Un agente espera tu respuesta", "Está parado hasta que contestes."),
            ("parado", "Agente parado sin acabar", "Llevaba 12 min. Abre su registro para ver por qué."),
        ):
            with self.subTest(estado=estado):
                self.escritorio.mostrar.reset_mock()
                self.avisos.de_agente("Puerto", {"id": "a1", "tarea": "Validar", "estado": estado, "desde": LANZADO})
                self.assertEqual(
                    self.dichos(), [("agente:a1", f"Puerto · {que}", f"«Validar»\n{detalle}", ("proyecto", "Puerto"))]
                )

    def test_de_un_agente_con_nombre_se_dice_su_nombre(self):
        self.avisos.de_agente("Puerto", {"id": "a1", "tarea": "Validar", "nombre": "Colas", "estado": "terminado", "desde": LANZADO})
        self.assertIn("«Colas»", self.dichos()[0][2])

    def test_de_un_agente_no_se_avisa_si_se_mira_su_pestana(self):
        agente = {"id": "a1", "tarea": "Validar", "estado": "esperando", "desde": LANZADO}
        self.avisos.mirar("web", "T1")
        self.avisos.de_agente("Puerto", agente, "T1")
        self.assertEqual(self.dichos(), [])
        self.avisos.de_agente("Puerto", agente, "T2")
        self.avisos.de_agente("Puerto", agente)
        self.assertEqual(len(self.dichos()), 2)

    def test_una_fusion_dice_si_ha_entrado_y_si_no_por_que(self):
        for estado, que, detalle in (
            ({"paso": "fusionada", "con_ci": True}, "Trabajo fusionado", "Ha pasado la CI y ya está en «main»."),
            ({"paso": "fusionada"}, "Trabajo fusionado", "Ya está en «main». No consta que haya pasado una CI."),
            ({"paso": "fusionada", "repo": ""}, "Trabajo fusionado", "Está mezclado en la carpeta del proyecto. Sin GitHub no ha pasado ninguna CI."),
            ({"paso": "fallida", "motivo": "La CI no ha pasado: Lint."}, "No se ha fusionado", "La CI no ha pasado: Lint."),
        ):
            with self.subTest(que=que, detalle=detalle):
                self.escritorio.mostrar.reset_mock()
                self.avisos.de_fusion({"agente": "a1", "proyecto": "Puerto", "repo": "yo/puerto", "principal": "main", **estado}, "Validar")
                self.assertEqual(self.dichos(), [("fusion:a1", f"Puerto · {que}", f"«Validar»\n{detalle}", ("proyecto", "Puerto"))])

    def test_de_un_agente_en_un_estado_que_no_interesa_no_se_avisa(self):
        self.avisos.de_agente("Puerto", {"id": "a1", "tarea": "Validar", "estado": "desconocido", "desde": LANZADO})
        self.assertEqual(self.dichos(), [])

    def test_si_no_se_sabe_cuanto_ha_tardado_un_agente_no_se_dice(self):
        # Al que paró el tope después de acabar le contaría también lo que estuvo sin hacer nada.
        for mas in ({"desde": ""}, {}, {"desde": LANZADO, "sesion_parada": True}):
            with self.subTest(mas):
                self.escritorio.mostrar.reset_mock()
                self.avisos.de_agente("Puerto", {"id": "a1", "tarea": "Validar", "estado": "terminado", **mas})
                self.assertEqual(self.dichos()[0][2], "«Validar»\nSu informe está listo para revisar.")

    def test_no_se_avisa_de_la_sesion_que_se_esta_mirando_y_de_otra_si(self):
        self.avisos.mirar("web", "T1")
        self.avisos.de_sesion(TERMINAL, ESPERA)
        self.assertEqual(self.dichos(), [])
        self.avisos.de_sesion({**TERMINAL, "id": "T2"}, ESPERA)
        self.assertEqual(len(self.dichos()), 1)

    def test_dejar_de_mirar_en_una_ventana_no_cuenta_por_la_otra(self):
        self.avisos.mirar("web", "T1")
        self.avisos.mirar("aplicacion", "T1")
        self.avisos.mirar("web", None)
        self.avisos.de_sesion(TERMINAL, ESPERA)
        self.assertEqual(self.dichos(), [])
        self.avisos.mirar("aplicacion", None)
        self.avisos.de_sesion(TERMINAL, ESPERA)
        self.assertEqual(len(self.dichos()), 1)

    def test_una_ventana_que_murio_mirando_deja_de_contar(self):
        self.avisos.mirar("aplicacion", "T1")
        self.ahora += avisos.MIRADA + 1
        self.avisos.de_sesion(TERMINAL, ESPERA)
        self.assertEqual(len(self.dichos()), 1)

    def test_apagarlos_se_recuerda(self):
        self.assertEqual(self.avisos.estado(), {"activos": True, "disponible": True})
        self.avisos.poner(False)
        self.avisos.de_sesion(TERMINAL, ESPERA)
        self.assertEqual(self.dichos(), [])
        self.assertEqual(self.unos().estado(), {"activos": False, "disponible": True})
        self.avisos.poner(True)
        self.assertTrue(self.unos().estado()["activos"])

    def test_sin_escritorio_no_hay_avisos_ni_fallos(self):
        sin = avisos.Avisos(self.datos, None)
        self.assertEqual(sin.estado(), {"activos": True, "disponible": False})
        sin.de_sesion(TERMINAL, ESPERA)
        sin.parar()

    def test_un_titulo_enorme_se_recorta(self):
        self.avisos.de_sesion({**TERMINAL, "titulo": "a" * 500}, ESPERA)
        self.assertLess(len(self.dichos()[0][2].splitlines()[0]), 110)

    def test_con_hilo_salen_en_orden_y_un_fallo_no_para_a_los_siguientes(self):
        vistos = []

        def mostrar(clave, titulo, texto, destino):
            vistos.append(clave)
            if len(vistos) == 1:
                raise RuntimeError("uno malo")

        self.escritorio.mostrar.side_effect = mostrar
        con = avisos.Avisos(self.datos, self.escritorio)
        with mock.patch("traceback.print_exc"):
            for n in range(5):
                con.de_sesion({**TERMINAL, "id": f"T{n}"}, ESPERA)
            hasta(lambda: len(vistos) == 5)
        self.assertEqual(vistos, [f"terminal:T{n}" for n in range(5)])


def agente(id="a1", estado="trabajando", auto=True, **mas):
    return {"id": id, "estado": estado, "auto": auto, "tarea": "Validar", **mas}


class VigilarALosAgentes(unittest.TestCase):
    def setUp(self):
        self.hay = {"P": [agente()], "Q": []}
        self.a_medias = set()  # los proyectos en los que una de sus herramientas no contesta
        self.preguntas, self.avisados = [], []
        self.ahora = 0.0
        self.vigia = avisos.VigiaDeAgentes(
            lambda: list(self.hay), self.agentes, lambda proyecto, uno: self.avisados.append((proyecto, uno["id"], uno["estado"])),
            reloj=lambda: self.ahora,
        )

    def agentes(self, proyecto):
        self.preguntas.append(proyecto)
        if isinstance(self.hay[proyecto], Exception):
            raise self.hay[proyecto]
        return self.hay[proyecto], ["una que falla"] if proyecto in self.a_medias else []

    def pasan(self, *listas, proyecto="P"):
        for lista in listas:
            self.hay[proyecto] = lista
            self.vigia.paso()
        return self.avisados

    def test_avisa_una_vez_cuando_termina_y_deja_de_preguntar(self):
        self.vigia.primera_vuelta()
        self.assertEqual(self.pasan([agente()], [agente(estado="terminado")]), [("P", "a1", "terminado")])
        self.preguntas.clear()
        self.vigia.paso()
        self.assertEqual((self.preguntas, len(self.avisados)), ([], 1))

    def test_lo_que_ya_habia_acabado_al_arrancar_no_avisa(self):
        self.hay = {"P": [agente(estado="terminado"), agente("a2", "parado")], "Q": []}
        self.vigia.primera_vuelta()
        self.vigia.paso()
        self.assertEqual(self.avisados, [])

    def test_solo_pregunta_por_los_proyectos_con_alguno_sin_acabar(self):
        self.vigia.primera_vuelta()
        self.assertEqual(self.preguntas, ["P", "Q"])
        self.preguntas.clear()
        self.vigia.paso()
        self.assertEqual(self.preguntas, ["P"])

    def test_una_sesion_en_segundo_plano_que_no_es_un_agente_no_avisa(self):
        self.hay["P"] = [agente(auto=False)]
        self.vigia.primera_vuelta()
        self.assertEqual(self.pasan([agente(auto=False, estado="terminado")]), [])

    def test_el_recien_lanzado_se_sigue_aunque_acabe_enseguida(self):
        self.hay["Q"] = [agente("n1", "terminado")]
        self.vigia.seguir("Q", "n1")
        self.vigia.paso()
        self.assertEqual(self.avisados, [("Q", "n1", "terminado")])

    def test_espera_respuesta_y_sigue(self):
        self.vigia.primera_vuelta()
        self.pasan([agente(estado="esperando")], [agente(estado="esperando")], [agente()], [agente(estado="terminado")])
        self.assertEqual([uno[2] for uno in self.avisados], ["esperando", "terminado"])

    def test_el_que_esperaba_y_para_el_tope_no_avisa_dos_veces(self):
        for final in (agente(estado="parado"), agente(estado="terminado", sesion_parada=True)):
            with self.subTest(final=final):
                self.avisados.clear()
                self.hay["P"] = [agente()]
                self.vigia.primera_vuelta()
                self.pasan([agente(estado="esperando")], [final])
                self.assertEqual(self.avisados, [("P", "a1", "esperando")])

    def test_el_que_para_el_tope_a_medias_si_avisa(self):
        self.vigia.primera_vuelta()
        self.assertEqual(self.pasan([agente(estado="parado")]), [("P", "a1", "parado")])

    def test_el_que_para_o_borra_la_persona_no_avisa(self):
        self.vigia.primera_vuelta()
        self.assertEqual(self.vigia.olvidar("a1"), ("P", "trabajando"))
        self.assertEqual(self.pasan([agente(estado="parado")]), [])
        self.assertIsNone(self.vigia.olvidar("a1"))

    def siguiente(self):
        """La siguiente vuelta, cuando toca. Devuelve lo que se ha esperado y a quién se ha preguntado."""
        self.preguntas.clear()
        pausa = self.vigia.pausa()
        self.ahora += pausa
        self.vigia.paso()
        return pausa, list(self.preguntas)

    def test_al_que_no_contesta_al_arrancar_se_le_vuelve_a_preguntar(self):
        self.hay = {"P": RuntimeError("claude no contesta"), "Q": [agente("q1")], "R": []}
        self.vigia.primera_vuelta()
        self.hay["P"] = [agente()]
        self.assertEqual(self.siguiente(), (6, ["Q", "P"]))
        self.pasan([agente(estado="terminado")])
        self.pasan([agente("q1", "terminado")], proyecto="Q")
        self.assertEqual(self.avisados, [("P", "a1", "terminado"), ("Q", "q1", "terminado")])
        self.assertIsNone(self.vigia.pausa())

    def test_si_nunca_contesta_se_le_pregunta_cada_vez_menos(self):
        self.hay = {"P": RuntimeError("no hay claude"), "Q": []}
        self.vigia.primera_vuelta()
        vueltas = [self.siguiente() for _ in range(8)]
        self.assertEqual([pausa for pausa, _ in vueltas], [6, 12, 24, 48, 96, 192, 300, 300])
        self.assertEqual({tuple(preguntas) for _, preguntas in vueltas}, {("P",)})

    def test_seguir_a_otro_no_adelanta_al_que_no_contesta(self):
        self.hay = {"P": RuntimeError("no"), "Q": [agente("q1")]}
        self.vigia.primera_vuelta()
        self.assertEqual([self.siguiente() for _ in range(4)], [(6, ["Q", "P"]), (6, ["Q"]), (6, ["Q", "P"]), (6, ["Q"])])

    def test_la_espera_cuenta_desde_que_acaba_la_vuelta(self):
        self.hay = {"P": RuntimeError("no")}

        def lento(proyecto):
            self.ahora += 8
            raise RuntimeError("no ha contestado a tiempo")

        self.vigia._agentes = lento
        self.vigia.primera_vuelta()
        self.assertEqual(self.vigia.pausa(), 6)

    def test_del_que_ya_ha_acabado_cuando_por_fin_contesta_no_se_avisa(self):
        self.hay["P"] = RuntimeError("no")
        self.vigia.primera_vuelta()
        self.hay["P"] = [agente(estado="terminado"), agente("a2", "esperando")]
        self.siguiente()
        self.assertEqual(self.avisados, [])
        self.assertEqual(self.vigia.olvidar("a2"), ("P", "esperando"))

    def test_si_no_se_sabe_ni_que_proyectos_hay_se_vuelve_a_mirar(self):
        with mock.patch.object(self.vigia, "_proyectos", side_effect=OSError("sin permiso")), mock.patch("traceback.print_exc"):
            self.vigia.primera_vuelta()
            self.assertEqual(self.siguiente(), (6, []))
        self.assertEqual(self.siguiente(), (12, ["P", "Q"]))
        self.assertEqual(self.pasan([agente(estado="terminado")]), [("P", "a1", "terminado")])

    def test_si_falla_la_lista_de_proyectos_los_pendientes_lo_siguen_estando(self):
        self.hay["P"] = RuntimeError("no")
        self.vigia.primera_vuelta()
        with mock.patch.object(self.vigia, "_proyectos", side_effect=OSError("sin permiso")), mock.patch("traceback.print_exc"):
            self.siguiente()
        self.assertEqual(self.siguiente(), (12, ["P"]))

    def test_un_pendiente_que_se_borra_deja_de_estarlo(self):
        self.hay["P"] = RuntimeError("no")
        self.vigia.primera_vuelta()
        del self.hay["P"]
        self.assertEqual(self.siguiente(), (6, []))
        self.assertIsNone(self.vigia.pausa())

    def test_el_lanzado_en_un_proyecto_pendiente_avisa_aunque_ya_espere_al_contestar(self):
        self.hay["P"] = RuntimeError("no")
        self.vigia.primera_vuelta()
        self.vigia.seguir("P", "a1")
        self.assertEqual(self.pasan([agente(estado="esperando")]), [("P", "a1", "esperando")])
        self.assertEqual(self.vigia.pausa(), avisos.CADA_AGENTES_QUIETOS)  # ha contestado: ya no está pendiente

    def test_el_que_para_la_persona_antes_de_que_su_proyecto_conteste_no_avisa(self):
        self.hay["P"] = RuntimeError("no")
        self.vigia.primera_vuelta()
        self.assertIsNone(self.vigia.olvidar("a1"))
        self.assertEqual(self.pasan(RuntimeError("no")), [])
        self.hay["P"] = [agente()]  # aún no se ha enterado de que lo paran
        self.siguiente()
        self.assertEqual(self.pasan([agente(estado="parado")]), [])

    def test_si_no_se_pudo_parar_se_le_sigue_conteste_su_proyecto_antes_o_despues(self):
        for antes in (True, False):
            with self.subTest(antes=antes):
                self.avisados.clear()
                self.hay["P"] = RuntimeError("no")
                self.vigia.primera_vuelta()
                self.vigia.olvidar("a1")
                self.hay["P"] = [agente()]
                for paso in (self.siguiente, lambda: self.vigia.recuperar("a1"))[:: 1 if antes else -1]:
                    paso()
                self.assertEqual(self.pasan([agente(estado="terminado")]), [("P", "a1", "terminado")])

    def test_con_su_hilo_vuelve_a_preguntar_al_que_no_contesto(self):
        self.hay = {"P": RuntimeError("no")}
        self.vigia._reloj = time.monotonic
        with mock.patch.object(avisos, "CADA_AGENTES", 0.02):
            self.vigia.empezar()
            self.addCleanup(self.vigia.parar)
            hasta(lambda: self.preguntas)
            self.hay["P"] = [agente()]
            hasta(lambda: self.vigia._seguidos)
            self.hay["P"] = [agente(estado="terminado")]
            hasta(lambda: self.avisados)
        self.assertEqual(self.avisados, [("P", "a1", "terminado")])

    def test_parar_mientras_espera_a_un_pendiente_acaba_sin_preguntar_mas(self):
        self.hay = {"P": RuntimeError("no")}
        esperando, pausa = threading.Event(), self.vigia.pausa
        with mock.patch.object(self.vigia, "pausa", lambda: (pausa(), esperando.set())[0]):
            hilo = threading.Thread(target=self.vigia._vigilar, daemon=True)
            hilo.start()
            self.assertTrue(esperando.wait(5))
            self.vigia.parar()
            hilo.join(3)  # menos que la espera, que es de 6
        self.assertFalse(hilo.is_alive())
        self.assertEqual(self.preguntas, ["P"])

    def test_un_fallo_suelto_al_preguntar_no_pierde_al_agente(self):
        self.vigia.primera_vuelta()
        self.assertEqual(self.pasan(RuntimeError("claude no contesta")), [])
        self.assertEqual(self.pasan([agente(estado="terminado")]), [("P", "a1", "terminado")])

    def test_el_que_falta_en_una_lista_a_medias_no_ha_desaparecido(self):
        self.hay["P"] = [agente(), agente("a2")]
        self.vigia.primera_vuelta()
        self.a_medias = {"P"}
        self.assertEqual(self.pasan([agente(estado="terminado")]), [("P", "a1", "terminado")])
        self.a_medias = set()
        self.assertEqual(self.pasan([agente("a2", "terminado")])[1:], [("P", "a2", "terminado")])

    def test_al_que_contesta_a_medias_al_arrancar_se_le_sigue_y_se_le_vuelve_a_preguntar(self):
        self.hay, self.a_medias = {"P": [agente()]}, {"P"}
        self.vigia.primera_vuelta()
        self.assertEqual(self.pasan([agente(estado="terminado")]), [("P", "a1", "terminado")])
        self.assertEqual(self.siguiente(), (6, ["P"]))  # sin nadie a quien seguir, por la que falta
        self.a_medias = set()
        self.hay["P"] = [agente(estado="terminado"), agente("a2"), agente("a3", "terminado")]
        self.assertEqual(self.siguiente(), (12, ["P"]))
        self.assertEqual(self.pasan([agente("a2", "terminado")])[1:], [("P", "a2", "terminado")])
        self.assertIsNone(self.vigia.pausa())

    def test_uno_que_desaparece_se_olvida_sin_avisar(self):
        self.vigia.primera_vuelta()
        self.assertEqual(self.pasan([], [agente(estado="terminado")]), [])

    def test_pregunta_mas_despacio_si_todos_esperan_y_nada_si_no_hay(self):
        self.vigia.primera_vuelta()
        self.assertEqual(self.vigia.pausa(), avisos.CADA_AGENTES)
        self.pasan([agente(estado="esperando")])
        self.assertEqual(self.vigia.pausa(), avisos.CADA_AGENTES_QUIETOS)
        self.pasan([])
        self.assertIsNone(self.vigia.pausa())

    def test_con_su_hilo_se_entera_del_que_se_lanza_despues(self):
        self.hay = {"P": []}
        with mock.patch.object(avisos, "CADA_AGENTES", 0.02):
            self.vigia.empezar()
            self.addCleanup(self.vigia.parar)
            hasta(lambda: self.preguntas)
            self.hay["P"] = [agente(estado="terminado")]
            self.vigia.seguir("P", "a1")
            hasta(lambda: self.avisados)
        self.assertEqual(self.avisados, [("P", "a1", "terminado")])


if __name__ == "__main__":
    unittest.main()
