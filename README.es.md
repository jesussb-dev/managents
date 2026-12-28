<h1 align="center"><img src="docs/imagenes/cabecera.svg" alt="ManAgents" width="100%"></h1>

<p align="center"><strong>Todos tus proyectos y sus agentes de programación, en una pantalla</strong></p>

<p align="center">
  <a href="README.md"><img src="docs/imagenes/idiomas/en.svg" alt="English" height="32"></a>
  <a href="README.es.md"><img src="docs/imagenes/idiomas/es-actual.svg" alt="Español" height="32"></a>
  <a href="README.fr.md"><img src="docs/imagenes/idiomas/fr.svg" alt="Français" height="32"></a>
  <a href="README.de.md"><img src="docs/imagenes/idiomas/de.svg" alt="Deutsch" height="32"></a>
  <a href="README.pt.md"><img src="docs/imagenes/idiomas/pt.svg" alt="Português" height="32"></a>
</p>

Aplicación de escritorio para Linux con la que llevar varios proyectos con agentes de programación en la
terminal, como [Claude Code](https://claude.com/claude-code) y [OpenCode](https://opencode.ai). Reúne en una
pantalla de qué trata cada proyecto, sus tareas, sus sesiones, sus servicios y los **agentes autónomos** que
trabajan en él. Está en español y en inglés.

[Instalarla](#instalación) · [Probarla con proyectos inventados](#primeros-pasos) · [Usarla desde el navegador](#panel-web)

![La cabina: proyectos, sesiones según su contexto, tareas y servicios](docs/imagenes/cabina.webp)

*La cabina. Cada planeta es una sesión: cuanto más lejos del astro, más contexto arrastra. Tras un
`/clear` sigue siendo el mismo planeta.*

## Por qué

Una sesión larga con un agente gasta mucho: en un proyecto grande puede pasar de 500.000 tokens de
contexto, y reanudarla vuelve a enviarlos todos. ManAgents propone sesiones cortas que no empiezan de
cero:

1. **Abres una sesión** desde la aplicación y arranca con un resumen corto del proyecto: qué es, las tareas
   abiertas y por dónde seguir.
2. **Trabajas** en ella sin salir de la aplicación, viendo cuánto contexto lleva.
3. **La cierras** con `/bitacora`, que apunta lo hecho y el siguiente paso.
4. **Otro día abres una nueva**, en lugar de cargar con toda la conversación anterior.

El estado de cada proyecto se guarda en la **bóveda**, una carpeta de notas en Markdown que puedes abrir y
editar con Obsidian o con otro editor. Las notas son tuyas y se leen sin ManAgents.

## Cómo se hizo

ManAgents empezó como una herramienta personal para gastar menos tokens, y lo he programado usando Claude Code
como herramienta. De ese objetivo salieron las notas en Obsidian y la bitácora: cada sesión deja escrito lo que
hizo y la siguiente arranca desde ahí. Usado en su propio desarrollo, ese sistema me permitió hacer el proyecto
con una suscripción de 20 euros y pocas complicaciones.

La idea de la pantalla era que cada agente fuera un planeta y poder seguirlo todo desde un solo sitio. A partir de
ahí fui añadiendo funciones poco a poco, verificando los resultados y cuidando la calidad: hoy los cambios entran
en `main` por PR y con las pruebas en verde.

Las decisiones que más lo han marcado:

- **Notas en Markdown, no una base de datos.** Las herramientas de agentes ya usan Markdown para sus instrucciones,
  así que el agente lee el estado del proyecto sin intermediarios, y yo lo abro y edito con Obsidian. A cambio, no
  hay consultas ni validación como en una base de datos.
- **Cada proyecto, con lo suyo.** Cada uno tiene en la bóveda su ficha, sus tareas, su mapa y su bitácora, y sus
  reglas se activan aparte. Así el agente trabaja de forma distinta según el proyecto, y cada sesión lo afina.
- **Lo aprendido se queda, y lo comprobable se exige.** Al cerrar, `/bitacora` propone guardar en una skill cómo debe
  usar el agente una herramienta o hacer algo. Si lo acepto y un programa puede comprobarlo, añade también una regla,
  que aplican unos *hooks* deterministas: no depende de que el agente se acuerde.
  [Qué cubren y qué no](#reglas-que-se-cumplen).
- **Una aplicación nativa en Rust, además de la web.** Quien trabaja con modelos locales, por ejemplo desde
  OpenCode, necesita para ellos la memoria del equipo, y dejársela libre me parece importante. Con GTK no hace falta
  tener un navegador abierto.

## Qué hace

- **Proyectos y tareas.** Enseña la ficha, las tareas y la bitácora de cada proyecto, y por dónde seguir.
  Las casillas se marcan desde la aplicación.
- **Proyectos nuevos.** Con «+» creas la carpeta con git y sus notas. Si quieres, Claude te pregunta y
  completa la ficha y las primeras tareas. «Borrar proyecto…» manda la carpeta y las notas a la papelera del
  sistema.
- **Sesiones.** Lista las que ya tienes con su contexto y su coste, y avisa de las que pesan demasiado.
  Las abre y reanuda en una pestaña de la aplicación o en tu terminal. Las de una pestaña se ponen nombre según su
  trabajo, y con el lápiz les pones tú otro.
- **En vivo.** Junto a la sesión, enseña el contexto, los archivos y las skills que está usando.
- **Agentes autónomos.** Les encargas una tarea y trabajan solos, con límites y un informe de lo que
  hicieron. Ves los cambios de su rama y, si los apruebas, ManAgents abre la PR y la fusiona cuando pasa la CI.
- **Avisos de escritorio.** Te avisa cuando un agente acaba o espera una respuesta, y cuando una sesión pide permiso,
  pregunta, acaba un turno largo o se corta por un error o por el límite de uso, también con la ventana cerrada. Se
  apagan con la campana.
- **Reglas que se cumplen.** Lo que un programa puede comprobar se rechaza siempre igual, en vez de quedar en una
  instrucción que el agente puede pasar por alto.
- **Servicios.** Arranca, para y enseña el registro de lo que el proyecto necesita: docker compose o
  procesos como un backend o un frontend.
- **Coste y cuota.** Guarda lo gastado por proyecto, aunque borres las conversaciones, y enseña cuánta
  cuota llevas usada.

![Una sesión dentro de la aplicación, con los archivos y las skills que usa en vivo](docs/imagenes/sesion.webp)

*Una sesión en la aplicación. A la derecha, el contexto, las skills y los archivos que va tocando.*

La aplicación arranca ManAgents por su cuenta. Cerrar la ventana deja las sesiones abiertas, y siguen ahí al volver a
abrirla; «Salir» las cierra. Está escrita en Rust con GTK 4 y lleva su propia terminal (VTE), así que no necesita navegador.

### Las notas del proyecto

![La bitácora, la ficha y las tareas de un proyecto, el buscador y el archivado de tareas hechas](docs/imagenes/notas.webp)

*La bitácora, la ficha y las tareas salen de la bóveda. El buscador filtra tareas y sesiones, y lo que
marcas se guarda en tus notas.*

### Los servicios

![Arrancar la web de un proyecto, ver su registro y pararla](docs/imagenes/servicios.webp)

*Arrancar la web de un proyecto, ver su registro en directo y pararla.*

### Panel web

El mismo trabajo se puede hacer desde el navegador, por ejemplo donde no se pueda instalar la aplicación. La orden
`managents` arranca el panel y lo abre; se para con Ctrl+C:

```bash
managents                 # arranca en un puerto libre y abre el navegador
managents --no-abrir      # solo imprime el enlace
managents --puerto 8800   # en un puerto fijo
```

![Dos sesiones de proyectos distintos abiertas en pestañas, con las tareas de cada una](docs/imagenes/varias-sesiones.webp)

*Una pestaña por sesión, de cualquier proyecto. Mientras una trabaja puedes volver a la cabina o abrir
otra, y tener al lado las tareas del proyecto. Cada una se pone nombre según su trabajo; el lápiz lo cambia.*

La aplicación y el panel son dos caras del mismo servidor. Para usar las dos a la vez, arranca antes `managents`: la
aplicación se une a él y las dos enseñan las mismas sesiones. [Lo que cambia entre ellas](escritorio/PARIDAD.md) está al día.

Las imágenes están grabadas sobre la demostración (`managents-escritorio --demo`): los proyectos son inventados y los
modelos, simulados.

ManAgents escucha solo en tu equipo (`127.0.0.1`) y no llama a ningún modelo: navegar por él no gasta
tokens. Los gastan las sesiones y los agentes que abras.

## Agentes autónomos

Un agente autónomo toma una tarea y trabaja en ella sin que estés delante.

![Lanzar un agente sobre una tarea, seguir su registro, leer su informe, ver sus cambios y aprobarlos](docs/imagenes/agente.webp)

*Lanzar un agente, seguir su registro, leer el informe, ver sus cambios y aprobarlos. El modelo y GitHub están
simulados; el informe lo escribe ManAgents.*

Para usarlo:

1. **Marca la tarea** con `#auto` en `Tareas.md`. Van bien las pequeñas y cerradas, que se puedan
   comprobar y no necesiten una decisión tuya:

   ```markdown
   - [ ] Añadir una prueba para las fechas vacías del importador #auto
   ```

2. **Pulsa «Lanzar agente»** en esa tarea y elige con qué modelo.
3. **Lee su informe** cuando termine. La tarea habrá pasado de `#auto` a `#revisar`.
4. **Revisa su rama** en «Cambios», junto al informe, y pulsa «Aprobar y fusionar», si te convence.

Al aprobar, ManAgents sube la rama, abre la PR y la fusiona cuando todas sus comprobaciones están en verde. Lo hace con `gh`
y tu cuenta de GitHub. Después marca la tarea, conserva el informe y te avisa. Si algo lo impide, la PR queda abierta y el
aviso dice por qué. Con ManAgents cerrado no avanza; al abrirlo, sigue por donde iba. Hay dos casos sin CI, y la
confirmación los avisa: un repo de GitHub que no la tiene se fusiona sin ella, y uno que no está en GitHub se mezcla en tu
carpeta, si está en la rama principal y sin cambios pendientes.

«Adjuntar» abre la sesión del agente en una pestaña, para contestarle o pedirle algo más. Con Claude Code, cerrar la pestaña
no lo para, y su tope de tiempo vuelve a empezar. Con OpenCode solo se puede cuando el agente ha terminado, y cerrar la
pestaña acaba esa sesión.

Con Claude Code, abre antes `claude` una vez en la carpeta del proyecto y otra en la de la bóveda, y acepta
el aviso de confianza: sin eso se niega a lanzar el agente.

Cada agente trabaja con estos límites:

- Tiene su propio *worktree* de git y su rama, sin tocar tu copia de trabajo.
- Solo hay uno por tarea: para lanzar otro sobre la misma, borra antes el anterior.
- Tiene instrucciones de no hacer `git push`, ni mezclar, ni abrir una PR. De eso se encarga ManAgents, cuando lo apruebas.
- Se para al llegar a su tope de tiempo, 30 minutos por defecto, aunque cierres ManAgents.
- Si le falta una decisión, la deja escrita en la bitácora y termina.

El **informe** no es lo que cuenta el agente, sino lo que ManAgents comprueba en su sesión y en git: órdenes
que ejecutó y cuáles fallaron, commits, ficheros, duración y coste. Cada afirmación del agente sale marcada
según se haya encontrado o no su prueba. Con «Conservar» lo guardas en la bóveda.

Las **órdenes del agente van aisladas**: solo pueden escribir en su worktree, la bóveda, `/tmp` y las cachés. Con
Claude Code tampoco llegan a las reglas que lo vigilan; a cambio, dentro no funcionan `docker` ni `gh`, y si tu sistema no
puede aislarlo no se lanza. Evita descuidos, pero no es una frontera de seguridad: el agente sigue usando tu usuario.

## Reglas que se cumplen

Una skill es texto: el agente la lee y decide si le hace caso. ManAgents puede convertir en reglas las
instrucciones que un programa sabe comprobar. Se activan proyecto a proyecto y ningún modelo interviene:
ante la misma acción, la respuesta es siempre la misma.

| Control | Qué rechaza | Cuándo |
|---|---|---|
| Lectura obligatoria | Editar un tipo de fichero sin haber cargado su skill | Antes de editar |
| Órdenes y contenido | Una orden o una línea que incumple una regla | Antes de ejecutarla o escribirla |
| Git | Un commit que añade una línea que incumple una regla, también con `--no-verify` | Al mover la rama |

Los dos primeros son ganchos de Claude Code y valen también en sus subagentes y en el agente autónomo. El
de git vale para cualquier herramienta, OpenCode incluido, y convive con los ganchos que ya tenga el repo.
Al agente se le dice el motivo, para que se corrija solo. Si un control falla, la acción se bloquea.

Las reglas van en la bóveda, en `Agente/Skills/<skill>/reglas.json`, junto al `SKILL.md` de cada una:

```json
{
  "lectura": ["*.sql"],
  "reglas": [
    {
      "id": "fusion-con-commit",
      "tipo": "orden",
      "patron": "^gh pr merge(?!.*--match-head-commit)",
      "motivo": "Pasa --match-head-commit con el commit que pasó la CI.",
      "salta": ["gh pr merge 31 --squash"],
      "no_salta": ["gh pr merge 31 --match-head-commit c3f41cd"]
    }
  ]
}
```

`lectura` dice qué ficheros piden esa skill, que tiene que estar también en `~/.claude/skills/`. Cada regla
lleva un caso que debe saltar y otro que no: si no los cumple, no se activa nada. `tipo` es `orden` o
`contenido` (las líneas añadidas, en los ficheros que diga `ficheros`).

```bash
managents reglas activar MiProyecto           # pone los controles
managents reglas estado MiProyecto            # los que están puestos de verdad
managents reglas permitir fusion-con-commit   # una excepción, para una sola vez
managents reglas apagar fusion-con-commit     # deja de aplicarla en el proyecto de esta carpeta; `encender` la devuelve
managents reglas desactivar MiProyecto
```

«Reglas…», al final de la ficha del proyecto, enseña ese mismo estado y también los activa. Lista
además cada regla con lo que hace, cuándo salta y sus ejemplos, y enciende las apagadas. Apagarlas va solo por la terminal.

**Fusionar solo con las pruebas en verde.** Si GitHub protege la rama principal, las pruebas las exige el servidor. Si
el repo es privado y su plan no admite protegerla, `activar` pone una puerta local: no se sube directamente a la rama
principal, y `gh pr merge` solo pasa si las pruebas de ese commit exacto están en verde. Tú dices cuáles valen, un
flujo de GitHub Actions u órdenes que se ejecutan en tu equipo:

```bash
managents reglas pruebas MiProyecto --ci CI --orden "npm test"
managents reglas probar                       # ejecuta las órdenes y apunta el commit
```

Las excepciones las das tú desde tu terminal; al agente se le rechaza esa orden. Hace falta Claude Code
2.1.295 o posterior y un git que admita ganchos en su configuración (probado con 2.56). Nada de esto se sube
al repo del proyecto.

**Lo que no garantiza.** Un patrón ve la forma, no la intención: el mismo error escrito de otro modo pasa. Y
el agente trabaja con tu usuario, así que se vigilan los caminos conocidos para apagar los controles, no
todos los posibles. Lo que no pueda fallar, exígelo también en el servidor, con la CI y la protección de rama.

## Frente a otras herramientas

Para llevar muchos agentes a la vez hay herramientas con más funciones, como [Orca](https://github.com/stablyai/orca),
[Paradev](https://github.com/ParadevAI/Paradev) o [Emdash](https://github.com/generalaction/emdash), que trabajan también
en máquinas remotas. Si buscas eso, te irán mejor.

ManAgents también enseña los cambios de cada agente y lleva su PR hasta la fusión, pero se centra en otra cosa:

- **Empezar con poco contexto.** Cada sesión arranca con un resumen del proyecto y se cierra apuntando por dónde seguir.
- **Comprobar lo que dice el agente.** El informe contrasta sus afirmaciones con las órdenes que ejecutó y con git.
- **Exigir lo que se puede comprobar.** Cada regla lleva un caso que debe saltar y otro que no, y se activa por proyecto.

*Comparado en diciembre de 2026 con lo que cuentan sus README y su documentación, sin probarlas.*

## Compatibilidad

### Herramientas de agentes

| | Claude Code | OpenCode | Codex |
|---|---|---|---|
| Abrir y reanudar sesiones | Sí | Sí | No |
| Lista con contexto y coste | Sí | Sí | No |
| En vivo | Contexto, archivos y skills | Contexto y archivos | No |
| Agentes autónomos | Sí, eligiendo modelo | Sí, con el modelo configurado | No |
| Cuota | 5 horas y semanal (Pro o Max) | Uso de las últimas 5 horas | 5 horas y semanal ¹ |
| Avisos de escritorio | Sí | Sí, menos el de un turno cortado por un error o por el límite | No |
| Libro de coste | Sí | Sí | Solo tokens ¹ |
| Última versión probada | 2.1.358 | 1.19.6 | Ninguna con cuenta |

¹ Se leen de los registros locales de Codex. El formato no se ha podido comprobar con una cuenta real.

OpenCode se detecta al arrancar y necesita un modelo fijado en su configuración. ManAgents depende de
opciones y formatos que estas herramientas cambian a menudo: con otra versión, algo puede dejar de
funcionar.

### Sistema y programas

| Programa | ¿Hace falta? | Para qué |
|---|---|---|
| Linux | Sí | No se ha probado en macOS ni en Windows (tampoco con WSL) |
| Python 3.11 o posterior | Sí | Probado de 3.11 a 3.14 |
| GTK 4.14, libadwaita 1.5 y VTE 0.76, o posteriores | Para la aplicación | Ubuntu 24.04 y Arch los traen. Para compilarla, también Rust 1.92 |
| Un navegador | Para el panel web | Probado en Chrome y Firefox. La escena 3D usa WebGL; sin él, el resto funciona |
| Claude Code u OpenCode | Para las sesiones | «Crear ficha» y «Definirlo con Claude» usan siempre Claude Code |
| git | Para los agentes | Sus worktrees y ramas; también lo usa `/bitacora` |
| `gh` (GitHub CLI), con tu cuenta | Opcional | Abrir y fusionar la PR de un agente, y exigir las pruebas en verde con la puerta local |
| systemd de usuario | Para agentes y servicios de tipo `proceso` | El tope de tiempo y los procesos en segundo plano |
| `bubblewrap` y `socat` | Para los agentes de Claude Code | Aislar sus órdenes. En Ubuntu puede hacer falta además [permitirlo en AppArmor](https://code.claude.com/docs/en/sandbox-troubleshooting#apparmor-restriction-stops-bubblewrap) |
| Docker con Compose v2 | Opcional | Los servicios de tipo `compose` |
| Konsole u otra terminal | Opcional | Abrir sesiones y agentes fuera de ManAgents. Konsole es la de por defecto; se cambia con `terminal` en la configuración |
| `notify-send` (libnotify) | Opcional | Los avisos de escritorio |
| Obsidian | Opcional | Leer y editar la bóveda con comodidad; vale cualquier otro editor, con la clave `editor` |

## Instalación

Son dos piezas: la orden `managents`, que hace el trabajo, y la aplicación, que es su ventana.

### La orden `managents`

Con [pipx](https://pipx.pypa.io):

```bash
pipx install git+https://github.com/jesussb-dev/managents    # deja la orden `managents` en ~/.local/bin
```

No instala dependencias de Python. Las bibliotecas de la web (three.js, xterm.js) y la tipografía (Outfit)
van incluidas, sin CDN.

Para desarrollarlo, basta con un enlace: `ln -s "$PWD/bin/managents" ~/.local/bin/managents`. Usa una
forma o la otra, porque las dos ocupan el mismo sitio.

Sin la aplicación, con la orden basta para usar el [panel web](#panel-web).

### Instalar la aplicación de escritorio

Instala antes la orden de arriba: la aplicación la necesita. Después, descarga el `.tar.gz` de
[Releases](https://github.com/jesussb-dev/managents/releases) (x86_64, desde Ubuntu 24.04, o Arch) y ejecuta su instalador:

```bash
sudo pacman -S --needed gtk4 libadwaita vte4    # Arch
sudo apt install libgtk-4-1 libadwaita-1-0 libvte-2.91-gtk4-0    # Ubuntu 24.04
tar xzf managents-escritorio-*.tar.gz
managents-escritorio-*/instalar.sh
```

Va a `~/.local`, sin `sudo`, y sale en el menú como «ManAgents». `instalar.sh --quitar` la quita y no toca tus notas ni tus
sesiones.

### Actualizar

Actualiza siempre las dos piezas. Primero la orden, con `pipx upgrade managents`, y reinicia ManAgents, que cierra sus
sesiones abiertas; se recuperan con «Reanudar». Después, instala la descarga nueva igual que la primera vez.

### Compilar la aplicación

```bash
sudo pacman -S --needed base-devel rust gtk4 libadwaita vte4    # Arch
sudo apt install build-essential pkg-config libgtk-4-dev libadwaita-1-dev libvte-2.91-gtk4-dev    # Ubuntu 24.04; Rust, con rustup
git clone https://github.com/jesussb-dev/managents && cd managents
escritorio/abrir.sh           # proyectos inventados
escritorio/abrir.sh --real    # los tuyos
escritorio/instalar.sh        # la compila y la pone en el menú
```

La primera vez tarda un par de minutos en compilar. Con `--real` usa tu bóveda y tus proyectos, así que sigue antes los
[primeros pasos](#primeros-pasos).

## Primeros pasos

Pruébalo antes con proyectos inventados:

```bash
managents-escritorio --demo    # en la aplicación
managents --demo               # en el navegador
```

La demostración vive en una carpeta temporal que se borra al salir. No lee ni toca tus proyectos, no
gasta tokens y no necesita Claude Code: abre en su lugar un programa que simula un turno cuando le
escribes algo.

Para usarlo con los tuyos:

1. **Crea la bóveda** en `~/Boveda`, con [`managents/ejemplo/es/Boveda`](managents/ejemplo/es/Boveda) como modelo.
   Copia al menos `Agente/`, `Plantillas/` e `Inicio.md`; los proyectos de ejemplo te enseñan el formato
   (`{{proyectos}}` y `{{hace:N}}` son huecos que rellena la demostración).
2. **Abre ManAgents** desde el menú; arranca solo lo que necesita. Si prefieres el navegador, ejecuta `managents`.
3. **Elige un proyecto.** Salen todas las carpetas de `~/Projects`. En las que no tienen ficha, «Crear
   ficha» abre una sesión que la redacta a partir del repo. Para empezar uno de cero, pulsa «+».
4. **Pulsa «Nueva sesión»** y trabaja. Al acabar, escribe `/bitacora` (se instala aparte, ver abajo).

ManAgents arranca en el idioma del sistema, o en inglés si no tiene textos en él. El botón redondo de la
cabecera lo cambia sin cerrar las sesiones y lo recuerda. Las notas nuevas, los encargos a los agentes y sus
informes salen en ese idioma; las notas que ya tienes no se tocan. La frase bajo el nombre del proyecto también
cambia si la cabecera de su `Ficha.md` trae `resumen_en` además de `resumen`.

La configuración es opcional y va en `~/.config/managents/config.json`: otras carpetas, los servicios de cada
proyecto, el tope de los agentes, la terminal o el editor de las notas. Hay un
[ejemplo](managents/ejemplo/es/config.json) y una [tabla con todas las claves](docs/diseno.md#configuración-y-ficheros).

## La skill `/bitacora`

El resumen con el que arranca cada sesión sale de la bóveda, así que alguien tiene que ponerla al
día. De eso se encarga [`skills/bitacora`](skills/bitacora/SKILL.md), una skill de Claude Code: al
acabar de trabajar escribes `/bitacora` (o «cerramos») y Claude deja apuntado lo necesario para
seguir otro día en una sesión nueva, en lugar de reanudar la anterior con todo su contexto.

En la carpeta del proyecto dentro de la bóveda:

| Nota | Qué hace |
|---|---|
| `Bitacora.md` | Añade arriba una entrada de 8 líneas como máximo: qué se hizo, qué se comprobó, qué queda, por dónde seguir y en qué rama y commit |
| `Tareas.md` | Pasa las terminadas a `Tareas-hechas.md` y añade las nuevas, con las urgentes primero |
| `Mapa.md` | Apunta dónde está lo que costó encontrar en el repo |
| `Ficha.md` | Actualiza el estado, solo si ha cambiado |

Si ha salido una lección que sirva para otros proyectos, te la propone y solo la guarda si aceptas. Si un
programa puede comprobarla, te pregunta si la añade también como [regla](#reglas-que-se-cumplen).
Al final hace un commit en el repo de la bóveda; el del proyecto no lo toca.

ManAgents enseña lo que escribe: «Seguir por» sale en la cabina como «Por dónde seguir», y la última
entrada y las cinco primeras tareas entran en el resumen de la sesión siguiente.

La instalación con pipx no la incluye. Para tenerla en todos tus proyectos:

```bash
mkdir -p ~/.claude/skills/bitacora
curl -fsSL https://raw.githubusercontent.com/jesussb-dev/managents/main/skills/bitacora/SKILL.md \
  -o ~/.claude/skills/bitacora/SKILL.md
```

Da por hecho que la bóveda está en `~/Boveda` y que es un repo de git (`git init`). Si la tuya está
en otro sitio, cambia la ruta en ese fichero.

## Desarrollo

```bash
python3 -m unittest discover -s tests -t .
```

Cada texto de la pantalla está en español en el código y traducido en `managents/textos/en.json`; una prueba
falla si falta alguno. Para añadir un idioma, mira el principio de [`managents/idioma.py`](managents/idioma.py).

Los estilos son de Tailwind y ya están compilados en `managents/web/estilo.css`. Solo si cambias
clases de la interfaz o `estilos/entrada.css`:

```bash
npm install            # una vez: instala Tailwind como herramienta de desarrollo
npm run css            # vuelve a generar managents/web/estilo.css
```

La aplicación de escritorio está en `escritorio/`, con sus propias pruebas:

```bash
cd escritorio && cargo test --locked
```

## Documentación

- [Diseño](docs/diseno.md): cómo está hecho y por qué, la API y la configuración.
- [La sesión en el navegador](docs/diseno-sesion-en-navegador.md): la terminal, «En vivo» y la órbita.
- [Reglas que se cumplen](docs/diseno-reglas.md): qué cubre cada control y qué no.
- [Aplicación de escritorio](escritorio/PARIDAD.md): qué hace igual que la web y en qué se diferencia.
- [Claude Code](docs/herramientas/claude-code.md), [OpenCode](docs/herramientas/opencode.md) y
  [Codex](docs/herramientas/codex.md): cómo se integra cada una y qué límites tiene.

## Licencia

[MIT](LICENSE). Lo que hay en `managents/web/vendor/` conserva la suya, en los `LICENSE-*.txt` de esa
carpeta.
