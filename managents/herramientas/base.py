"""Lo que el panel pide a una herramienta de agentes (Claude Code, y las que vengan).

Cada herramienta es una clase con estas piezas. No hay clase base que heredar: el panel solo
llama a lo que está aquí, y `Capacidades` dice qué de todo esto ofrece de verdad esa herramienta.

    nombre, titulo, capacidades, modelos  datos fijos (`titulo`: cómo se llama para la persona; `modelos`: los que admite el
                                          agente autónomo)
    entorno_de_sesion()                   el entorno de lo que se lanza
    carpeta_de_sesiones(proyecto, conf)   dónde guarda la herramienta las sesiones del proyecto
    listar_sesiones(proyecto, conf)       las sesiones del proyecto (`sesiones.Sesion`, con su `herramienta`),
                                          de la más reciente a la más antigua; solo si `listar_sesiones`
    orden_de_sesion(proyecto, conf, resumen, hoy, reanudar=None, nueva=None, ajustes=None)
    orden_de_ficha(proyecto, conf, ajustes=None)
    orden_de_definir(proyecto, conf, resumen, hoy, nueva=None, ajustes=None)
                                          la sesión que pregunta y completa las notas de un proyecto recién creado
    preparar_ganchos(conf)                (ajustes, avisos) de «En vivo»; solo si `en_vivo`. La de Claude Code admite `con_nombre`
    antes_de_reanudar(sesion)             (contexto, modelo, tocados) de una conversación ya empezada, para «En vivo»; solo si
                                          `en_vivo` y no tiene `carpeta_de_sesiones` con transcripciones de las que sacarlo
    listar_agentes(proyecto, reciente=False), lanzar_agente(proyecto, conf, tarea, modelo=None, apuntar=…),
    parar_agente(proyecto, id), registro_de_agente(conf, sesion), orden_de_adjuntar(id),
    opciones_de_modelo(conf)              solo si `agente`. `lanzar_agente` devuelve `id`, `tope`, `modelo` y las
                                          rutas `afirmaciones` (lo que se le pide escribir al acabar) e `informe`;
                                          justo antes de ponerlo en marcha llama a `apuntar` con todo eso menos el
                                          `id`, y si `apuntar` falla no lo lanza;
                                          cada agente de `listar_agentes` puede decir `adjuntable` (si no, se adjunta),
                                          `quieto` (tiene proceso, pero no está haciendo nada) y `fallido` (está parado
                                          por un fallo suyo). Uno del que no se
                                          puede leer lo apuntado no se calla: sale con `ilegible` (qué fichero y por qué),
                                          sin inventar lo demás; el panel lo enseña y no decide como si no estuviera.
                                          Si para saberlo hace falta su programa y no está en el equipo, `listar_agentes` lanza
                                          `NoEstaInstalada`; cualquier otro fallo deja la lista a medias
                                          Con `reciente` vale una lista de hace un par de segundos: la pide quien solo la enseña.
                                          Sin él, la consulta no puede haber empezado antes de la última orden que cambió algo.
                                          Cada lista es de quien la pide, que la modifica
    han_cambiado()                        el panel ha hecho algo con un agente sin pasar por aquí (abrir una terminal con él): lo
                                          que se recordara ya no vale; solo si `listar_agentes` recuerda algo
    instalada()                           si su programa está en el equipo, mirándolo ahora; solo si `agente`
    con_tope(ids)                         a cuáles de esos agentes les queda tope corriendo, sin su programa; solo si
                                          `listar_agentes` puede lanzar `NoEstaInstalada`
    hay_alguno()                          si dejó agentes, sin su programa; solo las de `servidor.ADAPTADORES`
    como_se_paro(conf, id)                (`informe.TOPE`, `SOLO`, `OTRO` o None, cuándo): por qué paró, si le consta
    poner_tope(id, minutos, datos), renovar_tope(id, minutos, datos)
                                          solo si el agente sigue por su cuenta al cerrar la terminal en la que se
                                          adjuntó: su tope empieza de nuevo (el primero, lo crea si no lo tenía)
    transcripcion_de_agente(conf, sesion) `managents.informe.Transcripcion` de lo que hizo, o None si ya no está;
                                          solo si `agente` (de ella sale su informe)
    sesiones_de_agentes(proyecto, conf)   las de sus agentes autónomos, solo para el libro de coste (no se
                                          listan); si no la tiene, no se anotan
    cuota(conf, ahora)                    `managents.cuota.Cuota`; solo si `cuota`
    borrar_sesion(proyecto, conf, sesion) borra una conversación del proyecto o de sus agentes; devuelve si
                                          estaba; solo si `borrar`
    borrar_agente(proyecto, id, rama)     quita la sesión en segundo plano y su worktree; solo si `agente` y `borrar`.
                                          `rama`, la que sabe el panel, o None
    orden_de_precalentar()                si la tiene y `en_vivo`: orden que ManAgents corre al arrancar para que
                                          la primera sesión no espere a instalar lo de sus plugins

Todo fallo que haya que contar a quien mira el panel se lanza como `FalloDeHerramienta`, con el
motivo en palabras.
"""

from dataclasses import dataclass

from managents.idioma import t


class FalloDeHerramienta(Exception):
    """Algo que no ha salido, con el motivo en palabras para quien mira el panel."""


class NoEstaInstalada(FalloDeHerramienta):
    """Su programa no está en este equipo: no es que no conteste, es que no hay a quién preguntar."""

    def __init__(self, titulo):
        super().__init__(t("{herramienta} no está instalado, o no está en el PATH con el que se abrió ManAgents.", herramienta=titulo))


@dataclass(frozen=True)
class Capacidades:
    """Qué ofrece una herramienta. El panel enseña solo lo que está a True."""

    reanudar: bool
    nombrar: bool
    listar_sesiones: bool
    uso: bool  # contexto y coste de cada sesión
    en_vivo: bool
    agente: bool
    continuar_ultima: bool = False  # retomar la última sesión de la carpeta, sin elegirla de una lista
    cuota: bool = False  # sabe decir lo que queda de la ventana de 5 horas y la semanal: `cuota(conf, ahora)`
    borrar: bool = False  # borra sus conversaciones: `borrar_sesion(proyecto, conf, sesion)`
