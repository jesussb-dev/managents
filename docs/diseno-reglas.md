# Diseño · Reglas que el agente no se puede saltar

Estado (2026-12-23): hechos los controles A, B y los ganchos de git de D, con su orden
`managents reglas activar|desactivar|estado|apagar|encender|permitir`, la puerta local de fusión, con `pruebas` y `probar`, y la
ventana del panel. La rama `main` de este repo está protegida. «Ensayado» quiere decir probado ese día en un
repo desechable, con git 2.56.0 y sesiones reales de Claude Code 2.1.357.

El código: `managents/guardian.py` decide (un solo fichero, que se copia a los datos de ManAgents y corre
suelto), `managents/reglas.py` lo pone y lo quita en cada proyecto y `managents/puerta.py` mira qué puede exigir
GitHub y ejecuta el pase local.

## Para qué

Las lecciones de las skills son texto: el agente las lee y decide si las sigue. Las que se pueden
comprobar con un programa pasan a ser reglas: un programa mira la acción o el resultado y lo rechaza,
siempre igual y sin que intervenga un modelo.

- **Objetivo:** que una regla activada dé siempre el mismo resultado ante la misma entrada.
- **Fuera:** las lecciones de criterio, que solo tienen lectura obligatoria; otro modelo como juez,
  porque no es determinista; los controles A y B en OpenCode, que solo tendría D.
- **Sería un fracaso:** creer que algo está protegido cuando no lo está. El panel enseña qué controles
  están puestos de verdad en cada proyecto, comprobándolo, no recordándolo.

## Alternativas

| Vía | Qué da | Decisión |
|---|---|---|
| A. Lectura obligatoria de la skill | La regla está en el contexto; no asegura que se cumpla | Sí |
| B. Gancho de Claude Code antes de cada acción | Para lo irreversible antes de que ocurra | Sí |
| C. Otro modelo que juzga | Cubre las de criterio, pero no es determinista | No |
| D. Ganchos de git y protección de rama | Mira el resultado, venga de la herramienta que venga | Sí |

Se eligió A + B + D, activadas por proyecto.

## Las reglas

`Agente/Skills/<skill>/reglas.json`, al lado de su `SKILL.md`. Lo leen los tres controles.

```json
{
  "lectura": ["*.java", "pom.xml"],
  "reglas": [
    {
      "id": "git-fusion-con-commit",
      "tipo": "orden",
      "patron": "^gh pr merge(?!.*--match-head-commit)",
      "motivo": "Pasa --match-head-commit <sha> con el commit que pasó la CI.",
      "salta": ["gh pr merge 31 --squash"],
      "no_salta": ["gh pr merge 31 --squash --match-head-commit c3f41cd"]
    }
  ]
}
```

- `lectura`: ficheros que no se tocan sin haber cargado esa skill (control A).
- `tipo: orden`: se compara con cada orden de una línea de terminal, separadas las compuestas (B).
- `tipo: contenido`: se compara con las líneas **añadidas** en los `ficheros` que diga la regla (B y D).
  El código que ya estaba no salta.
- Lo que no cabe en un patrón usa `comprobacion`, el nombre de una función de ManAgents: por ejemplo,
  si un worktree guarda ficheros ignorados o si lo que pide `npx` es dependencia del proyecto.
- Una regla sin `salta` y `no_salta`, o que no los cumpla, impide activar, con su motivo a la vista.

`/bitacora` pregunta, al aceptar una lección, si es «bloquea» o «solo lectura».

### Una a una

Al activar un proyecto se aplican todas, también las que lleguen después. La persona puede apagar una en un proyecto,
desde su terminal: `managents reglas apagar <regla> [proyecto]`; `encender` la devuelve. Las lecturas se nombran
`lectura:<skill>`. Lo nota también una sesión ya abierta, porque el guardián lo mira en cada acción.

- **Dónde se guarda.** En `apagadas/` de la carpeta del guardián, un fichero por repo: es parte de los controles, así
  que al agente se le pregunta o se le rechaza, y la orden se la rechaza B. Lo que cambia ese fichero, el de la puerta de
  fusión (`puertas/`) o el de los [proyectos activados](#la-protección-que-ya-tiene-github) (`activados/`), lo relee y lo escribe con el turno de su carpeta cogido (`_en_exclusiva`, un `flock`): el panel y la
  terminal pueden cambiarlo a la vez. Un temporal propio para cada uno quitaría el error, pero no el cambio perdido.
- **De qué proyecto es.** El repo donde se abrió la sesión (`CLAUDE_PROJECT_DIR`), no la carpeta de ahora: con un `cd` a
  otro que la tenga apagada se apagaría también en este. En git, el repo que lanza el gancho. Un worktree cuenta como su
  repo. Si no se sabe cuál es, se aplican todas, y si el fichero está roto se rechaza la acción.
- **Lo que no se apaga:** lo que B rechaza siempre (`--no-verify`, los ganchos y los propios controles) y la puerta de fusión.

## A y B: ganchos de Claude Code

Un guion nuevo, aparte de `gancho.py`, que es solo de apuntar y sale siempre con 0.

- **A.** Antes de editar un fichero de `lectura` sin su skill cargada, se rechaza y se dice cuál cargar.
  Lo cargado se guarda por sesión y por subagente, porque cada uno tiene su contexto, y se olvida al
  compactar. Cuenta tanto si la invoca el agente como si la persona escribe `/skill`.
- **B.** Rechaza las órdenes y los contenidos que incumplen una regla. Además, siempre: `--no-verify`,
  tocar `hook.managents` o `core.hooksPath`, también con las variables `GIT_CONFIG…` (delante de la orden, con `export`,
  `declare`, `typeset`, `local` o `readonly`), y editar los ajustes, las reglas o el guion.
- **Si falla, bloquea** (`onFailure: "block"`, Claude Code 2.1.295 o posterior). Ensayado: también si el
  guion falta o se cuelga. Una regla mal escrita lo para todo hasta que se arregla.
- **Se respeta** en modo automático, con `bypassPermissions` y en los subagentes (ensayado).
- **Una regla incumplida se rechaza siempre**, también con la persona delante: así el agente lee el motivo y
  se corrige solo. Solo se pregunta al cambiar los propios controles, que es lo que hace `/bitacora` al
  añadir una regla; al agente autónomo, eso también se le rechaza. La pregunta, sin comprobar en vivo.
- **Un control cuenta aunque no se nombre.** La ruta se mira desde la carpeta a la que haya ido la orden (`cd .claude && …`), con
  sus comodines, y también si se toca entera una carpeta que lo lleva dentro (`rm -rf .claude`, `mv`, `cp -r`, `find … -delete`).
- **En qué carpeta va cada orden.** Hay reglas que dependen de ella: a qué rama se sube, qué worktree se quita, qué puerta tiene
  el repo. Se siguen los `cd` de la línea, `git -C`, `env --chdir` y `sudo --chdir` (`con_carpetas`) con dos normas.
  **Una que no se sabe cuál es no se da por buena:** se rechaza lo que dependa de ella, diciendo que se repita con la ruta entera, y
  lo demás pasa. **Si puede ser más de una, se mira en todas:** un `cd` detrás de `&&`, con `&` o dentro de un `if` puede no hacerse, y deja también la de antes.
  - **Se sabe** si la carpeta ya existe y está escrita, con `~`, con `$HOME` o con una variable que la propia línea pone una sola
    vez, a la vista (`S=/ruta; cd $S/wt`), y que nada más nombra. Entre comillas simples o escapado, `$S` es texto.
  - **No se sabe** con una variable del entorno, `$(…)`, un comodín, `cd -`, `popd`, una carpeta que se crea en la misma línea, ni
    con un `cd` dentro de un bucle o en una línea que define una función.
  - **El repo es otro** con `--git-dir` o `GIT_DIR`, y se mira ese (`Orden.repo`); y, para `gh`, con `GH_REPO` o `GH_HOST`.
    `--work-tree` no cambia de repo. Esas tres variables valen delante de la orden, delante del shell que la ejecuta o exportadas
    antes en la línea (`_Exportada`): se siguen `export`, `declare -x`, `unset` y `export -n`, y lo de un subshell no sale de él.
    No se sabe si puede no llegar a hacerse, o si algo más de la línea la nombra o puede cambiarla.
  - En `gh api repos/{owner}/{repo}/…`, `gh` pone el dueño y el nombre de `GH_REPO`, pero no su servidor (visto en 2.103.3): se mira
    la puerta de ese repo, y la de la carpeta solo sin `GH_REPO`.
  - **La ruta de `gh api` puede no saberse**, entera o un trozo: por una variable, por `$(…)` o por `{branch}`, donde `gh` pone la rama en la
    que se esté (visto en 2.103.3). Se rechaza escribir si con algún valor sería una fusión, la rama principal o lo que la protege
    (`_VIAS`, `_puede_ser_una_via`), su nombre incluido, y se pide la ruta escrita. Lo que se ve basta para descartar: pasan `issues/$N`,
    `git/refs/tags/$T` y `heads/rama-$N`. A cambio, en un repo con puerta también se rechaza borrar una rama con
    `…/git/refs/heads/$B`. Leer pasa siempre.
  - **Una mutación de `gh api graphql` no va al repo de la carpeta**, sino al del identificador que lleva, que no se entiende sin
    preguntar a GitHub. Solo `createCommitOnBranch` puede nombrarlo, y entonces se mira ese (`_repo_de_la_mutacion`). Con las demás
    que fusionan, mueven ramas, cambian su protección o [el repo mismo](#el-repo-mismo) se rechaza si la carpeta tiene puerta o hay
    alguna puesta en el equipo; con las dos últimas, también si hay un [proyecto con las reglas](#la-protección-que-ya-tiene-github).
  - Con `gh -R $R`, lo mismo si hay alguna puerta puesta en el equipo. También con `gh pr merge $N`, aunque lleve `-R`: si la variable
    trae la dirección de una PR, `gh` va a su repo y no mira ni la carpeta ni `-R` (visto en 2.103.3).
  - Se rechaza escribir o quitar, en una carpeta que no se sabe, algo que sería un control si fuera la suya.
- **Lo que ejecuta otra orden no la esconde.** De `env`, `sudo`, `exec`, `time`, `timeout`, `xargs`, `nice`, `ionice`, `chrt`,
  `taskset`, `stdbuf`, `setsid` y `flock` se sabe qué opciones llevan un valor detrás y qué va suelto antes de la orden
  (`_DE_QUIEN_EJECUTA`, `_SOLO_PEGADO`, `_DELANTE`). Sale de su `--help`; el de `time`, de su manual. De ellos, solo `time` escribe en
  un fichero que se le diga, con `-o` o `--output` (`_ESCRIBE_EN`): cuenta como una redirección de la orden.
- **Lo que pone `xargs` no se sabe lo que es.** Le llega por su entrada, aunque la línea lo escriba con un `echo`. Con `-I %`, cada palabra
  que lleve `%` se lee como si llevara una variable que no se sabe lo que vale (`_LLEGA`), también dentro de un `bash -c '…'`; sin él, es
  que puede haber más palabras detrás (`Orden.anade`). Decide lo mismo que con `gh pr merge $N`: solo se rechaza si de eso depende a qué
  repo va, en qué carpeta actúa, qué worktree se quita o si se cambia la configuración de los ganchos. `… | xargs rm` o `xargs grep` pasan.
- **Excepciones.** Las da la persona desde su terminal con `managents reglas permitir <regla>`, para una sola
  vez. Es la misma orden para B y para D, y B se la prohíbe al agente.
- **Dónde.** En `.claude/settings.local.json` del proyecto, conservando lo que haya, y anotado en
  `.git/info/exclude` si git no lo ignora. No se sube: a otra persona le bloquearía el trabajo. El
  agente autónomo lo recibe con `--settings`, junto a [cómo ponerse nombre](diseno.md#sesiones), porque trabaja en un worktree.

### Quitarlos a media sesión no sirve

Claude Code relee sus ajustes cuando cambian en el disco. Ensayado (2026-12-28, 2.1.358): con borrar, vaciar o mover
`.claude/settings.local.json`, o con `disableAllHooks`, la orden siguiente ya no pasaba por el guardián. Reconocer la orden que
lo hace no basta, porque un guion lo hace sin que se vea. Por eso lo que se cierra es el efecto:

- **`ConfigChange`.** Claude Code lo lanza antes de aplicar unos ajustes cambiados, y el guardián le dice que no los aplique si
  dejarían de llamarlo. Si falla, tampoco se aplican.
- **Se reponen.** En `.claude/settings.local.json` vuelven a quedar los nuestros, con lo demás que hubiera: lo que se dejara en el disco
  entraría en la recarga siguiente o en la próxima sesión. Un JSON roto no se pisa; no se aplica y ya está.
- **Al abrir una sesión** desde ManAgents (`reglas.reponer`), si faltan o son de una versión anterior, se ponen.
- **El agente autónomo** los lleva por `--settings`, que no se relee y manda sobre los demás: con `disableAllHooks` a falso no se
  apagan desde el proyecto. Y los lleva aunque alguien los haya quitado de los ajustes, si siguen en git.
- **Cómo se sabe que los quita la persona.** `desactivar` empieza por git (`hook.managents`): sin ella, el guardián deja
  aplicar el cambio, también en las sesiones abiertas.

Por qué no se vio antes: se daba por hecho que los ganchos cargados al empezar duraban toda la sesión, y nadie probó a quitarlos con ella
en marcha. Las pruebas de «cambiar los controles» usaban siempre la ruta entera, así que tampoco vieron que solo la puerta de
fusión seguía los `cd`.

### El agente autónomo, aislado

El guardián reconoce la orden que tocaría un control; no ve lo que hace un guion por dentro. Por eso el agente autónomo de Claude
Code lleva además un límite que no depende de reconocer nada (`managents/aislamiento.py`), tenga reglas su proyecto o no:

- **Sus órdenes, aisladas por el sistema.** Es el «sandbox» de Claude Code, que en Linux usa bubblewrap: cada orden, con todo lo que
  lance, ve el disco en solo lectura salvo su worktree, la bóveda, `/tmp` y las cachés. Dentro de eso siguen en solo lectura
  `Agente/`, el `.git` de la bóveda y la caché de ManAgents, que guarda los ajustes con los que se abren las sesiones. Claude Code
  protege por su cuenta `.git/config`, `.git/hooks` y los ajustes de `.claude`.
- **Edit y Write, por ruta.** Corren fuera del aislamiento: llevan reglas `deny` de permisos sobre las mismas rutas, que aplica
  Claude Code y no el modelo.
- **Sin puerta de atrás.** No puede repetir una orden sin aislar (`allowUnsandboxedCommands: false`), hablar con systemd ni con docker,
  lanzar otra sesión en segundo plano, leer la llave del panel ni llegar a él por `localhost`.
- **Sin los servicios de este equipo.** El proxy por el que sale a la red corre fuera, así que llegaría a ellos por cualquier dirección del
  equipo. Se vetan `localhost`, su nombre, las direcciones de siempre y las que tenga al lanzar: la de la red local, las de docker
  (`_este_equipo`). [Qué queda abierto](#lo-que-no-garantiza).
- **Si no se puede aislar, no se lanza.** Se prueba antes a crear el aislamiento de verdad, porque hay sistemas con bubblewrap
  instalado que no se lo permiten (Ubuntu, con AppArmor), y el error dice qué falta.

A cambio, dentro no funcionan `docker`, `gh` ni las bases de datos de este equipo; y `git add -A` falla, porque el aislamiento tapa con
dispositivos rutas como `.bashrc` o `.mcp.json`, que git no sabe añadir. Las instrucciones del agente se lo cuentan. Las sesiones con
la persona delante no se aíslan: ahí harían falta `docker` y `gh`.

**Una tarea normal, dentro.** Comprobado (2027-01-02, 2.1.358) con los ajustes de `Agentes.lanzar`, el `claude` real y una API de mentira que
le dicta las órdenes. Fuera funcionan todas.

| Qué | Dentro |
|---|---|
| `npm ci`, `mvn test`, `./mvnw test`, `git commit`, escribir en `target/` y `node_modules/` | Bien |
| Bajar dependencias con npm, curl o `git` por HTTPS | Bien |
| Bajar dependencias con Maven | Bien, con los ajustes que le pone ManAgents (abajo) |
| Playwright con su Chromium por defecto, `webServer` y descarga de navegadores | Bien |
| El Chromium entero (`channel`) | Aborta: no puede crear sockets de Unix |
| Chromium con su propio aislamiento (`chromiumSandbox: true`; por defecto, no) | Aborta: no puede crear otro espacio de usuarios |
| Un servidor en una orden y su cliente en otra | No se ven: cada orden tiene su red y sus procesos acaban con ella |
| `git fetch` por SSH | Sin «Bad owner or permissions», pero con las claves de `~/.ssh` no entra (abajo) |

- **Maven.** Solo se sale por el proxy de Claude Code, que pide usuario y clave en `HTTPS_PROXY`. npm, curl y git lo miran; Maven no, y
  fallaba al resolver el nombre. `con_maven` le pasa en `MAVEN_ARGS` unos ajustes globales (`managents/maven-aislado.xml`) que llevan a ese
  mismo proxy, así que no llega a nada nuevo. Van en `CLAUDE_ENV_FILE`, que solo leen las órdenes del agente: los ganchos de la persona
  corren fuera, donde ese proxy no existe. Baja de una en una, porque con varias a la vez la 3.9.9 recibe un 407 en algunas. Los ajustes de
  `~/.m2/settings.xml` siguen valiendo; los de la instalación de Maven, no. `MAVEN_ARGS` es de Maven 3.9 en adelante.
- **Sockets de Unix.** Con `allowAllUnixSockets` arranca el Chromium entero (comprobado), pero se llega también al de docker y al de
  systemd, que ejecutan fuera lo que se les pida. Por eso sigue apagado.
- **SSH.** Claude Code tapa `/etc/ssh/ssh_config.d`, y por eso no sale el error que sí da `bwrap --unshare-user` a mano. De `~/.ssh` deja ver
  `known_hosts` y las claves públicas, no las privadas ni `config`. Con una clave de fuera de `~/.ssh`, `git fetch` funciona.

Ensayado (2026-12-28, 2.1.358, con agentes reales): con escribir, borrar o mover los controles desde un guion, y con
Edit y Write sin guardián, no cambia ninguno; sin aislar, el mismo guion los cambia todos. Sigue igual tras pararlo y adjuntarlo.

## D: ganchos de git

Se instalan en la configuración local del repo (`hook.managents.command` y `hook.managents.event`), no
en `.git/hooks`. Ensayado: funcionan junto a un `core.hooksPath` propio del proyecto, sin tocarlo, y
también en sus worktrees. Al activar se comprueba con `git hook list`; si ese git no los admite, D no se
da por puesta.

El suceso es `reference-transaction`, el que git lanza al mover una rama, y no `pre-commit`:

| Intento | `pre-commit` | `reference-transaction` |
|---|---|---|
| `git commit` normal que incumple | Rechazado | Rechazado |
| `git commit --no-verify` | **Pasa** | Rechazado |
| `git commit-tree` y `git update-ref` | No se ejecuta | Rechazado |
| `-c core.hooksPath=/dev/null` | Sin ensayar | Rechazado |
| `-c hook.managents.enabled=false` | **Pasa** | **Pasa**: lo rechaza B |

Mira solo los commits nuevos (`git rev-list <nuevo> --not --all`). Ensayado: no estorba a `fetch`,
`reset`, `amend`, `rebase` ni a la fusión de un commit ajeno ya traído. Un commit de prueba tardó 0,15 s.

El programa se copia a los datos de ManAgents, en una ruta que no cambia al actualizar: si faltara, git
no podría mover ninguna rama en ese proyecto. Desactivar lo quita entero.

No se usa `--all` porque incluye la posición actual: un commit hecho sin rama se colaría al ponérsela.

## D en cada tipo de proyecto

Los ganchos de git son iguales en todos. Lo que cambia es cómo se exigen las pruebas en verde:

| Proyecto | Cómo se exige | Firmeza |
|---|---|---|
| Público en GitHub | Protección de rama con las pruebas obligatorias, también para administradores | La decide el servidor |
| Privado con un plan que admita protección | Lo mismo | La decide el servidor |
| Privado sin ella | La puerta local: `gh pr merge` solo pasa si las pruebas del commit exacto están en verde, y la subida directa a la rama principal se rechaza | Local: no cubre un clic en la web |
| Sin GitHub | La orden de pruebas del proyecto, antes de subir. Sin hacer: `estado` dice que nadie las exige | Local |

ManAgents detecta el caso con `gh` y lo enseña en `managents reglas estado`. La protección la activa la persona. Con
ella se deja de subir directamente a la rama principal y se pasa por PR.

### La puerta local de fusión

`activar` la pone solo si GitHub contesta que el plan no admite proteger la rama. Si el plan la admite y no está
puesta, lo dice y no pone nada. Si GitHub no contesta, la deja como estaba.

**Qué es «en verde».** Lo dice la persona con `managents reglas pruebas`, y hasta entonces no se fusiona. Vale
cualquiera de los dos, siempre del commit que se fusiona:

- `--ci <flujo>`: todas las comprobaciones de ese flujo de GitHub Actions han acabado bien y alguna ha llegado a
  correr. Se pide su nombre porque un verde suelto puede ser de un revisor que no prueba nada: visto en una PR
  real, con ese único verde. Una cancelada no es verde, salvo que otra ejecución posterior del flujo la repita: vale esa.
- `--orden <orden>`: el pase local, para cuando la CI no puede correr. `managents reglas probar` ejecuta las órdenes
  de una en una, con el árbol limpio, y apunta cada una que acaba con código 0 si ni el commit ni los ficheros han
  cambiado. Lo que ya pasó no se repite, y `--solo N` permite ir por tandas: sale con 0 si la suya ha
  pasado y dice cuántas faltan. Ese 0 no abre la puerta, que mira el apunte de cada orden y las pide todas. El
  agente puede lanzarlo; no puede cambiar la lista ni el apunte.

**Dónde se decide.** Al fusionar, B: exige `--match-head-commit` con el commit entero, y rechaza las otras vías
conocidas (`gh api` y las herramientas MCP de GitHub), y [cambiar la protección](#la-protección-que-ya-tiene-github) o [el repo
mismo](#el-repo-mismo). Al subir, un gancho
`pre-push` en la configuración de git (`hook.managents-puerta`), junto al que tenga el proyecto. Estrenar la rama principal en un
remoto vacío sí se puede.

**De qué repo es.** Va por `dueño/repo`, con su servidor delante si no es github.com: en dos servidores puede haber uno igual. Si la
orden no dice el servidor, o dice github.com, y ahí no hay puerta, vale la del repo de igual nombre en otro: sin servidor no se sabe a
cuál irá `gh`.

**Sus excepciones:** `managents reglas permitir puerta-fusion` o `puerta-subida`.

**Lo que no cubre:** la web y otros equipos; `git push --no-verify` desde la terminal de la persona (al agente se lo
rechaza B); una fusión hecha a mano por la persona, que no pasa por B; y que la rama esté al día con la principal: las
pruebas son del commit de la PR, no del resultado de fusionarlo. Tampoco vigila que un commit no cambie las propias
pruebas, igual que una CI cuyo flujo está en el repo.

### La protección que ya tiene GitHub

Donde GitHub protege la rama no hay puerta: las pruebas las exige el servidor, mientras nadie se lo quite. Por eso, en todo proyecto con
las reglas puestas, tenga puerta o no, B rechaza cambiar con `gh api` la protección de la rama principal y lo que cuelga de ella
(`_DE_LA_PROTECCION`), y las reglas del repo (`rulesets`), con la API REST o con las mutaciones de graphql. También para añadirlas o
apretarlas, y sin mirar a qué ramas afecta un ruleset, que por la ruta no se ve. Lo hace la persona, y no hay excepción que dar. Pasan
leerlo, la protección de otra rama y, sin puerta, todo lo demás: fusionar, subir o mover ramas lo decide GitHub.

- **Cómo se sabe qué repo tiene las reglas.** Desde su carpeta o un worktree, por su git (`activado`). Desde otra, por lo apuntado en
  `activados/` de la carpeta del guardián (`Activados`): un fichero por proyecto con sus repos de GitHub y su rama principal. No es
  una puerta: no exige nada para fusionar ni sale en `estado`. Como es parte de los controles, el agente no lo cambia.
- **Quién lo apunta.** `activar`, con lo que contesta GitHub; `desactivar` lo quita. Los activados con una versión que no lo apuntaba se
  apuntan al copiar el guardián, que es al arrancar ManAgents o al activar otro (`_poner_al_dia_los_activados`), sin salir a la red: el
  repo sale de sus remotos (si no se sabe cuál es, todos) y la rama principal queda sin saber. Ahí se quitan los que ya no tienen reglas.
- **Sin saber la rama principal, cuenta cualquiera**, hasta que la persona repita `managents reglas activar`. No se toma de
  `origin/HEAD`, que lo cambia cualquiera. Un remoto cambiado tampoco quita el repo que ya estaba apuntado.
- **Si no se sabe a qué repo o a qué rama va**, se rechaza y se pide la ruta escrita, si hay algún proyecto apuntado. Sin puerta solo
  cuentan las rutas que a la vista ya van de esto (`branches/$B/protection`, `branches/$X`, `repos/$R/rulesets/12`): `repos/yo/demo/$RESTO` o
  `$RUTA` pueden ser cualquier cosa y pasan, para no estorbar a lo que decide GitHub.
- **Las reglas de una organización** (`orgs/…/rulesets`) valen para sus repos: se rechazan si es la de alguno apuntado, o desde la carpeta
  de un proyecto con reglas.
- **Lo que no cubre:** las reglas de una empresa (`enterprises/…/rulesets`), salvo desde la carpeta de un proyecto con reglas, ni
  `orgs/acme/$RESTO`.

### El repo mismo

La protección también se pierde sin tocarla: con otra rama principal, con un repo que pasa a privado en un plan que no la admite, o con un
nombre que el guardián ya no reconoce. Por eso, en los mismos repos y con el mismo criterio, tampoco se cambian:

- **El nombre de la rama principal** (`branches/main/rename`). Sin saber cuál es, el de ninguna.
- **El nombre del repo, su visibilidad, si está archivado y cuál es su rama principal**: los campos `_DEL_REPO` de `PATCH
  repos/dueño/repo`; `gh repo edit --default-branch` y `--visibility`, `gh repo rename`, `archive` y `unarchive` (`_no_deja_el_repo`); y las
  mutaciones `archiveRepository`, `unarchiveRepository` y `updateRepository` con `name`, lo único de esto que cambia. Da igual el valor:
  desarchivar tampoco. Los demás campos (descripción, temas, wiki…) pasan, y fusionar, subir y mover ramas siguen como arriba.
- **El repo entero**: ni borrarlo (`gh repo delete`, `DELETE repos/dueño/repo`) ni pasarlo a otro dueño (`repos/…/transfer`), que además le
  cambia el nombre (`_quita_el_repo`). En graphql no hay mutación para ninguna de las dos cosas. En `DELETE repos/$R/algo`, `algo` cuenta como
  el nombre del repo salvo que sea de lo que cuelga de él y se quita (`_SE_QUITAN`).
- **Si no se ve qué campos lleva** (`--input`, `-f "$CAMPO"`, `"${ARGS[@]}"`), se rechaza y se piden escritos: la ruta ya dice que es ese
  repo. Basta con ver el nombre del campo: `-f description="$D"` pasa. Si la ruta puede no ser la de un repo (`$RUTA`, `repos/$R/labels`),
  solo cuentan los campos que a la vista no son de otra cosa: `name`, no.
- **`gh repo archive demo`**, sin dueño, es el del usuario de `gh`: no se sabe cuál es, y se pide entero. Lo mismo `gh repo delete demo`.
- **`repositories/12`**, la ruta por número, es la de un repo que no se sabe cuál es, para todo lo que se mira de `gh api`: leer y lo demás
  (incidencias, secretos, la descripción) pasa.
- **No hay excepción que dar**: la de `puerta-fusion` no vale para esto.

## El panel

«Reglas…» enseña lo mismo que `managents reglas estado` (`reglas.revisar` es de los dos) y deja activar o reponer lo
que falte. Lista además cada regla con cuándo salta, quién la mira, su patrón y sus ejemplos (`reglas.lista`), y deja
encender las apagadas. No deja nada más: el agente tiene la misma cuenta que la persona y podría conseguir la llave del panel y
llamar a su API, que B no mira. Activar y encender solo aprietan; desactivar, apagar, permitir y decir qué pruebas valen siguen en la
terminal, donde B se los rechaza al agente. La ventana da las órdenes de desactivar y de apagar para copiarlas.

## Lo que no garantiza

- En una sesión con la persona, el agente usa su misma cuenta del sistema y de GitHub. B vigila los caminos conocidos
  para apagar los controles, no todos los posibles: un guion que quitara a la vez los de git y los de Claude Code pasaría por la
  persona, y uno que cambiara el propio guardián, también. Al agente autónomo de Claude Code eso se lo impide [el
  aislamiento](#el-agente-autónomo-aislado).
- El aislamiento no es una frontera de seguridad, y Claude Code lo avisa. Protege los ficheros de los controles, no lo que se le diga a
  git en una orden: un guion con `git -c hook.managents.enabled=false commit` se salta D. Los servidores MCP y los ganchos que
  tenga puestos la persona corren fuera. Y lo que el agente deja escrito en su rama se ejecuta sin aislar cuando alguien lo ejecuta.
- A un servicio de este equipo que escuche en todas sus direcciones (`0.0.0.0`, como los puertos que publica docker) un agente aislado aún
  llega por el resto de `127.0.0.0/8`: `127.1.2.3`, por ejemplo. Claude Code solo veta direcciones sueltas (`127.0.0.0/8` y `127.*` no hacen
  nada, comprobado en la 2.1.358), y son dieciséis millones. Tampoco están las que el equipo coja después de lanzarlo, al cambiar de red o
  crear una de docker. Al panel no se llega por ninguna: solo escucha en `127.0.0.1`.
- Por lo mismo, no se puede asegurar que «Aprobar y fusionar» lo haya pulsado la persona: un agente que consiguiera la
  llave del panel podría pedirlo. Las pruebas se le exigirían igual.
- Un patrón ve la forma que busca, no la intención: el mismo error escrito de otro modo pasa.
- El guardián mira cada línea de terminal por separado y solo sigue los valores que dicen en qué carpeta o en qué repo
  actúa una orden: no ve lo que un shell ejecuta desde una variable (`x='…'; bash -c "$x"`) ni desde un fichero
  (`echo '…' > f; bash f`). Es a propósito: en 12 415 órdenes reales salieron 37 así y ninguna escondía una orden
  vigilada, y un guion creado con otra herramienta se escaparía igual. Lo que mueve una rama lo sigue mirando D.
- De la carpeta y del repo, no ve lo que cambia un fichero que se carga (`. entorno.sh` con un `cd` dentro), ni un `GH_REPO` que
  ya estuviera en el entorno.
- De `gh api graphql` solo ve la mutación escrita en la orden: no la que llega de un fichero, de una variable o de un `$(…)`.
- Los programas que ejecutan otra orden y no están en su tabla la esconden: `watch`, `script -c`, `su -c`, `systemd-run`,
  `find … -exec`… Tampoco se ve la orden que está entera, o su subcomando, en una variable o en lo que le llega a `xargs`
  (`gh $X`, `echo pr merge 7 | xargs gh`).
- Tampoco ve dos formas raras con `$(…)`: un documento abierto dentro, con el cuerpo después de cerrarlo y otro
  documento detrás; y un shell de dentro, en otra línea, que lee el documento de la orden de fuera.
- Una sesión abierta a mano dentro de un worktree puede no llevar A y B; D sí está.

## Orden de trabajo

1. Hecho: ensayo con Claude Code real, lector de reglas, A, B, los ganchos de git, la orden de la terminal, el
   agente autónomo y el paso de `/bitacora`.
2. Hecho: protección de `main` en ManAgents, con PR obligatoria y las seis comprobaciones de la CI, también para
   administradores. Si cambia el nombre de una comprobación o las versiones de Python, hay que cambiarlo en GitHub.
3. Hecho: ventana «Reglas…» en el panel, para ver el estado y activar.
4. Hecho: puerta local de fusión, para los repos privados sin protección de rama. Se activa proyecto a proyecto.
5. Los demás proyectos, uno a uno.

Cada regla y cada control se ven fallar quitando solo lo que prueban.
