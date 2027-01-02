# Diseño de ManAgents

Cómo está hecho ManAgents y por qué. La sesión que se abre dentro del panel (terminal, «En vivo» y
órbita) tiene su propio documento, [`diseno-sesion-en-navegador.md`](diseno-sesion-en-navegador.md).
Lo que ManAgents sabe de cada herramienta de agentes está en [`herramientas/`](herramientas/).

## Qué problema resuelve

ManAgents reúne en un sitio los proyectos de una persona que trabaja con agentes de terminal: de qué
trata cada uno, qué tareas tiene, sus sesiones, sus servicios y los agentes autónomos que trabajan en
él. Su objetivo principal es gastar menos contexto.

Las mediciones hechas sobre proyectos reales explican el enfoque:

- Una sesión de un proyecto grande arranca con 70.000–90.000 tokens y, si se alarga, supera los
  500.000. Lo que gasta son las sesiones maratón, no dónde se guardan las notas.
- Reanudar una sesión pesada vuelve a enviar todo su contexto.

De ahí sale la forma de trabajar que propone el panel: sesiones cortas que arrancan con un resumen
pequeño del estado del proyecto y que, al cerrarse, dejan apuntado por dónde seguir. El panel enseña
cuánto contexto arrastra cada sesión y avisa cuando conviene empezar otra.

## Vista general

```
   Bóveda de notas                    ManAgents                      Navegador
 ┌────────────────────┐     ┌──────────────────────────┐     ┌──────────────────────┐
 │ ficha, tareas,     │◄───►│ servidor en 127.0.0.1    │◄───►│ cabina y modo sesión │
 │ bitácora, mapa     │     │ (biblioteca estándar de  │     └──────────────────────┘
 └────────────────────┘     │  Python)                 │
                            └─────┬──────────┬─────────┘
                                  │          │
             sesiones y agentes ◄─┘          └─► servicios
             (Claude Code, OpenCode)             (docker compose, systemd)
```

Principios:

- **El panel no es la fuente de nada.** Lee cada vez la bóveda, los registros de las herramientas,
  docker y systemd. Solo guarda lo que nadie más conserva: el libro de coste y los datos de los
  agentes que lanza.
- **No llama a ningún modelo.** Navegar por él no gasta tokens.
- **La bóveda es una capa fina.** Dice dónde está cada cosa y cómo va el trabajo; lo que dice el
  código solo lo dice el repo. No se copia contenido de los repos ni se modifica nada en ellos.
- **Sin dependencias de Python ni CDN.** Las bibliotecas de la web van copiadas en el repo.
- **El navegador no decide qué se ejecuta.** Pide acciones sobre cosas que el servidor ya conoce.

### Módulos

| Módulo | Qué hace |
|---|---|
| `managents/config.py` | Lee la configuración y descubre los proyectos |
| `managents/boveda.py` | Lee las notas, marca y archiva tareas y construye el resumen de arranque |
| `managents/editor.py` | Con qué se abren las notas: un enlace o una orden |
| `managents/alta.py` | Crea un proyecto: carpeta con git y notas |
| `managents/baja.py` | Borra un proyecto: carpeta y notas, a la papelera |
| `managents/nombres.py`, `nombrar.py`, `recordar.py` | Los nombres de las sesiones y los agentes; la orden con la que una sesión se pone el suyo y el gancho que se lo recuerda |
| `managents/sesiones.py` | Índice de las sesiones de Claude Code: título, fecha, contexto y coste |
| `managents/lanzador.py` | Compone la orden de `claude` y abre la terminal externa |
| `managents/terminales.py`, `vivo.py`, `gancho.py` | La sesión dentro del panel (ver su documento) |
| `managents/avisos.py` | Avisos de escritorio y vigilancia de los agentes que nadie mira |
| `managents/servicios.py` | docker compose y unidades de systemd de usuario |
| `managents/agentes.py`, `informe.py` | Agente autónomo de Claude Code e informe de cualquier agente |
| `managents/aislamiento.py`, `maven-aislado.xml` | Con qué se aíslan las órdenes del agente de Claude Code, y cómo sale Maven a la red desde ahí |
| `managents/adjuntados.py` | Renueva el tope de los agentes que tienen su pestaña abierta |
| `managents/tope.py` | Lo que ejecuta el temporizador del tope: para al agente de Claude Code y deja dicho que fue él. También el provisional, que lo busca por su worktree y su nombre |
| `managents/cambios.py` | Las líneas que cambió un agente en su rama, leídas de git |
| `managents/fusion.py` | Lleva hasta la rama principal el trabajo que la persona aprueba, cuando pasa la CI |
| `managents/guardian.py`, `reglas.py` | Hacen cumplir las reglas de las skills ([diseño](diseno-reglas.md)) |
| `managents/libro.py`, `cuota.py`, `linea_de_estado.py` | Libro de coste y cuota restante |
| `managents/herramientas/` | La interfaz común de las herramientas y lo propio de cada una |
| `managents/servidor.py` | API JSON, ficheros estáticos y arranque |
| `managents/encuentro.py` | Apunta el puerto y la llave para la aplicación de escritorio |
| `managents/web/` | La interfaz |
| `escritorio/` | La aplicación de escritorio, en Rust ([qué falta](../escritorio/PARIDAD.md)) |

## La bóveda

Es una carpeta de notas en Markdown, `~/Boveda` por defecto. Vale cualquier editor que trabaje sobre una carpeta;
con cuál se abren desde el panel lo dice la clave `editor`. ManAgents accede a ella por ficheros: leer una nota a
través de un servidor MCP cuesta los mismos tokens.

Lo que reescribe una nota (marcar, archivar, apuntar en la bitácora, enlazar en `Inicio.md`) la lee y la escribe con el
turno de su carpeta cogido (`boveda.en_exclusiva`, un `flock` sobre la propia carpeta): dos marcas a la vez, también desde
dos ManAgents abiertos, se quedan las dos. Un editor o un agente que escriba la nota por su cuenta no pide ese turno.

```
Inicio.md                     índice con un enlace a cada ficha
Proyectos/<Nombre>/
  Ficha.md                    qué es, estado, cómo arrancarlo; cabecera `clave: valor`
  Tareas.md                   una casilla por tarea abierta
  Tareas-hechas.md            las completadas
  Bitacora.md                 una entrada por sesión, la más reciente arriba
  Mapa.md                     punteros al repo: tema → ruta · parte que leer
  Informes/                   informes de agentes que se han conservado
Agente/Reglas.md              cómo debe usar la bóveda el agente
Agente/Lecciones/Proceso.md   lecciones generales, válidas en cualquier proyecto
Plantillas/                   modelos de ficha y de mapa
```

Un proyecto es una ficha con `ruta` en su cabecera. Las carpetas de `~/Projects` que no tienen ficha
también salen en el panel y ofrecen «Crear ficha», que abre una sesión con el encargo de redactarla.

Las notas las escriben también otros programas, así que lo que le pase a una se queda en su proyecto:

- En otra codificación (UTF-16, o Windows-1252 entera o en parte) se lee igual, y el panel avisa de cuál es. Si ManAgents
  la reescribe, queda en UTF-8 sin perder ningún byte. Con la marca BOM delante, la ficha sigue valiendo.
- La que el sistema no deja leer (permisos, un enlace a sí mismo) no se toma por vacía, porque se escribiría encima: el
  proyecto sale con el motivo. Si es la ficha, no se sabe cuál es su carpeta y no se deja hacer nada en él. Si es un informe
  guardado, sale en «Informes guardados» con el motivo, y los demás igual.

### Crear un proyecto

«+» pide un nombre, una frase sobre qué es y, si se quiere, la primera tarea. Con eso ManAgents crea en
`~/Projects` la carpeta con un `README.md` y un primer commit (sin él no se podrían lanzar agentes) y, en
la bóveda, sus notas y su línea en `Inicio.md`.

- El nombre se limita a letras, números, espacios, puntos y guiones: es a la vez una carpeta y un enlace.
- Si ya hay una carpeta o unas notas con ese nombre, aunque cambien las mayúsculas, no se toca nada.
- Si algo falla a medias, se borra solo lo que se acaba de crear.

La ficha nace corta y sin gastar tokens. Con «Definirlo con Claude» se abre además una sesión que pregunta
y la completa. Es una segunda petición: si la sesión no se abre, el proyecto ya está creado.

### Las reglas de un proyecto

«Reglas…», al final de la columna izquierda, enseña qué controles están puestos de verdad, mirándolo en ese momento, y
los activa. Lista también cada regla, con lo que hace, y enciende las apagadas. Quitar los controles, apagar una regla,
dar una excepción o decir qué pruebas valen va solo por la terminal
([por qué](diseno-reglas.md#el-panel)).

### Borrar un proyecto

«Borrar proyecto…», al final de la columna izquierda, pide dos confirmaciones: la primera enseña qué se
borra, qué conviene saber antes (cambios sin commit, commits sin subir, repo sin remoto, otros worktrees) y,
si lo hay, qué lo impide; la segunda pide escribir el nombre. El servidor vuelve a comprobarlo todo.

- La carpeta y las notas van a la papelera del sistema (`papelera`, `~/.local/share/Trash` por defecto), con
  su `.trashinfo` para restaurarlas desde el gestor de ficheros. De `Inicio.md` se quita su línea, que al
  restaurar se repone a mano. Si algo falla a medias, todo vuelve a su sitio.
- Se quedan el coste en el libro, las conversaciones, los servicios de `config.json`, lo de Docker y el
  remoto. Un proyecto nuevo con el mismo nombre volverá a enseñar las conversaciones que queden.
- Se niega con una sesión abierta en el panel, un agente vivo, un servicio en marcha o el trabajo de un agente
  fusionándose. Si no puede saber si hay agentes o fusiones, también; si no puede saber el estado de un servicio, avisa y
  deja seguir.
- Mirar y mover van en el mismo turno, el de la carpeta del proyecto (`baja.a_solas`), y todo lo que deja algo en marcha
  empieza con el suyo (`baja.en_uso`): si no, lo que empezara entre medias se quedaba sin carpeta. Vale también entre dos
  ManAgents. El borrado no espera, se niega; lo que se pide con un borrado a medias espera, y ya no encuentra el proyecto.
- La ruta sale de una ficha escrita a mano: solo vale una carpeta de dentro de la de proyectos, que no sea
  un enlace ni lleve dentro otro proyecto, la bóveda, los datos de ManAgents o ManAgents en marcha.
- No copia entre discos: si la papelera está en otro, no borra.

### El resumen de arranque

Cada sesión de un proyecto con ficha arranca con un resumen ya cargado: la ficha, las cinco primeras
tareas abiertas, la última entrada de la bitácora y las reglas de uso. El tope es de 7.000 caracteres
(`tope_resumen`). Las reglas van siempre enteras, aunque ellas solas lo pasen: su sitio se aparta
primero. El resto se reparte entre la ficha, las tareas y la entrada, y lo que una no gasta pasa a las
otras; así una nota larga se recorta ella y no echa a las demás. Lo recortado dice dónde está entero: las
tareas se acortan, empezando por lo que llevan debajo, pero siguen estando las cinco, y de la entrada se conserva
«Seguir por» (si es más largo que la mitad de su sitio, se acorta lo que lleva debajo). Detrás van las
lecciones de proceso, con un tope propio de 4.500 caracteres. El resto de la bóveda se lee solo cuando
hace falta.

Las reglas fijan un orden de búsqueda: el resumen, la bóveda, el punto exacto del repo que indique la
bóveda y, como último recurso, explorar el repo. `Mapa.md` existe para no repetir esa exploración.

### Qué es una tarea

Lo que Markdown pinta en ella, no la línea de su casilla. Su texto es el primer párrafo entero, aunque la nota lo
parta en varias líneas: ahí valen `#auto`, `#revisar` y el puntero tras `→`. Lo demás que lleva dentro (notas, listas,
código) es lo de debajo: se ve en el panel y en «Archivadas», lo encuentra el buscador, va en el resumen y le llega
al agente en sus instrucciones. Una casilla de dentro es otra tarea, con lo suyo. El nombre y la rama del agente salen
solo de la primera línea: así, apuntar un detalle debajo no separa a la tarea de su agente.

### Qué es un comentario

Un `<!-- … -->` no se ve, con las reglas de Markdown (CommonMark) y no por aparecer sin más. Entre comillas de código, en un
bloque de código o escapado es texto. A media frase no sale de su párrafo; al principio de una línea llega hasta su
`-->`, sin salir de la tarea que lo contiene. En una cosa se aparta a propósito: uno sin cerrar no es un comentario, para
que un descuido no esconda el resto de la nota. Una casilla o un título dentro de un bloque de código tampoco lo son.
Lo decide solo `boveda._leer_lineas`: la página y la aplicación pintan lo que les llega, sin quitar nada.

### Quién escribe

- El panel marca casillas en `Tareas.md` y, con «Archivar», pasa las hechas a `Tareas-hechas.md`, cada una
  con lo que Markdown pinta dentro de ella: lo más sangrado de debajo y el texto que la continúa. Una
  subtarea abierta no se va con la suya: se queda y sube a su sitio. Un comentario sin cerrar se archiva
  escapado (`\<!--`): se lee igual, y en Markdown no esconde las demás. Una
  tarea se identifica por su línea y su texto: si el fichero ha cambiado y no se encuentra una sola
  vez, no se escribe nada. Las archivadas se vuelven a ver, por fechas, en «Archivadas», al pie de las
  tareas.
- La skill `/bitacora` cierra la sesión: añade la entrada, pone al día las tareas y el mapa y hace el
  commit de la bóveda. El panel no hace commits.
- El agente autónomo cambia la marca de su tarea. Su entrada en la bitácora la escribe ManAgents.

En la bóveda no se escriben secretos, credenciales ni datos personales.

## Sesiones

La lista de un proyecto reúne las sesiones de todas las herramientas que las ofrecen. Las de Claude
Code salen de sus `.jsonl`, que pueden pesar cientos de megas. Por eso solo se lee la cola del fichero
(256 KB, ampliable a 4 MB), donde están siempre el título, el coste y el último turno:

- **Título:** el nombre puesto en el panel; si no hay, el puesto a mano en Claude Code (`/rename`); si tampoco, el que se
  puso la propia sesión; si no, el que generó la IA; si tampoco, el último mensaje.
- **Contexto:** los tokens de entrada más los de caché del último turno del hilo principal. No cuentan
  los subagentes.
- **Recién compactada:** hasta la siguiente respuesta solo se sabe un mínimo, y así se dice («≥24k»).
  [Por qué](diseno-sesion-en-navegador.md#recién-compactada).
- **Aviso:** por encima de 150.000 tokens (`aviso_contexto`), la sesión se marca como pesada.

Una sesión nueva se abre con el resumen de arranque, acceso a la bóveda y el nombre
`<Proyecto> · <fecha>`. Se abre dentro del panel o, con «Abrir en Konsole», en la terminal que diga la
configuración.

**Ponerle nombre** se hace con el lápiz: el de la cabecera de la terminal, en una sesión abierta, o el de la tarjeta de un
agente. Manda sobre el título de la herramienta y sobre la tarea del agente, y sale en la pestaña, la lista, la escena y
los avisos.

- **Es de la conversación, no de la pestaña.** Se guarda en `nombres.json` por el identificador de la sesión, así que sigue
  ahí al cerrarla y reanudar. No se escribe en los registros de las herramientas, que no son de ManAgents.
- **No se pierde ninguno al poner otro.** Cada cambio relee el fichero y lo escribe con el turno de su carpeta cogido
  (`boveda.cambiar_json`), que vale también entre dos ManAgents abiertos. Si no se puede leer, no se escribe y se dice; si está
  roto, se aparta entero (`.roto`) antes de empezar otro. Lo mismo con `nombres-propuestos.json`.
- **Con `/clear` y `/new` se hereda:** la conversación es otra, pero quien le puso nombre sigue con lo mismo. Sin nombre
  puesto, la pestaña deja el título de la conversación anterior y queda como una nueva, `<Proyecto> · <fecha>`.
- **Vacío, vuelve el automático.** Al borrar la conversación o el agente se olvida.
- **El agente sigue siendo el de su tarea:** su informe, su rama y el no lanzar dos veces la misma no miran el nombre.

**La sesión y el agente se ponen nombre solos.** La sesión, cuando sabe de qué va el trabajo, y otra vez solo si pasa a ser otro. ManAgents la abre con
`-n`, y así Claude Code no genera un título: sin esto, todas se llamarían `<Proyecto> · <fecha>`.

- **Cómo:** se le da una orden, `nombrar.py "<nombre>"`, que lo deja en un fichero solo suyo (`MANAGENTS_NOMBRE`). El permiso
  para esa orden, y para ninguna otra, viaja con esa sesión: no pregunta a la persona. ManAgents no llama a ningún modelo.
- **Cuándo se le dice:** en Claude Code, un gancho (`recordar.py`) lo añade junto a cada mensaje hasta que tiene nombre. En el
  resumen de arranque casi nunca hacía caso: 3 de 14 veces, y con el gancho, 14 de 14 (Haiku y Opus). En OpenCode va en las
  instrucciones, y no se ha medido con un modelo real.
- **El agente autónomo, igual,** y así su tarjeta dice en qué anda y no solo su tarea, que sigue debajo. Su nombre está en un
  fichero junto a sus afirmaciones: se lee al listarlo y se va al borrarlo.
- **El de la persona manda.** El de una sesión se guarda aparte, en `nombres-propuestos.json`, y sale si la persona no ha puesto
  uno o lo quita. No se hereda con `/clear` ni con `/new`: la conversación nueva se pone el suyo.
- **Coste:** unos cien tokens y una llamada, que se ve en la conversación.
- **Dónde no:** en la terminal externa, al redactar la ficha o definir un proyecto, que ya tienen su título, y al reanudar una
  que ya tiene nombre.

**Borrar una conversación** quita su registro y lo que la herramienta guarda junto a él. Solo se puede
con las de la lista del proyecto y nunca con una que el panel tenga abierta. Su coste ya está en el libro.

### Por qué no hay un arranque «ligero»

Quitar conectores y skills al abrir una sesión ahorraría como mucho 10.000 tokens de unos 60.000, y
dejaría fuera `/bitacora`. El resto es de la propia herramienta, que no se puede recortar, o de las
instrucciones de cada repo, que se ajustan mejor allí: por ejemplo, cargando cada regla solo en las
rutas a las que se aplica.

## Varias herramientas

El panel trata a cada herramienta a través de una interfaz común (`managents/herramientas/base.py`), en
la que cada una declara sus capacidades: reanudar, listar sesiones, medir su uso, «En vivo», agente
autónomo, cuota y borrar. El panel solo enseña lo que la herramienta ofrece.

- **Claude Code** se ofrece siempre para abrir sesiones y es la herramienta por defecto.
- **OpenCode** se detecta al arrancar. Solo se puede elegir si tiene un modelo fijado: sin él usaría
  uno gratuito sin avisar. Si no se puede usar, sale tachado con el motivo.
- **Codex** solo aporta cuota y tokens, leídos de sus registros. No abre sesiones.

La herramienta por defecto se cambia en la configuración o, para un proyecto, en la cabecera de su ficha
(`herramienta: opencode`). Reanudar una sesión usa siempre la herramienta con la que se creó.

## Servicios

Lo que un proyecto necesita para funcionar se define en la configuración, nunca desde el navegador:

```json
{"servicios": {"MiProyecto": [
  {"id": "infra", "tipo": "compose", "nombre": "Infraestructura"},
  {"id": "backend", "tipo": "proceso", "nombre": "Backend", "directorio": "backend",
   "puerto": 8080, "orden": ["./mvnw", "spring-boot:run"]},
  {"id": "frontend", "tipo": "proceso", "nombre": "Frontend", "directorio": "frontend",
   "puerto": 4200, "orden": ["npm", "start"]}
]}}
```

`id` (minúsculas, cifras y guiones) y `tipo` son obligatorios. `directorio` es relativo a la raíz del
proyecto. `orden` es una lista con el ejecutable y sus argumentos, sin intérprete de órdenes salvo que
se pida `sh -c`. Sus argumentos llegan al programa como están escritos: un `${VAR}` no se cambia por su valor,
salvo que lo haga el propio programa o el `sh -c`. Un `proceso` admite también `entorno` y `puerto`.

**`compose`** usa `docker compose up -d`, `stop` y `ps`. Está en marcha si hay contenedores arriba y
ninguno caído; uno que terminó bien su trabajo no cuenta como caído. Mientras alguno no esté sano sale
«arrancando», y si uno ha caído con los demás arriba, «incompleto».

**`proceso`** se lanza como unidad transitoria de systemd de usuario
(`managents-<proyecto>-<id>.service`), con dos ventajas: sigue vivo al cerrar el panel y, al pararlo,
termina todo su grupo de procesos. El estado combina el de la unidad con el del puerto:

| Unidad | Puerto | Estado |
|---|---|---|
| Activa | Responde | En marcha |
| Activa | No responde | Arrancando |
| Inactiva | Ocupado | Puerto ocupado por otro programa; no se arranca encima |

El puerto se prueba por IPv4 y por IPv6, porque algunos servidores de desarrollo solo escuchan en
`::1`. Una orden que tarda más de 20 segundos sigue en segundo plano y el panel lo dice. El registro
sale de `journalctl` o de `docker compose logs`, con un tope de 60.000 caracteres.

**Si no contestan.** El servidor pregunta por todos los servicios a la vez y corta cada consulta a los 8 segundos. Si es
docker o systemd quien no contesta, o contesta con un error, ese servicio sale como «No se sabe» con el motivo. Si es
ManAgents, la web y la aplicación esperan 20 segundos y lo dicen en el bloque. En los dos casos siguen preguntando. Con el
estado ya sabido, un fallo suelto no se enseña: hacen falta tres seguidos, salvo si docker o systemd dan un error, que se ve
enseguida.

La ventana de un registro (o de un informe, o de los cambios de una rama), en la web y en la aplicación, pregunta aparte: si
su consulta no contesta, los servicios se siguen mirando. Espera 20 segundos por el registro de un servicio y 60 por lo de un
agente, sin lanzar otra mientras tanto, y sigue preguntando. Si aún no se ha leído nada, el motivo sale al primer fallo; si
ya se leía algo, al tercero seguido y sin quitarlo. Al pasar a otro proyecto se cierra. Al cerrarla o abrir otra cosa en ella,
lo que llegue tarde no se pinta: la web corta la consulta y la aplicación la deja acabar. En la web, la de «Tareas
archivadas» se lee una sola vez, con un tope de 20 segundos: si no llega, se cierra y se dice.

**Si no contesta a una orden.** La web espera 60 segundos por la de un servicio y 180 por cualquier otra (lanzar un agente,
pararlo, aprobar su trabajo, abrir una sesión, marcar una tarea…), como la aplicación: más de lo que puede tardar el servidor en
cumplirla, unos 45 la primera, si todo contesta justo antes de su tope. Nada se pide sin tope: el de 180 lo pone `api` si no se
le da otro. Pasado eso los botones vuelven, se dice que la orden puede haberse cumplido y, si es de un agente, se pregunta cómo está.
La orden no se repite sola ni se retira: si el servidor la tenía ya, la hace. Repetirla a mano no estropea nada: arrancar uno en
marcha o conservar uno conservado no hacen nada, y repetir lo demás, como mucho, da un error. Si conservar o borrar se cumplen
sin que llegue la respuesta, el proyecto se vuelve a leer cuando se nota en la lista de agentes.

Si la que no contesta es la de lanzar un agente, no se ofrece lanzar otro hasta verlo en la lista o hasta leer cuatro listas sin
él: al recuperarse, el servidor puede contestar la primera antes de acabar de lanzarlo. El segundo lo rechazaría igualmente.

**Si no se puede leer el proyecto.** Sus notas, sus sesiones, los costes y la cuota se esperan 20 segundos. Solo se leen ficheros:
leerlo todo por primera vez lleva unas décimas. Pasado eso se dice, y sigue a la vista lo que había.

## Agente autónomo

Un agente toma una tarea y trabaja en ella sin nadie delante. Solo se lanza sobre tareas abiertas con
la marca `#auto`, que se leen de la bóveda. Al lanzarlo se elige el modelo, de una lista cerrada.

### Límites

- **Aislamiento.** Trabaja en un worktree propio (`.claude/worktrees/auto-<tarea>-<huella>`) y en su rama.
- **Uno por tarea.** Mientras su agente siga en la lista, aunque haya acabado, la tarea enseña cómo va en lugar del
  botón: para lanzar otro hay que borrarlo. Se emparejan por la rama, que sale de la primera línea de la tarea. Lo decide el
  servidor, que contesta 409 al segundo aunque lleguen a la vez desde la web y la aplicación. Tampoco se lanza si queda
  el worktree de uno que ya no está en la lista.
- **Una rama por tarea.** El nombre lleva el principio del título, para leerlo, y una huella de la primera línea entera: dos
  tareas que empiezan igual, o que solo se distinguen en signos o en letras que no son ASCII, no la comparten. En la huella no
  entran las etiquetas ni el puntero, que cambian con el agente ya lanzado; cambiar otra cosa de esa línea separa a la tarea
  de su agente. La rama de un agente no se deduce: es la que se apuntó al lanzarlo o la de la carpeta de su sesión.
- **Las ramas de antes, sin huella.** Sus agentes e informes siguen siendo de la tarea que se titula igual. Si pueden ser de
  dos, no se le dan a ninguna: no se lanza otro en ellas hasta borrar ese agente, y al fusionarlo la tarea la marca la persona.
- **Reglas.** No hace `git push`, ni merge, ni PR. Si falta una decisión o la tarea toca un área de
  revisión manual, deja la pregunta y termina. Al acabar hace commit en su rama, sin firmarlo como
  suyo (ni `Co-Authored-By` ni nada parecido), y cambia `#auto` por `#revisar`, sin marcar la casilla.
- **Bitácora.** La entrada la escribe ManAgents, con lo que el agente deja en `hecho` y `pregunta` junto a sus
  afirmaciones: varios agentes a la vez se la pisaban al reescribir el fichero. Se apunta una vez, cuando el
  panel ve que ha acabado; con el panel cerrado, al volver a abrir el proyecto.
- **Su apunte** (`agentes/<id>.json`, en los datos). Lo escriben el lanzamiento, la parada desde el panel, adjuntarse a uno
  parado y la entrada de la bitácora, en cualquier orden y quizá desde dos ManAgents: cada uno añade lo suyo sobre lo que haya en el disco, con
  `boveda.cambiar_json`, como los nombres de las sesiones. La parada, también la de antes de
  borrarlo, se apunta antes de parar y se deshace si no se paró: en cuanto está parado, cualquier consulta puede hacer el
  borrador de su informe, que ya no se rehace mientras no cambie cómo acabó.
- **Por qué se paró** es lo de su último final. Adjuntarse a uno parado lo despierta, y se apunta cuándo: lo de antes ya no
  cuenta. Que lo paró el tope no se deduce de lo que duró, porque al adjuntarse el tope vuelve a empezar: con Claude Code lo
  deja dicho el propio temporizador (`agentes/<id>.tope`), solo si el agente seguía en pie y aunque ManAgents esté cerrado; con
  OpenCode lo apunta systemd, que además distingue un fallo suyo mientras se le paraba. Si no consta (es de antes, o el tope
  no pudo preguntar cómo estaba), se deduce de lo que duró. A uno despertado con `claude attach` desde fuera de ManAgents no se
  le nota. La lista de agentes lo lleva en `paro` (`informe.por_que_paro`), y la web y la aplicación ponen la frase: el tope, desde
  el panel, un fallo suyo (con Claude Code, su estado `failed`; con OpenCode, lo que apuntó systemd) o que no consta. Son dos
  ficheros pequeños por agente parado en cada consulta, y ninguna orden; si algo falla al mirarlo, no consta.
- **Se apunta antes de lanzarlo.** El identificador de una sesión de Claude Code solo se sabe después, así que primero se
  escribe `agentes/<proyecto>-<worktree>.lanzando.json`, con su tarea y sus ficheros; si no se puede, no se lanza. Con el
  agente en marcha pasa a su apunte. Si ManAgents se cierra entre medias o falla la escritura, lo completa la primera
  consulta en la que sale un agente sin apunte en esa rama. Si ya está parado, su sesión sale con la carpeta del repo: la rama
  la dice entonces su transcripción, y si no consta no se le atribuye a ninguno, porque dos tareas que empiezan igual comparten
  el nombre de la sesión. Por sí solo no es un agente ni impide lanzar la tarea: el
  siguiente lanzamiento lo cambia. Si el lanzamiento falla se quita, salvo que haya quedado un agente en la lista o que la
  orden se cortara por tiempo, que puede salir después.
- **Si la orden de parar falla o no contesta a tiempo**, manda cómo está el agente, que se mira durante 5 segundos. Si se
  ha parado, vale como cualquier parada. Si sigue en marcha, se deshace el apunte, se le sigue vigilando y se dice que no se
  pudo. Si no se puede saber, se dice así: el apunte se queda, porque es verdad que se pidió, y se le sigue, para que el aviso
  saque de dudas.
- **Si no se puede leer** su apunte o lo que dejó el agente, hay informe igual: dice qué fichero es, qué le falta y, si se
  paró, que no consta quién lo hizo. Lo apunta en su cabecera (`falta`) y se rehace en la siguiente consulta, con la entrada de la
  bitácora, hasta que esté entero; mientras tanto no se puede conservar. Un apunte roto no se arregla solo: ese informe se queda
  como está y sí se conserva.
- **Si no se puede leer `Bitacora.md`**, también hay informe: dice que no se sabe si tiene su entrada, y por qué, y se
  rehace igual. No es lo mismo que no tenerla, ni que no haya bitácora, que entonces se crea: una que no se puede leer no se
  reescribe.
- **Si no se puede leer `Tareas.md`**, lo mismo: dice que no se sabe cómo está la tarea, y por qué, y no que ya no esté. Si se
  fusiona entonces, la tarea la marca la persona, y se le dice.
- **Si lo que no se puede leer es el propio informe**, se dice cuál es. Un borrador se compone otra vez si queda su sesión, sin
  guardarlo encima. Uno de la bóveda no se rehace ni se pisa; los agentes y las tareas salen igual.
- **Tope de tiempo.** 30 minutos por defecto (`tope_agente`). Lo vigila systemd, así que se cumple
  aunque el panel esté cerrado. Si no se puede poner el tope, aunque sea porque systemd falta o no contesta, el agente se
  para; y si no se deja, el error dice que sigue trabajando y con qué orden pararlo. Que esa orden se corte no dice que siga: se
  mira cómo está.
- **Ni un momento sin tope.** El tope de Claude Code va por el identificador de la sesión, que solo se sabe con el agente ya en
  marcha. Por eso antes de lanzarlo se pone uno provisional, y si no se puede, no se lanza. Se quita cuando el agente tiene el suyo
  o consta que no lo hay. Se queda si ManAgents se cierra entre medias, si la orden de lanzar se corta o no dice qué sesión
  abrió, o si el agente no se deja parar. Al cumplirse, busca una sesión en segundo plano con ese worktree **y** ese nombre, y la
  para si sigue en pie y no tiene ya el suyo; si `claude` no contesta, insiste unos diez minutos. Lo mismo si hay una con ese
  nombre y el proceso caído: hasta que Claude Code lo levanta no se sabe cuál es. Cada lanzamiento tiene el suyo, así que dos
  ManAgents no se lo quitan. No se espera a que ManAgents vuelva a abrirse, porque puede no volver.
- **Controles.** Si el proyecto tiene activadas las [reglas](diseno-reglas.md), el agente de Claude Code las lleva
  con `--settings`; el de OpenCode solo encuentra los ganchos de git.
- **Órdenes aisladas.** Las del agente de Claude Code solo pueden escribir en lo que necesita, y no llegan a sus controles ni al
  panel; a cambio, no tiene `docker` ni `gh` ([cómo](diseno-reglas.md#el-agente-autónomo-aislado)). El de OpenCode va en una unidad de
  systemd con el disco en solo lectura.
- **Revisión humana.** Nada del agente llega a la rama principal sin que la persona lo apruebe en «Cambios», y aun así
  tiene que pasar la CI ([cómo](#aprobar-y-fusionar)).
- **Si no se puede preguntar cómo van.** La página y la aplicación dejan lo último que se supo y siguen preguntando; al
  tercer fallo seguido lo dicen, con el motivo. Si nunca ha contestado, lo dicen al primero, no ofrecen lanzar y desde el
  tercero preguntan una de cada cinco veces.
- **Si solo falla una herramienta**, se ven los agentes de la otra y se puede con ellos, y lo de arriba vale solo para la que
  falla. Con la lista a medias no se decide nada: ni se lanza otro (el de esa tarea puede ser de la que no contesta), ni se
  borra el proyecto, ni se da por acabado al que no sale. `/api/agentes` solo la da así con `parcial=1`, con los `fallos`
  de cada herramienta; sin eso contesta con un error, para que una aplicación de antes no la tome por entera.
- **La herramienta que no está instalada no cuenta.** No es un fallo: la lista de las demás está entera, se lanza con ellas y
  la suya no se ofrece. Se mira en cada consulta, así que instalar o quitar `claude` se nota sin reiniciar (OpenCode solo se busca
  al arrancar). «No está» es que su programa no aparece; si aparece y no se deja ejecutar, falla o tarda, es un fallo, como arriba.
  Lo que dejó no se pierde:
  - Los agentes de OpenCode son unidades de systemd, y se listan y se paran igual sin el programa, también si no se puede usar
    por faltarle el modelo. Adjuntarlos no se puede.
  - A Claude Code hay que preguntarle. Sin él, los que lanzó ManAgents salen de su apunte, mientras siga su worktree, con el
    estado desconocido y cómo quitarlos a mano; su tarea sigue ocupada. Si a alguno le corre el tope puede estar en marcha, y el
    proyecto no se borra; si no, se avisa. Las sesiones en segundo plano que abriera la persona no constan en ningún sitio.
  - Sin ninguna instalada no hay error ni agentes; al pedir lanzar uno se dice qué falta.
- **Una consulta para todos los proyectos.** `claude agents` da las sesiones de todos, así que no se lanza una por proyecto y
  por página (`agentes.ListaCompartida`): quien pregunta con otra a medias se queda con esa, y a las páginas, la aplicación y los
  avisos, que solo miran, les vale además la que acabó hace menos de 2 s. Con cuatro proyectos con un agente y tres pestañas eran
  unas 100 por minuto y quedan en 22. Lo que decide algo (lanzar, parar, borrar, fusionar) pregunta siempre. Una
  orden de ManAgents, acabe como acabe, o adjuntarse, tira lo recordado y la consulta a medias deja de valer para quien llegue después.
  Un fallo llega a todos los que esperaban y no se recuerda.
- **Si se ha lanzado uno y no se puede leer cómo queda la lista.** Un fallo no vuelve a ofrecer lanzar en su tarea: se espera a
  que llegue la lista entera, y manda ella; con una a medias se sigue esperando. En la aplicación, al tercer fallo seguido se
  vuelve a ofrecer, para no dejarlo bloqueado; al pulsarlo, el servidor mira antes si la tarea ya tiene agente.

Cada herramienta lo hace a su manera. Con Claude Code es una sesión en segundo plano (`claude --bg -w`)
y un temporizador que ejecuta `claude stop`. Con OpenCode es una unidad de systemd con el tope incluido
y todo el disco en solo lectura, salvo lo que el agente necesita
([detalles](herramientas/opencode.md)).

### Adjuntar

«Adjuntar» abre la sesión del agente en una pestaña del panel, para contestarle o seguir con él; si ya tiene una, lleva a
ella. El botón de al lado la abre en la terminal externa.

- **Cerrar la pestaña no lo para**, y por eso no pide confirmación. Con Claude Code la pestaña es `claude attach`: Ctrl+Z
  también sale y deja al agente en marcha. La de OpenCode solo se abre cuando el agente ha acabado y es la propia sesión, así
  que cerrarla sí la acaba y se confirma como las demás.
- **El tope es para quien trabaja sin nadie delante.** Al adjuntar uno de los que lanza ManAgents empieza de nuevo, y se le
  pone si ya no tenía: uno parado despierta sin ninguno. Con la pestaña abierta se renueva cada 30 segundos y, al cerrarla,
  una última vez. Si no se puede poner, no se abre. Para renovarlo se pone otro temporizador y después se quita el de antes, sin
  un hueco sin tope; si ManAgents se cierra, el último sigue contando.
- **Parado mientras esperaba una respuesta**, al abrirlo Claude Code lo da por trabajando hasta que se le contesta. Si está
  quieto y su transcripción dice que el turno acabó, ManAgents lo enseña como «Espera una respuesta».
- **«En vivo»** enseña lo que hay en su transcripción: contexto, modelo y skills. El agente no lleva los ganchos, así que no
  salen los archivos que toque desde entonces: están en sus cambios. Con OpenCode, el contexto, el modelo y los archivos salen
  de su base, y los dos primeros se vuelven a leer cada 5 segundos.
- **No se borra** con su pestaña abierta.

### El informe

El informe permite saber qué hizo un agente sin fiarse de lo que cuenta. Lo escribe ManAgents y tiene
dos partes:

- **Lo que mide ManAgents**, de la transcripción, de git y de la bóveda: cómo acabó, cuánto duró y
  costó, qué órdenes ejecutó y cuáles fallaron, commits y ficheros de su rama, lo que dejó sin commit,
  lo que escribió fuera de su sitio, las órdenes que parecen ir contra las reglas y los commits que
  firmó como herramienta, que las reglas le piden no firmar. Es un aviso: no impide nada.
- **Lo que afirma el agente**, cotejado. Cada afirmación llega con su prueba, una orden que ejecutó o un
  commit de su rama. ManAgents la busca y marca ✓ si la orden acabó con código 0 o el commit está en la
  rama, ✗ si la orden acabó con otro código y — si no hay prueba.

El informe dice «acabó con código 0» y no «salió bien», porque no es lo mismo: en una tubería, por
ejemplo, solo cuenta el código de la última parte. Un `grep` sin coincidencias o un `diff` con diferencias
acaban con código 1 y Claude Code no los da por error: salen con ✗ y con lo que Claude Code apuntó, porque
puede ser justo lo que el agente afirma (que algo no está) o lo contrario, y eso lo decide quien lee. Al final enumera lo que no puede ver, como el
trabajo de los subagentes.

Una sesión parada por el tope puede haber terminado antes su turno. El panel lo comprueba en la
transcripción para distinguir «Ha terminado» de «Parado sin acabar».

### Los cambios de su rama

En la ventana del informe, «Cambios» enseña los ficheros que cambió el agente y, al abrir cada uno, sus líneas. Las líneas
son solo para leer; encima va el botón de aprobarlas.

- **Qué se compara.** El commit del que salió la rama con el último del agente. Mientras trabaja se miran cada vez; cuando
  acaba son los que apuntó su informe, para que los dos digan lo mismo. Los commits posteriores y los ficheros que dejó
  sin commit se cuentan, pero no se enseñan.
- **Si no se puede leer su informe.** Mientras trabaja, el borrador no hace falta. Si es el de la bóveda, salen los commits de
  su sesión o, sin ella, los del borrador, y se avisa de que pueden no ser los que apuntó, con el fichero y el motivo; mientras
  tanto no se aprueban. Si no hay de dónde sacarlos, el error dice qué fichero es.
- **Quién lo interpreta.** El servidor (`managents/cambios.py`), para que la web y la aplicación enseñen lo mismo. Las
  líneas se piden fichero a fichero: uno enorme no deja fuera a los demás. De cada uno salen 2000 líneas como mucho.
- **Sin sorpresas de git.** Las opciones de cada orden mandan sobre la configuración de la persona y del repo: no se
  ejecutan ni `diff.external` ni `textconv`.
- **Lo invisible se ve.** Los caracteres de control y los que cambian el orden de lectura salen con su código, porque
  con ellos un cambio puede parecer otro.

El informe lleva en su cabecera los dos commits (`base` y `punta`), no el diff: la bóveda no copia el repo. Por eso los
cambios de un informe conservado se ven aunque se borre la rama, mientras git tenga esos commits. Uno conservado antes de
la versión que los apunta solo los enseña si su agente sigue en la lista.

### Aprobar y fusionar

«Aprobar y fusionar», en «Cambios», se pulsa una vez y se confirma sabiendo qué va a pasar. Lo que se aprueba es un commit,
el que se está viendo. Lo demás lo lleva el servidor (`managents/fusion.py`): sube la rama, abre la PR, espera a la CI y
fusiona. Si algo lo impide no fusiona: la PR queda abierta, la tarjeta del agente dice por qué, sale un aviso de escritorio
y «Volver a intentarlo» sigue con la misma PR sin aprobarla de nuevo.

- **Cuándo se puede.** El agente ha terminado y su rama tiene commits, sin nada posterior a su sesión ni sin commit: lo que
  se aprueba es lo que se ve entero. Si la rama ya no está en ese commit, 409.
- **Qué exige.** Todas las comprobaciones de la PR en verde, no solo las obligatorias, y ninguna ejecución abierta de ese
  commit: un trabajo que depende de otro no sale en la PR hasta que el otro acaba. Cancelada no es verde, pero si otra
  ejecución posterior de su flujo la repite sobre ese commit vale lo que diga esa, y mientras corre se espera. Con la
  [puerta local](diseno-reglas.md#la-puerta-local-de-fusión) vale lo que ella pide.
- **Solo lo aprobado.** Se fusiona con `--match-head-commit`. Otro commit en la PR la para, salvo la mezcla con la rama
  principal que hace GitHub al ponerla al día, y entonces la CI empieza otra vez. Tampoco se sube la rama si sale de
  commits que aún no están en GitHub: la PR llevaría más de lo que se ha visto.
- **Sin CI.** Si la rama no trae flujos y tras 3 minutos no sale ninguna comprobación, se fusiona; la confirmación lo avisa.
  Si los trae y no corre ninguno, se para.
- **Sin GitHub.** Se mezcla en la carpeta del proyecto, solo si está en `main` o `master` y sin cambios; si hay conflictos, se
  deja como estaba. Tiene que constar que ningún remoto va a GitHub, se llame como se llame, o que `origin` es de otro
  servidor: un alias de SSH se resuelve con `ssh -G`, y si no se puede saber adónde va, no se fusiona.
- **Qué servidor es GitHub.** github.com, los `*.ghe.com` y, como GitHub Enterprise puede estar en cualquier dominio, los que
  tengan cuenta en `gh`. A los demás, salvo los conocidos (GitLab, Bitbucket…), se les pregunta por su API sin mandarles nada:
  si contestan con cabeceras `X-GitHub-…` es un Enterprise y se pide `gh auth login`; si no contestan, no se sabe y no se fusiona.
  Un servidor propio que no sea de GitHub tiene que estar a la vista para mezclar en local.
- **A quién se le pide.** Cada orden de `gh` nombra el servidor. Sin él, `gh` no mira el remoto y va a github.com, a `GH_HOST` o al
  único en el que tenga cuenta, donde puede haber otro repo que se llame igual.
- **Por qué remoto.** `origin` si va a GitHub; si no, el elegido con `gh repo set-default`, o el único que haya de GitHub
  cuando no hay `origin`. Con varios repos y ninguno elegido, no se fusiona y se pide elegir.
- **Lo que tarda.** El estado se guarda en `fusiones/`, en la carpeta de datos: con ManAgents cerrado no avanza, y al
  abrirlo sigue por donde iba. A la hora sin acabar, se para y se dice. Un corte de red se reintenta sin avisar, y cualquier
  otro fallo que no se esperaba también, diciéndolo en la tarjeta; si pasa una hora seguida sin que nada salga, se para con lo
  que dijera la última orden. Solo cuenta el tiempo en que se estaba intentando: ni con el equipo suspendido ni con ManAgents
  cerrado. Tampoco se espera más de una hora a que GitHub ponga la PR al día.
  Corte es solo lo que se arregla solo (sin conexión, 408, 429 o 5xx); si falta permiso (403) o falla el certificado, se para con
  lo que diga git. Se le pide en inglés: traducido no se reconocería. Y sin preguntar nada: `ssh` lo haría en la terminal desde
  la que se abrió ManAgents, y esperar una respuesta que nadie ve pasaría por un corte.
- **Dejarla.** «Dejar de fusionar», en la tarjeta, vale en cualquier momento, también sin red, y permite borrar el agente o el
  proyecto. Si hay una orden en marcha se espera a que acabe y no se empieza ninguna más. La rama y la PR se quedan. Si ya se
  le había pedido a GitHub que fusionara, puede que entre igual, y se dice. «Volver a intentarlo» sigue con la misma PR.
- **Quién la lleva.** Con dos ManAgents abiertos, uno solo a la vez.
- **Al fusionarse.** Hace `git fetch`, conserva el informe y marca la tarea, y solo entonces se da por fusionado: la web y la
  aplicación releen las notas una vez, al verlo. Si se cierra ManAgents entre medias, lo termina al volver a abrirlo. La
  carpeta de la persona no se toca. No borra la rama ni el agente.
- **Qué se publica.** El título y el texto de la PR son los asuntos de sus commits, nada de la bóveda, que es privada.

### Conservar y borrar

Al terminar el agente, su informe queda como borrador en los datos de ManAgents. **«Conservar»** lo lleva
a `Informes/`, en la bóveda, junto con el registro de lo que hizo; desde entonces no cambia. No marca la
tarea ni toca la rama.

**«Borrar»** quita la sesión, su worktree, su conversación y su borrador; lo conservado se queda. Se niega si
la rama tiene commits que no están en ninguna otra o si el worktree tiene cambios sin commit, para no
perder trabajo.

### Comportamiento de Claude Code que condiciona el diseño

- `claude --bg` se niega a arrancar en una carpeta cuyo aviso de confianza no se ha aceptado, y la
  confianza no se hereda de la carpeta superior. Hay que haber abierto `claude` allí alguna vez.
- `claude` no rechaza al arrancar un modelo que no conoce: falla después. De ahí la lista cerrada.
- La sesión de un agente tiene como carpeta su worktree. Por eso el panel pide todas las sesiones en
  segundo plano y filtra las del proyecto.
- `claude logs` devuelve la pantalla con sus códigos de terminal. El registro del panel sale de la
  transcripción.
- `claude rm` puede necesitar el servicio de fondo de Claude Code y no lo arranca. Si contesta que no
  está disponible, lo arranca ManAgents y vuelve a intentarlo.

## Coste y cuota

**Libro de coste** (`~/.local/share/managents/libro.jsonl`). Las herramientas borran sus registros (Claude
Code, a los 30 días) y las conversaciones se pueden borrar a mano, así que ManAgents anota lo que costó
cada sesión que llega a ver. Es un fichero al que solo se añade y, de cada sesión, vale el máximo
anotado. Incluye el gasto de los agentes autónomos. De Codex solo hay tokens, sin precio.

**Cuota.** En el modo sesión, una franja enseña el consumo de la herramienta que se está viendo:

| Herramienta | Qué enseña | De dónde sale |
|---|---|---|
| Claude Code | Porcentaje usado de la ventana de 5 horas y de la semanal | La línea de estado que ManAgents pone en sus sesiones; solo con suscripción Pro o Max |
| Codex | Lo mismo | Sus registros locales |
| OpenCode | Tokens y dólares de las últimas 5 horas; no tiene cuota propia | Su base de datos local |

Una ventana cuyo reinicio ya pasó se muestra sin datos: su porcentaje ya no es el actual.

## Interfaz

La **cabina** ocupa una sola pantalla. A la izquierda, qué es el proyecto, «Nueva sesión», por dónde
seguir, los servicios y los agentes; en el centro, una escena 3D y la lista de sesiones; a la derecha,
tareas, bitácora y ficha; arriba, los proyectos y el buscador. «Por dónde seguir» es el punto «Seguir
por» de la última entrada de la bitácora, entero y con lo que Markdown pinta dentro de él (una lista, otro
párrafo, código), como una tarea; o, si no lo hay, la primera tarea abierta.

**La escena** (`managents/web/escena.js`, con three.js) es otra vista de la lista de sesiones. El proyecto
es un astro y sus sesiones lo orbitan:

| En la escena | En la sesión |
|---|---|
| Distancia al centro | Contexto que arrastra |
| Anillo dorado | Umbral de aviso |
| Tamaño del planeta | Coste |
| Color | Ligera o pesada |

Con `/clear` la sesión de Claude Code es otra, pero el planeta sigue siendo el mismo: hay uno por hilo, con el
contexto de su sesión más reciente y el coste de todas. El hilo sale de lo que Claude Code apunta al empezar cada
registro (`derived-from`). La lista de sesiones va igual, una fila por hilo, y el número que acompaña a cada
proyecto en la cabecera es el de sus hilos.

El relieve se genera con sombreadores, sin imágenes. La escena no es imprescindible: sin WebGL se oculta
y el panel funciona igual, con «reducir movimiento» no se anima y, si el equipo va justo, baja sola de
resolución. `?escena=no` la apaga y `?escena=plana` la pinta sin posproceso.

**Estilos.** Son de Tailwind. Se compilan con `npm run css` y el resultado, `managents/web/estilo.css`, se
guarda en el repo: el panel no compila nada al arrancar. La tipografía es Outfit, elegida por
legibilidad a tamaños pequeños y por encajar con la escena; se agranda un 8 % porque sus minúsculas son
bajas.

**Barras de desplazamiento.** Todas son una píldora del color de la niebla, más clara con el ratón encima y dorada al
arrastrarla. Las de los proyectos y las sesiones abiertas, en la cabecera, salen debajo de las fichas en cuanto no caben, y
se quedan a la vista: son propias (`barra.js`), porque la del navegador ocuparía alto y movería las fichas, o se
escondería. Las demás son las del navegador; Firefox solo deja elegir el color, sin el cambio al pasar o arrastrar.

**Tamaño de letra.** 16 px lo que se lee (`text-sm` o sin clase) y 14 px, como poco, lo secundario: rótulos,
fechas, cuentas y botones (`text-xs`). Los únicos por debajo son los rótulos de la órbita, 12 px en un hueco
estrecho. `tests/test_letra.py` falla si algo baja de ahí. Ninguna norma fija un mínimo (las WCAG piden que
el texto se pueda ampliar al 200 %), así que sale de lo que recomiendan otras fuentes:

| Fuente | Qué dice |
|---|---|
| [USWDS](https://designsystem.digital.gov/components/typography/) (gobierno de EE. UU.) | 16 px efectivos para casi todo; menos, solo con moderación (tablas, pies, controles) |
| [GOV.UK](https://design-system.service.gov.uk/styles/type-scale/) | 19 px el texto y 16 px el pequeño, el menor de su escala |
| [Section 508](https://www.section508.gov/develop/fonts-typography/) | 15 o 16 px en la web; un texto seguido de menos de 9 pt (12 px) es una barrera |
| [Material Design 3](https://github.com/material-components/material-web/blob/main/tokens/versions/v0_192/_md-sys-typescale.scss) | Texto de 16, 14 y 12; etiquetas de 14, 12 y 11 |
| [Apple](https://developer.apple.com/design/human-interface-guidelines/typography) | iOS, 17 pt y 11 de mínimo; macOS, 13 y 10 |
| [Lighthouse](https://developer.chrome.com/docs/lighthouse/seo/font-size) | Menos de 12 px es demasiado pequeño en un móvil (auditoría retirada en la versión 13) |
| [Legge y Bigelow, 2011](https://doi.org/10.1167/11.5.8) | Se lee a la velocidad máxima desde 0,2° de altura de la «x» |

La raíz es `100%`, no píxeles: así cuenta el tamaño que la persona tenga puesto en su navegador. La separación
(`--spacing`) va aparte de la letra.

## Avisos de escritorio

Para dejar trabajando a los agentes y las sesiones sin volver a mirar cada rato. Los pone el proceso `managents`
(`managents/avisos.py`) y no la ventana: así llegan con la ventana oculta o cerrada, y también a quien usa la web. Con
«Salir» se paran, y con ellos el aviso de un agente que siga trabajando.

| Cuándo | De dónde sale |
|---|---|
| Un agente lanzado por ManAgents termina, espera respuesta o se para sin acabar | `VigiaDeAgentes`: al arrancar da una vuelta por todos los proyectos, sin avisar; después pregunta cada 6 s solo por los que tienen alguno sin acabar (30 s si todos esperan). Al proyecto que no contesta en la primera vuelta, o en el que falla una herramienta, se le vuelve a preguntar a los 6 s, a los 12… y como mucho cada 5 minutos, hasta que conteste; del agente que ya ha acabado para entonces no se avisa, porque no se sabe si fue antes de arrancar |
| Una sesión pide permiso o hace una pregunta con opciones | El gancho `Notification`, que Claude Code lanza si nadie contesta en unos 6 s. En OpenCode los cuenta el plugin de «En vivo» |
| Una sesión acaba un turno de más de un minuto | `Seguimiento`, desde lo último que hizo la persona: contestar a una pregunta vuelve a empezar la cuenta |
| Un turno se corta por un error o por el límite de uso, dure lo que dure | El gancho `StopFailure`, que Claude Code lanza en vez de `Stop`. El de un subagente (trae `agent_id`) no cuenta: la conversación sigue |

- **No se avisa** de la sesión que se tiene delante con la ventana activa, ni del agente que para la persona
  o cuya pestaña se está mirando. Cada ventana
  dice qué sesión mira (`POST /api/mirando`) al cambiar, cada 5 s y al cerrarse; si muere sin decirlo, se olvida a los 15 s.
- **Uno por sesión o agente**: antes de poner el siguiente se quita el anterior. No se sustituye con `--replace-id`: si
  Plasma ya lo había retirado de la pantalla, cambia el del historial y el nuevo no se ve.
- **Qué dice**: qué ha pasado y en qué proyecto, el título de la tarea o de la sesión, y un detalle: cuánto ha trabajado y
  cuántos archivos ha cambiado, qué clase de permiso pide o qué clase de error lo ha cortado. Nunca lo que se ha escrito dentro, ni la orden ni la pregunta:
  un aviso puede verse con la pantalla compartida. Si dos herramientas piden permiso a la vez, no dice cuál.
- **Se ponen con `notify-send`** (libnotify). Si falta, la campana lo dice y lo demás funciona igual; uno anterior a la 0.8
  avisa sin botón. Cada aviso es un proceso que espera a que se pulse.
- **«Abrir»** ejecuta `managents-escritorio --ver-terminal=…` o `--ver-proyecto=…`, con el testigo de activación que da el
  escritorio: sin él, Wayland no deja que la ventana se ponga delante. Si ya hay una abierta, va ahí; si no, se abre ahí.
  Sin la aplicación instalada no hay botón.
- **La campana** de la cabecera los apaga, y se recuerda en `~/.local/share/managents/avisos`. La demostración no avisa.

Que avisara la ventana (`gio::Notification`) dejaría sin avisos con ella cerrada y a la web; que avisara cada sesión con su
gancho no permitiría saber si se está mirando ni sustituir el anterior.

## Idiomas

ManAgents está en español y en inglés. Hay un solo idioma para todo: la página, los errores, la terminal,
las notas nuevas, los encargos a los agentes y sus informes. Al arrancar es el del sistema (como gettext:
`LC_ALL`, `LC_MESSAGES`, `LANG` y `LANGUAGE`) o el inglés si no hay textos en ese; si se elige otro en la
cabecera, queda en `~/.local/share/managents/idioma` y manda en los siguientes arranques.

- **El texto en español es la clave.** En el código se escribe `t('Nueva sesión')`, igual en Python y en la
  página, y `managents/textos/en.json` da su traducción. Los textos largos (plantillas de notas, encargos)
  están enteros en `managents/textos/<idioma>/`. Una prueba saca los textos del código y falla si a un idioma le
  falta uno, le sobra o no tiene los mismos huecos.
- **La página recibe el catálogo antes de pintar**, en `/textos.js`. Cambiar de idioma la recarga: las
  terminales viven en el servidor y siguen abiertas.
- **Lo que ManAgents busca no se traduce**: los nombres de los ficheros de la bóveda, las claves de sus
  cabeceras, `#auto`, `#revisar` y las claves de `config.json`. Los campos de la bitácora sí («Seguir por»,
  «Next step»), y al leerlos valen los de cualquier idioma: cambiarlo no deja atrás las notas de antes.
- **Las notas tampoco se traducen**: cada uno las escribe en su idioma. La única excepción es la frase que
  sale bajo el nombre del proyecto: si la ficha trae `resumen_en` (o el código de otro idioma), se ve esa
  al elegirlo; si no, `resumen`.
- **Un informe en borrador se rehace** si se abre en otro idioma; uno conservado ya no cambia.

Añadir otro es su línea en `managents/idioma.py`, su catálogo, sus textos largos y su demostración.

## Seguridad

- El servidor escucha solo en `127.0.0.1`.
- Cada arranque crea una llave aleatoria, que toda la API exige en la cabecera `X-ManAgents-Token`. Viaja
  en el fragmento del enlace (`#t=…`), que el navegador no envía al servidor; la página la guarda en
  `sessionStorage` y la borra de la dirección.
- Se rechaza cualquier petición con un `Host` o un `Origin` que no sea el del propio panel.
- La API recibe proyectos, identificadores y acciones, y los busca entre lo que el servidor conoce. La
  única entrada libre son las pulsaciones hacia una terminal que abrió el panel
  ([por qué](diseno-sesion-en-navegador.md#seguridad)).
- Para que la aplicación de escritorio lo encuentre, el servidor apunta su puerto y su llave en
  `$XDG_RUNTIME_DIR/managents/panel.json`, que solo lee esta cuenta, y lo vacía al parar. Otro proceso de la misma
  cuenta puede leerlo, como ya podía leer la llave del navegador: por eso el panel no deja aflojar las reglas. El
  agente de OpenCode, que trabaja aislado, no ve esa carpeta. La demostración no se apunta.
- Los ficheros estáticos son una lista cerrada que se lee al arrancar; tras cambiar la web hay que
  reiniciar `managents`. La política de contenido solo admite recursos propios.
- El Markdown de la bóveda se muestra escapado.

## API

Todas las rutas de `/api/` exigen la llave. Las de la terminal están en el documento de la sesión.

| Ruta | Para qué |
|---|---|
| `GET /api/proyectos`, `GET /api/proyecto?nombre=` | La lista y el detalle de un proyecto |
| `POST /api/tarea`, `POST /api/archivar` | Marcar una tarea; archivar las hechas |
| `GET /api/archivadas?nombre=` | Las tareas ya archivadas, con su fecha |
| `POST /api/sesion`, `POST /api/ficha` | Abrir o reanudar una sesión; crear la ficha |
| `POST /api/notas` | Abrir la ficha con la orden de `editor`; si es un enlace, lo abre la página o la aplicación |
| `POST /api/borrar` | Borrar una conversación |
| `GET /api/baja?nombre=`, `POST /api/baja` | Qué se borraría de un proyecto y qué lo impide; borrarlo, con `confirmacion` |
| `GET /api/reglas?nombre=`, `POST /api/reglas` | Qué controles y qué reglas están puestos; activar los controles |
| `POST /api/regla` | Encender una regla apagada en ese proyecto |
| `GET /api/servicios?nombre=`, `POST /api/servicio` | Estado de los servicios; arrancar o parar |
| `GET /api/registro?nombre=&servicio=` | Registro de un servicio |
| `GET /api/agentes?nombre=[&parcial=1]`, `GET /api/agente?nombre=&id=` | Agentes de un proyecto; registro de uno |
| `POST /api/agente` | `lanzar`, `parar`, `adjuntar` (con `fuera`, en la terminal externa), `conservar`, `nombrar` (con `nombre`), `borrar` o, con el `commit` que se aprueba, `fusionar` |
| `GET /api/informe?nombre=&id=` (o `&fichero=`) | Informe de un agente, o uno guardado |
| `GET /api/cambios?nombre=&id=` (o `&fichero=`) | Ficheros que cambió un agente en su rama; con `&ruta=&base=&punta=`, las líneas de uno |
| `GET /api/textos` | El catálogo del idioma de ahora, para la aplicación de escritorio |
| `GET /api/cuota`, `GET /api/coste` | Cuota restante; coste por proyecto |
| `POST /api/idioma` | Cambiar el idioma y recordarlo |
| `GET /api/avisos`, `POST /api/avisos` | Si hay avisos de escritorio y si están encendidos; encenderlos o apagarlos |
| `POST /api/mirando` | Qué sesión tiene delante una ventana, para no avisar de ella |

## Configuración y ficheros

`~/.config/managents/config.json` es opcional. Una clave desconocida o mal escrita impide arrancar y el
mensaje dice cuál es. Hay un ejemplo en
[`managents/ejemplo/es/config.json`](../managents/ejemplo/es/config.json).

| Clave | Qué es | Por defecto |
|---|---|---|
| `boveda`, `proyectos` | Carpetas de las notas y de los repos | `~/Boveda`, `~/Projects` |
| `sesiones`, `codex`, `opencode` | Dónde guarda sus datos cada herramienta | Las suyas habituales |
| `cache`, `datos` | Lo que se puede regenerar y lo que se conserva | `~/.cache/managents`, `~/.local/share/managents` |
| `papelera` | La del sistema, a donde van los proyectos borrados | `~/.local/share/Trash` |
| `terminal` | Orden que abre la terminal externa; `{dir}` es el proyecto | Konsole |
| `editor` | Con qué se abre la ficha: un enlace (`"vscode://file{ruta}"`) o una orden (`["kate", "{ruta}"]`); `{ruta}` es la nota | Obsidian si está al arrancar; si no, no hay botón |
| `aviso_contexto` | Tokens a partir de los que una sesión es pesada | 150000 |
| `tope_resumen` | Caracteres del resumen de arranque | 7000 |
| `servicios` | Servicios de cada proyecto | Ninguno |
| `tope_agente` | Minutos que puede trabajar un agente | 30 |
| `modelo_agente` | Modelo que sale marcado al lanzar un agente | Ninguno |
| `herramienta`, `herramientas` | Herramienta por defecto; modelo y ejecutable de OpenCode | `claude-code`; lo detectado |

Un enlace de `editor` lleva la ruta codificada y lo abre quien tenga delante el panel; una orden la recibe tal cual y
la ejecuta el servidor, que nunca acepta otra del navegador. Con una orden se puede abrir también la carpeta,
`["code", "/ruta/de/la/bóveda", "{ruta}"]`, y un editor de terminal, que necesita la suya:
`["konsole", "-e", "nvim", "{ruta}"]`. No se usa `xdg-open` por defecto porque abre lo asociado a Markdown, que no
suele ser el editor de las notas. Tampoco se admiten enlaces `file:`, que el navegador no abre desde una página.

## Distribución

**Instalación.** El paquete se instala con pipx y no tiene dependencias. Necesita Python 3.11, la
primera versión con `termios.tcsetwinsize`, que usa la terminal del panel. La web, la demostración, los
textos de cada idioma y el plugin de OpenCode van dentro como datos; una prueba comprueba que no se quede fuera ningún fichero.

**Aplicación de escritorio.** Va aparte del paquete de pipx, que sigue sin dependencias. Es otra cara del mismo servidor:
se conecta al que esté en marcha o arranca uno con `managents --escritorio`, así que la web y la aplicación ven las
mismas sesiones. Se compila en `escritorio/` con Rust, GTK 4.14, libadwaita 1.5 y VTE 0.76 (las versiones de Ubuntu 24.04)
o posteriores.

- Copia el reparto, las medidas y los textos de la web. La ventana está en `ventana.rs` y cada parte en su fichero:
  `cabecera.rs`, `identidad.rs` (la columna del proyecto), `sesiones.rs` (el centro), `notas.rs` y `vivo.rs`. Las ventanas de
  encima parten de `dialogo.rs`: `alta.rs`, `baja.rs`, `reglas.rs` y `registro.rs` (registros, informes y, con `cambios.rs`,
  los de la rama de un agente). Los colores y tamaños, en `estilo.css`: la letra va un 8 % mayor que el número de la web
  porque allí la agranda `size-adjust`.
- Con la ventana estrecha ceden las columnas y la cabecera (`ventana.rs` · `estrecha`). Si la cabecera pide más ancho del que
  hay, GTK agranda todo el contenido y se sale por la derecha: por eso la cuota se queda en sus porcentajes, luego sobra
  el nombre, después la cuota entera y, por debajo de 750 px, la campana de los avisos. Lo que pide en cada corte lo mide una prueba de `cabecera.rs`.
- Las barras de desplazamiento llevan los colores de la web (`estilo.css`). La de las fichas de la cabecera es una
  `gtk::Scrollbar` aparte, puesta encima, que se ve siempre que no caben; las demás se esconden solas, como en cualquier
  aplicación de GTK. La terminal no tiene barra: se desplaza con la rueda.
- La escena (`escena.rs` y `escena.glsl`) llena la ventana por detrás de todo y centra el sistema en el hueco del visor, con
  la cámara, las semillas y los colores de la web. Bajo los paneles no pinta estrellas, porque GTK no desenfoca lo de detrás.
  Con poco alto se queda solo el cielo, y en el modo sesión no se pinta.
- La escena se apaga con el botón de su esquina, y se recuerda; con `--sin-escena`, solo esa vez. Sin ella la ventana la pinta
  el procesador, que gasta bastante menos memoria, y «En vivo» enseña un medidor plano en vez de la órbita. Quién pinta se
  decide al arrancar: si se arrancó apagada, vuelve al abrir otra vez. Si el equipo no da OpenGL, se sigue sin ella.
- Si la gráfica no llega, la escena se pinta con menos píxeles y se agranda (`escena.rs` · `Calidad`, `agrandar`). Baja con
  dos medidas malas seguidas, porque una puede ser de otro programa, y al volver a verse prueba un paso más arriba.
- La órbita en vivo (`orbita.rs`) lleva las medidas, la cámara y los ritmos de la web, pero la dibuja GTK, sin sombreadores
  propios. Lo caro no es dibujarla sino repintar la ventana: unas 30 veces por segundo si pasa algo y 12 si solo se mece.
- El reloj de las dos (`piezas.rs` · `dar_cuerda`) se para si no se ven y con «reducir movimiento», que GTK dice en dos
  ajustes: el de las animaciones y, desde la 4.22, uno propio.
- Apuntar a un planeta enseña su ficha y pulsarlo lo elige, también en la lista, y al revés. Al elegir otro proyecto, su
  sistema se va sin esperar a los datos, y los planetas del nuevo salen todos en 0,6 s, sean 5 o 50 (`escena.rs` ·
  `dar_paso`, `espera_de`).
- Buscar se hace en la aplicación, sin preguntar al servidor: filtra tareas, sesiones y planetas. «/» lleva al buscador, salvo
  en un campo o en la terminal, donde la tecla es suya; Escape lo quita y devuelve el teclado a la terminal si se venía de ella.
- Las notas se repintan enteras al cambiar una tarea, sin moverse de sitio ni soltar el teclado (`ventana.rs` ·
  `sin_moverse`). Una ventana suelta el teclado antes de cambiar lo que lleva dentro (`dialogo.rs` · `vaciar`): si no, GTK lo
  sigue dando por suyo del botón que ya no está y el campo nuevo no lo coge.
- Lo que está en marcha (servicios y agentes) lo lleva `ventana/marcha.rs`: pregunta cada 6 s, o cada 2,5 s con algo
  cambiando o un registro abierto, y solo repinta si la respuesta es otra. Pregunta por los dos a la vez y pinta cada uno al
  llegar, con el mismo tope que la web: 20 s para los servicios y 60 s para los agentes. Con la ventana minimizada o sin verse
  (`is_suspended`) no pregunta: de los avisos de escritorio se encarga ManAgents. Mandar algo empieza otra vuelta y deja sin efecto la que hubiera, para que una respuesta
  vieja no tape la nueva.
- Si al repintar desaparece el botón que tenía el teclado (el de arrancar, al arrancar), pasa al «Registro» de lo mismo.
- Al cambiar de idioma se vuelve a montar la ventana entera (`cambiar_de_idioma`), que se queda donde estaba. Las sesiones
  son del servidor y vuelven con la foto, como al abrirla.
- VTE contesta a las consultas que lleva la salida guardada de una sesión. `terminal.rs` tira esas respuestas hasta que ha
  leído la foto entera: si no, le llegarían a la herramienta como tecleadas.
- Las teclas y el tamaño de cada sesión salen por una cola con su hilo (`terminal.rs` · `Cola`): junta lo seguido y manda de
  uno en uno, así que llegan en orden sin parar la ventana. Una sesión nueva nace con el tamaño de su hueco, que se mide
  antes de abrirla con una terminal vacía (`medir_el_hueco`).
- Si se corta la conexión, antes de cada intento vuelve a leer dónde está ManAgents, y si es otro se pasa a él. Cerrar la
  ventana no para nada; «Salir» para el ManAgents que arrancó la aplicación, nunca el que arrancó la persona.
- GTK 4 deja las teclas muertas de Wayland al método de entrada del escritorio, y KDE sin IBus ni Fcitx no tiene: «´a»
  llegaba como «a». Al arrancar, si no hay ninguno, se le pide a GTK que las componga él (`main.rs`).
- La aplicación y el servidor llevan un número de contrato (`CONTRATO`, en `encuentro.py` y `encuentro.rs`), que va en el fichero
  de encuentro. Si no es el mismo, no se conecta y dice cuál hay que actualizar, también si cambia con la ventana abierta. Se
  sube en los dos al cambiar algo que el otro, sin actualizar, no entendería. No es la versión: la mayoría no lo cambian.
- Lo que se dice antes de dar con el servidor, o con uno viejo que no trae un texto, sale del `en.json` que va compilado
  dentro (`idioma.rs` · `DE_SERIE`).
- `escritorio/instalar.sh` pone el programa, el icono y la entrada del menú en la cuenta, sin `sudo`, y vale para la descarga y
  para el repositorio. La entrada se llama como la aplicación, que es como Wayland le pone el icono, y lleva la ruta entera.
  Al acabar avisa a KDE, que si no, no enseña el icono en lo que ya estaba abierto hasta volver a entrar.
- La descarga la hace la CI en Ubuntu 24.04 (`herramientas/ci/empaquetar.py`), con las licencias de lo que lleva dentro, y la
  prueba allí y en Arch abriéndola desde su entrada del menú y saliendo de ella (`comprobar_paquete.sh`). Para publicar una versión: subir la de
  `escritorio/Cargo.toml` y la de `pyproject.toml`, poner la etiqueta `v…` y publicar el borrador que deja `publicar.yml`.
- El último proyecto, la sesión que se veía y el ancho se guardan en `~/.local/share/managents/escritorio.json`.
- `managents-escritorio --demo` abre la demostración y la para al cerrar la ventana. Las pruebas que necesitan pantalla
  van aparte: `cargo test -- --ignored`.

**Demostración.** `managents --demo` monta en una carpeta temporal una bóveda, sesiones, costes y cuota
inventados. En lugar de Claude Code abre un programa que simula un turno, así que no gasta tokens ni
toca los datos reales. Usa el `config.json` de ejemplo cargado como uno de verdad: si deja de ser válido,
las pruebas fallan. Al salir para sus servicios y borra la carpeta.

**Integración continua.** GitHub Actions pasa las pruebas con Python 3.11 a 3.14 e instala el paquete
con pipx en la primera y la última. Después arranca la demostración instalada y compara con el repo cada
fichero de la web que sirve, y mira la página en los dos idiomas. Las acciones van fijadas por commit y el flujo solo tiene permiso de
lectura.

**Animaciones del README.** Enseñan la aplicación de escritorio, que es la cara principal, salvo la del panel web. Se graban
con la demostración ([receta](../herramientas/navegador/LEEME.md)), a 1440 × 900 para que el texto se lea nítido. Son WebP animados: GitHub no reproduce en el README un
vídeo guardado en el repo, y en GIF pesarían el triple.

**Cabecera e idiomas del README.** Está en más idiomas que el panel: los que no son español ni inglés citan los
botones en inglés. El rótulo y las píldoras de idioma son SVG que dibuja `herramientas/readme/cabecera.py`, que
explica cómo añadir otro.

## Limitaciones

- Solo se ha probado en Linux. Los servicios y el tope de los agentes necesitan systemd de usuario.
- No está pensado para usarse desde otra máquina.
- En la pestaña de un agente, ← lleva a la lista de sesiones en segundo plano de Claude Code, con las de todos los proyectos.
- A un agente ya terminado se le puede encargar más desde su pestaña, pero al acabar no sale un aviso de escritorio.
- El formato de los registros de Codex sale de fuentes de la comunidad y no se ha contrastado con una
  cuenta real.
- Las integraciones dependen de opciones y formatos que cambian entre versiones de cada herramienta.
