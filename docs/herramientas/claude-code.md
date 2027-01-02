# Claude Code en ManAgents

Cómo usa ManAgents [Claude Code](https://claude.com/claude-code), qué opciones y ficheros necesita de él y
qué comportamientos hay que conocer. Es la herramienta por defecto y la única que ofrece todas las funciones
del panel. Última versión probada: **2.1.358**. El diseño general está en [`../diseno.md`](../diseno.md).

## De qué depende cada función

| Función | Qué usa de Claude Code | Código |
|---|---|---|
| Sesión nueva | `--add-dir`, `--append-system-prompt-file`, `--session-id`, `-n` | `managents/lanzador.py` |
| Reanudar | `--resume <id>` | `managents/lanzador.py` |
| Lista, contexto y coste | Transcripciones `.jsonl` | `managents/sesiones.py` |
| «En vivo» | Ganchos, con `--settings` | `managents/vivo.py`, `gancho.py` |
| Cuota | Línea de estado, con `--settings` | `managents/linea_de_estado.py` |
| Agente autónomo | `--bg`, `-w`, `--permission-mode auto`, `--model`; `claude agents`, `stop`, `attach`, `rm` | `managents/agentes.py` |
| Informe del agente | Transcripción de su sesión | `managents/informe.py` |

Las opciones y los formatos cambian entre versiones. Tras actualizar Claude Code conviene abrir una sesión y
lanzar un agente de prueba antes de fiarse.

## Abrir una sesión

```
claude --add-dir <bóveda> --append-system-prompt-file <resumen> --settings <ajustes>
       --session-id <uuid> -n "<Proyecto> · <fecha>"
```

- El resumen de arranque se añade a las instrucciones de la sesión y `--add-dir` da acceso a la bóveda.
- `--session-id` permite saber cuál es la sesión antes del primer turno. Al reanudar va `--resume <id>` en
  lugar del identificador y el nombre.
- `--settings` lleva los ganchos y la línea de estado solo a esa sesión. Los ajustes de la persona y el repo
  no cambian. En la terminal externa no se usa.

## Transcripciones

Claude Code guarda cada sesión en `~/.claude/projects/<carpeta>/<id>.jsonl`. El nombre de la carpeta es la
ruta del proyecto con todo lo que no es letra o cifra cambiado por `-`. Cada línea es un objeto JSON.

| Dato | Dónde está |
|---|---|
| Contexto | `message.usage`: `input_tokens`, `cache_creation_input_tokens` y `cache_read_input_tokens` |
| Coste y duración | `cost-state`: `totalCostUSD` y `totalDuration` |
| Fin de un turno | `system` con `turn_duration` |
| Worktree y rama de un agente | `worktree-state.worktreeSession` |
| Resultado de cada orden | `tool_result`: `is_error` y `toolUseResult`. Un código 1 que no da por error (`grep`, `diff`, `test`, `find`) llega con `is_error: false` y su motivo en `returnCodeInterpretation` |

Claude Code las borra a los 30 días (`cleanupPeriodDays`). El libro de coste conserva lo gastado. Las
sesiones de un agente están en la carpeta de su worktree: cuentan en el libro del proyecto, pero no salen en
su lista de sesiones.

## Ganchos

ManAgents usa `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `PostToolUseFailure`,
`PermissionRequest`, `Notification`, `Stop` y `StopFailure`. Los tres de herramienta solo se activan con las de
`HERRAMIENTAS` (`managents/vivo.py`). Cada uno recibe el
aviso como JSON por la entrada estándar. Qué se apunta y qué no está en
[«Los ganchos»](../diseno-sesion-en-navegador.md#los-ganchos).

De `StopFailure`, comprobado con la 2.1.358 y una API de mentira que solo da errores:

- Llega en vez de `Stop`, después de los reintentos. `error` trae la clase: `rate_limit` (también el límite de uso de la
  suscripción), `server_error` (500 y 529), `authentication_failed`, `billing_error`, `max_output_tokens`, `model_not_found`,
  `invalid_request`, `unknown`… El mensaje va en `last_assistant_message`.
- El de un subagente trae `agent_id`, y el turno sigue hasta su `Stop`.
- Tras el límite de uso, la sesión puede seguir sola cuando se renueva. Entonces manda `UserPromptSubmit`, como si
  escribiera la persona.

## Cuota

La línea de estado recibe `rate_limits` con dos ventanas, `five_hour` y `seven_day`, y de cada una el
porcentaje usado y cuándo se reinicia. Solo llega con una suscripción Pro o Max y después de la primera
respuesta. ManAgents guarda lo último que ve; sin datos, no pisa lo anterior.

Se ejecuta unos 0,3 segundos después de acabar el turno. Por eso el panel pide la cuota al terminar y otra
vez a los 4 segundos.

## Agente autónomo

El agente es una sesión en segundo plano (`claude --bg`) en su propio worktree (`-w`). Un temporizador de
systemd ejecuta `claude stop <id>` al cumplirse el tope, con `managents/tope.py`, que mira antes si seguía en pie y deja dicho
que lo paró él: `stopped` no dice quién la paró. Como el `<id>` no se sabe hasta que está en marcha, antes de lanzarla se pone
otro provisional, que la buscaría por su worktree y su nombre ([por qué](../diseno.md#agente-autónomo)).

`claude agents --json --all` da el estado de cada sesión:

| Estado | Significado | En el panel |
|---|---|---|
| `working` | Trabaja | Trabajando… |
| `blocked` | Acabó el turno con una pregunta | Espera una respuesta |
| `done` | Acabó | Ha terminado |
| `stopped` | La pararon | Parado sin acabar, o «Ha terminado» si su turno ya había acabado |
| `failed` | Se paró por un fallo | Parado sin acabar, «Se paró sola por un fallo» |

## Comportamientos a tener en cuenta

- **Confianza.** `--bg` se niega a trabajar si no se ha aceptado el aviso de confianza de la carpeta del
  proyecto y de la bóveda. Un repo no la hereda de la carpeta superior. A veces se niega con código 0, así que
  ManAgents busca el identificador de la sesión en la respuesta y, si no está, explica el motivo.
- **Modelos.** Un modelo desconocido no se rechaza al arrancar, sino al trabajar. El panel ofrece una lista
  cerrada: `fable`, `opus`, `sonnet` y `haiku`, que abren el último de cada familia.
- **Carpeta del agente.** Su sesión tiene como carpeta el worktree, no el repo. ManAgents pide todas las
  sesiones, una vez para todos los proyectos, y filtra las del que toca. Sin proceso (parada, o recién caída) vuelve
  a salir con la del repo: su worktree queda en la transcripción (`worktree-state`).
- **Proceso caído.** Si se cae el de un agente, Claude Code lo levanta solo a los diez segundos o así; mientras, sale como
  `working` o `blocked` y sin `pid`. Si cae también su servicio de fondo, sale como `failed`.
- **`failed`.** Visto en la 2.1.358 en tres casos: cae a la vez que el servicio de fondo (como al apagar el equipo), cae tres veces
  seguidas al poco de levantarse, o la API rechaza su turno; entonces sigue con proceso, sin hacer nada. No se recupera solo, ni al
  volver el servicio ni la API: lo despierta adjuntarlo. `claude stop` lo para pero no cambia su estado, así que manda sobre quién
  lo parara después.
- **El tope y `daemon-reload`.** Un `systemctl --user daemon-reload` no lo cambia. Con `--on-active`, cada recarga empezaba la
  cuenta de nuevo; con `--on-startup` se cuenta desde que arrancó el systemd de la persona, que es fijo. Lo que ejecuta al saltar
  va sin ningún `$`, con lo que cambia en su entorno: al recargar, systemd dobla los `$$` y el agente no se paraba (en la 249, no).
  Comprobado en las versiones 249, 262 y 263. Según su documentación, es un reloj que no cuenta el tiempo con el equipo
  suspendido y que no se mueve al cambiar la hora o el huso.
- **Sesiones dentro de sesiones.** Claude Code marca el entorno de lo que lanza. Una sesión que hereda esas
  marcas no guarda su transcripción, así que ManAgents las quita de su propio entorno al arrancar: ni las
  sesiones, ni la terminal externa, ni el editor, ni los agentes las reciben.
- **Borrar un agente.** Sin remoto, `claude rm` se niega si la rama tiene commits, aunque ya estén mezclados.
  ManAgents los descarta solo si están también en otra rama y no quedan cambios sin commit.
- **Servicio de fondo.** `stop` y `rm` pueden necesitarlo y no lo arrancan. Si falta, lo arranca ManAgents.

- **Adjuntar.** Cerrar la terminal de `claude attach`, o pulsar Ctrl+Z, deja la sesión en marcha. `claude stop` desde fuera
  la acaba con código 0. Una que se paró esperando una respuesta (`blocked`) sale como `working` con `status: idle` al
  adjuntarla, hasta que se le contesta; una acabada sigue en `done` (visto en la 2.1.358).

## Sin comprobar

- Que el porcentaje de cuota que llega al acabar un turno incluya ya ese turno.
- El borrado que necesita arrancar el servicio de fondo, con un caso real de principio a fin.
