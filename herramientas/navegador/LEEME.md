# Comprobar la interfaz con un navegador sin ventana

De la web solo tienen pruebas automáticas los textos y lo que no contesta: el registro de un servicio, las órdenes a servicios y
agentes, marcar una tarea, leer el proyecto y las tareas archivadas (`tests/test_pagina.py`).
Estos guiones arrancan el ManAgents de verdad con una bóveda
desechable sobre este repo, lo manejan con Chrome por el protocolo de depuración y dejan
capturas. No tocan `~/Boveda` ni `~/.config/managents`.

```bash
T=$(mktemp -d)                      # carpeta de trabajo: registros, capturas y la bóveda desechable
H=herramientas/navegador

google-chrome-stable --headless=new --remote-debugging-port=9333 --user-data-dir=$T/perfil \
  --enable-unsafe-swiftshader --use-angle=swiftshader --window-size=1500,950 \
  --no-first-run about:blank > $T/chrome.log 2>&1 &

# Con un `claude` de mentira (falso-claude.py): no abre Konsole, lo apunta en datos-falso/fuera.log
python3 $H/lanzar.py falso 8791 $T/datos-falso > $T/managents-falso.log 2>&1 &
node $H/falso-1-abrir.mjs $T        # abrir, teclas, pegado largo, tamaño, recarga
# Con vídeo: GRABAR=$T/abrir.webm node $H/falso-1-abrir.mjs $T   (ffmpeg; Chrome manda un cuadro por cambio)
node $H/falso-2-pestanas.mjs $T     # cabina ↔ sesiones, reanudar, «Volver», pestañas, fin, cierre, Konsole
node $H/falso-3-vivo.mjs $T         # «En vivo» y la órbita: vacía, trabajando, fin de turno, ancha, recarga, cabina
node $H/falso-4-tareas.mjs $T       # «Tareas» en la columna, marcar desde el modo sesión, buscador en los dos modos
node $H/tareas-con-detalle.mjs $T   # una tarea y «Por dónde seguir», enteros, con lo que llevan debajo: en la cabina, en la bitácora, al buscar y archivada (cambia las notas: el último; código 1 si algo va mal)
node $H/un-planeta.mjs $T           # con `/clear` el planeta sigue siendo el mismo, y el número del proyecto es el de planetas (código 1 si no)
# Ponerle nombre a una sesión y a un agente (otro ManAgents)
AGENTE_DE_MENTIRA=1 RUTA_DEL_PROYECTO=$T/repo python3 $H/lanzar.py falso 8791 $T/datos-falso > $T/managents-falso.log 2>&1 &
node $H/nombre.mjs $T               # la ventana, la pestaña, la lista, un `/clear`, recargar, la tarjeta del agente, quitárselo y los que se ponen el agente y la sesión
node $H/cabecera.mjs $T 2           # reparto de la cabecera de 1920 a 360 px, con N pestañas (código 1 si algo va mal); la cuota sale si antes de
                                    # `lanzar.py` hay un datos-falso/cache/cuota/claude-code.json
# Reanudar una conversación recién compactada, con archivos de antes (otro ManAgents)
COMPACTADA=1 python3 $H/lanzar.py falso 8791 $T/datos-falso > $T/managents-falso.log 2>&1 &
node $H/reanudada.mjs $T            # la lista, la órbita y los archivos antes y después de la primera respuesta (código 1 si algo va mal);
                                    # sin escena, SIN_ESCENA=1
# Conservar y borrar: con un agente de mentira ya acabado y una conversación de más, sobre un repo de juguete
AGENTE_DE_MENTIRA=1 RUTA_DEL_PROYECTO=$T/repo python3 $H/lanzar.py falso 8791 $T/datos-falso > $T/managents-falso.log 2>&1 &
CARPETA_DE_SESIONES=$(echo $T/repo | sed 's/[^A-Za-z0-9]/-/g') node $H/falso-5-conservar.mjs $T
                                    # borrador, «Conservar», «Informes guardados» y su registro, borrar una conversación y el agente
# Adjuntar un agente en una pestaña (otro ManAgents, con otro `datos-falso`)
AGENTE_DE_MENTIRA=1 RUTA_DEL_PROYECTO=$T/repo python3 $H/lanzar.py falso 8791 $T/datos-falso > $T/managents-falso.log 2>&1 &
node $H/adjuntar-agente.mjs $T      # la pestaña, su contexto, volver a ella, no borrar con ella abierta, cerrar de una vez y Konsole
# Los cambios de la rama de un agente (otro ManAgents: `$T/repo` no puede existir, lo crea él con su rama)
AGENTE_DE_MENTIRA=1 CON_CAMBIOS=1 RUTA_DEL_PROYECTO=$T/repo python3 $H/lanzar.py falso 8791 $T/datos-falso > $T/managents-falso.log 2>&1 &
node $H/cambios-agente.mjs $T       # del informe a los cambios, un fichero de cada clase, la rama que avanza, anchos, conservar y borrar la rama
# Lanzar un agente una sola vez (otro ManAgents: la demostración, con un agente simulado que espera a que el guion le dé paso)
LC_ALL=es_ES.UTF-8 MANAGENTS_DEMO_PASO=$T/paso python3 $H/demo-con-agente.py > $T/demo.log 2>&1 &
node $H/lanzar-agente.mjs $T         # «Lanzando…», el segundo rechazado, su estado en la tarea, que falle la consulta de agentes o solo la de una herramienta, parar, borrar y hasta que acaba (código 1 si algo va mal)
# Aprobar su trabajo (otro ManAgents: la demostración, con un GitHub de mentira; `$T/github` no puede existir, lo crea él)
LC_ALL=es_ES.UTF-8 MANAGENTS_DEMO_GITHUB=$T/github python3 $H/demo-con-agente.py > $T/demo.log 2>&1 &
node $H/aprobar-agente.mjs $T        # confirmar, esperar a la CI, dejarla, que falle, volver a intentarlo, fusionado y lo que deja hecho
node $H/detectar.mjs $T sin-opencode # «Abrir con» según lo detectado; sin-modelo y con-modelo, con un OpenCode
                                     # desechable en el PATH (ver «Variables de lanzar.py», abajo)
node $H/editor.mjs $T                # con qué se abren las notas: enlace, orden, orden que falla, Obsidian y nada (arranca él sus ManAgents)
node $H/barras.mjs $T                # las barras de desplazamiento: la de la cabecera, que sale y se arrastra, y los colores (arranca él su ManAgents)

# Con el `claude` de verdad (no envía ningún mensaje: solo /help y /exit)
python3 $H/lanzar.py real 8790 $T/datos-real > $T/managents-real.log 2>&1 &
node $H/real.mjs $T                 # bienvenida, /help, tamaño, recarga, dos sesiones, /exit

# El agente autónomo de verdad y su informe (gasta tokens: un agente por tarea #auto de la bóveda)
RUTA_DEL_PROYECTO=$T/repo SESIONES_REALES=1 MODELO_AGENTE=sonnet TOPE_AGENTE=2 APUNTAR_TERMINAL=1 \
  python3 $H/lanzar.py real 8790 $T/datos > $T/managents.log 2>&1 &
node $H/informe-agente.mjs $T 8790 15   # lanza, informe al vuelo, espera, informes guardados, «Ver el informe», «Adjuntar»

# El agente autónomo con el `opencode` de verdad (sus encargos y el repo de juguete van a quien sirva el modelo)
env HOME=$T/home XDG_CONFIG_HOME=$T/home/.config XDG_DATA_HOME=$T/home/.local/share XDG_STATE_HOME=$T/home/.local/state \
  XDG_CACHE_HOME=$T/home/.cache RUTA_DEL_PROYECTO=$T/repo OPENCODE=<opencode> OPENCODE_MODELO=opencode/big-pickle \
  OPENCODE_DATOS=$T/home/.local/share/opencode TOPE_AGENTE=3 python3 $H/lanzar.py falso 8791 $T/datos-falso > $T/managents-falso.log 2>&1 &
node $H/opencode-agente.mjs $T 8      # lanza tres, para uno, el tope corta otro, informes, conservar, registro, adjuntar, borrar
```

Para `opencode-en-vivo.mjs` (al reanudar, tras un turno, tras `/new` y al recargar) el modelo es de mentira: no hace falta
cuenta y nada sale del equipo. Con OpenCode instalado en una carpeta desechable (en el `PATH`) y `HOME` y `XDG_*` a una casa
desechable, en cada orden:

```bash
# $XDG_CONFIG_HOME/opencode/opencode.json:
# {"model": "mentira/m1", "small_model": "mentira/m1", "share": "disabled", "autoupdate": false, "provider": {"mentira":
#  {"npm": "@ai-sdk/openai-compatible", "options": {"baseURL": "http://127.0.0.1:8799/v1", "apiKey": "x"}, "models": {"m1": {}}}}}
node $H/opencode-modelo.mjs 8799 $T/repo &     # $T/repo: de git, con leida.md, segunda.md, tercera.md y un editada.md que diga «viejo»
(cd $T/repo && opencode run --auto --title "prueba uno" "turno uno" < /dev/null)         # la conversación que se reanuda
OPENCODE_DATOS=$XDG_DATA_HOME/opencode RUTA_DEL_PROYECTO=$T/repo python3 $H/lanzar.py falso 8791 $T/datos-falso > $T/managents-falso.log 2>&1 &
node $H/opencode-en-vivo.mjs $T                # cuando acabe de precalentar; sin escena, SIN_ESCENA=1
```

Para `opencode-agente.mjs`: el `HOME` nuevo hace que OpenCode no lea el `~/.claude` de nadie (sus reglas y skills
irían al modelo); `$T/repo` es un repo git de juguete con su commit; las tres tareas `#auto` se escriben en
`$T/datos-falso/Boveda/Proyectos/ManAgents/Tareas.md` después de arrancar ManAgents: una que acaba sola (con «doble»
en el texto), una que el tope corta («tres veces»: tres `sleep 100`) y una que se para a mano («dos veces»).
Para no mandar tus skills, pon en `$T/datos-falso/Boveda/Agente/Skills/escribir-y-verificar-codigo/SKILL.md` una de
prueba. El ManAgents de prueba sigue en marcha al acabar: `kill` a su pid; las unidades `managents-opencode-*` acaban
solas (o `systemctl --user kill --signal=KILL 'managents-opencode-*'`). Para ver que un agente no escribe fuera de
lo suyo, `$T` no puede estar en `/tmp`, que sí es escribible.

Para `informe-agente.mjs`: `$T/repo` es un repo git de juguete (con su commit) y las tareas `#auto` se
escriben en `$T/datos/Boveda/Proyectos/ManAgents/Tareas.md` después de arrancar ManAgents (lo crea él).
`claude --bg` se niega en una carpeta sin confianza, y un repo git nuevo no la hereda de `~/Projects`:
hay que abrir `claude` una vez en `$T/repo` y aceptar el aviso (la opción marcada es «No, exit»), y
también en `$T/datos/Boveda` si `--add-dir` se queja («Added folder not trusted»).
`MODELO_AGENTE` es el modelo que sale marcado, `TOPE_AGENTE` los minutos del tope (2 para ver cortar
uno sin esperar) y `APUNTAR_TERMINAL=1` hace que «Adjuntar» apunte la orden en `$T/datos/fuera.log` en
vez de abrir Konsole.

Variables de `lanzar.py` para otras pruebas: OpenCode se detecta como en el ManAgents de verdad (en el `PATH`, con
el `model` de su configuración: para una instalación desechable, su `bin` en `PATH` y `XDG_CONFIG_HOME` a su
carpeta); `OPENCODE=<ejecutable>` (y `OPENCODE_MODELO=proveedor/modelo`) lo fija en la configuración y
`OPENCODE_DATOS=<carpeta>` dice de qué base (`opencode.db`) salen sus sesiones (**sin él se lee la del
usuario**, `~/.local/share/opencode`, en solo lectura);
`EDITOR_DE_NOTAS` es la clave `editor`, en JSON;
`IDIOMA=en` lo arranca en inglés (los guiones pulsan por el texto en español);
`RUTA_DEL_PROYECTO=<carpeta>` pone la ficha desechable sobre otra carpeta (para que
un agente que edita no toque este repo); `SESIONES_REALES=1` lee el contexto de `~/.claude/projects` y
`BOVEDA_REAL=1` usa `~/Boveda` (solo lectura) para que el `claude` real no pregunte por confiar en una carpeta
nueva de `--add-dir`: ambas, para ver «En vivo» con el `claude` de verdad.

Con el `opencode` de verdad en un `HOME` nuevo, ManAgents precalienta el plugin de «En vivo» al arrancar
(unos 3 minutos la primera vez) y, mientras tanto, abrir una sesión de OpenCode enseña una barra de carga:
`opencode-precalentar.mjs` lo recorre (barra, «Cancelar», volver a pedirla y la sesión que se abre sola) y no
envía nada al modelo. Para `opencode-fase3.mjs`, espera antes a que acabe (`pgrep -f "debug config"` vacío).

Para parar: `kill -INT` a ManAgents (es su Ctrl+C: después no debe quedar ningún
`claude --add-dir`) y `kill` a Chrome. El pid sale del puerto: `ss -ltnp | grep 8791`. Si
ManAgents se lanzó en segundo plano desde un intérprete no interactivo, ignora SIGINT: `kill` a secas.

Los guiones del `claude` de mentira van en ese orden sobre un ManAgents recién arrancado: el
segundo sigue donde lo deja el primero (con su sesión abierta) y acaba cerrándolas todas; el
tercero y el cuarto abren la suya si no la hay.

Cosas que conviene saber:

- El `claude` de mentira responde a `agents`, `rm` y `stop` con la lista de `MANAGENTS_FALSO_AGENTES` (un JSON
  como el de `claude agents --json`; `lanzar.py` la escribe con `AGENTE_DE_MENTIRA=1`). Sin ella, no hay agentes.
- El `claude` de mentira trabaja con dos teclas: «v» hace un turno como el de la maqueta (lanza
  los ganchos de su `--settings` igual que Claude Code, escribe una transcripción de mentira y
  se queda con un fichero a medio escribir) y «w» lo acaba. Así se ve «En vivo» sin gastar un
  turno de verdad.
- Para abrir el panel, `c.ir(dirección)` y no `Page.navigate`: si la página ya estaba en el
  panel con la llave de un ManAgents anterior, cambiar solo la llave no la recarga.
- La órbita con movimiento: el cliente emula `prefers-reduced-motion`; para ver la llegada de
  la cámara o la onda hay que quitarlo antes de abrir la página (`Emulation.setEmulatedMedia`
  con `no-preference`) y contar con unos 7 cuadros por segundo.

- Con WebGL, xterm no deja el texto de la terminal en la página: lo que pinta cada terminal se
  lee del flujo desde fuera (`escucharFlujo` en `cdp.mjs`); lo visual, de las capturas.
- `--enable-unsafe-swiftshader --use-angle=swiftshader` da WebGL por software (sin
  `--disable-gpu`). Va a pocos cuadros por segundo: se emula `prefers-reduced-motion`.
- Cada sesión del `claude` de verdad deja una carpeta vacía en `~/.claude/session-env/`.
- Si ManAgents se lanza desde una sesión de Claude Code, las sesiones del panel no heredan sus
  marcas (`lanzador.entorno_de_sesion`); las de Konsole, sí.

## Crear un proyecto

Con un Chrome sin ventana en el 9333 (o en `PUERTO_CHROME`) y la demostración, que se borra al salir:

```bash
T=$(mktemp -d)
PYTHONUNBUFFERED=1 LC_ALL=es_ES.UTF-8 bin/managents --demo --no-abrir > $T/demo.log 2>&1 &
node herramientas/navegador/proyecto-nuevo.mjs $T     # capturas en $T
```

## Borrar un proyecto

Igual, en cualquiera de los dos idiomas. Borra todos los de la demostración, que tiene su propia papelera:

```bash
node herramientas/navegador/borrar-proyecto.mjs $T    # capturas en $T
```

## Las reglas

Igual, en cualquiera de los dos idiomas. Convierte el primer proyecto de la demostración en un repo con una regla, así
que necesita una recién arrancada:

```bash
node herramientas/navegador/reglas.mjs $T             # capturas en $T
```

## Los idiomas

Igual, con la demostración en inglés. Recorre la página, avisa de cualquier texto que siga en español teniendo
traducción, mira que la cabecera quepa de 1920 a 400 px y cambia de idioma con una sesión abierta:

```bash
PYTHONUNBUFFERED=1 LC_ALL=en_US.UTF-8 LANGUAGE= bin/managents --demo --no-abrir > $T/demo.log 2>&1 &
node herramientas/navegador/idiomas.mjs $T            # capturas en $T
```

## La leyenda de la escena

Igual, con la demostración. Da una vuelta a la cámara a diez tamaños de ventana y de letra, en tres vistas, y falla si
la leyenda tapa un rótulo o un planeta o si el borde corta un rótulo. Con un Chrome que use la gráfica (las opciones
de «Rehacer las animaciones del README»): por software tarda más de diez minutos. Con ella pasa del minuto y medio;
los tamaños se pueden repartir entre varios Chrome, cada uno con su `PUERTO_CHROME` y su `--user-data-dir`:

```bash
node herramientas/navegador/leyenda.mjs $T                          # todos; capturas en $T
node herramientas/navegador/leyenda.mjs $T 1366x768x16,400x850x24   # solo estos: ancho x alto x letra
```

## Pasar de un proyecto a otro

Igual, con la demostración recién arrancada y un Chrome que use la gráfica. Retrasa, multiplica o corta las respuestas desde
la página, y falla si se pinta un proyecto que no es el elegido, si el sistema de antes sigue girando, si los planetas tardan
en salir o si no se pueden apuntar. También si marcar o archivar tareas, o lanzar un agente con una, justo antes o después de
cambiar de proyecto toca o enseña las de otro. Con `tareas` solo mira esto último, y vale cualquier Chrome:

```bash
node herramientas/navegador/cambio-de-proyecto.mjs $T        # captura en $T
node herramientas/navegador/cambio-de-proyecto.mjs $T tareas # solo las tareas
```

Los demás botones del anterior (servicios, agentes, sesiones, registros e informes), pulsados mientras llega el elegido, van
en otro guion: falla si una orden sale para otro proyecto o si lo que contesta el servidor se pinta en el que no es. Con la
demostración y cualquier Chrome; los servicios, los agentes y las respuestas los pone él, así que no arranca ni borra nada:

```bash
node herramientas/navegador/botones-del-anterior.mjs $T
```

## Los servicios que no contestan

Igual, con la demostración recién arrancada, en cualquiera de los dos idiomas y con cualquier Chrome. La página recibe
respuestas de mentira (nada, a medias, un error, docker sin contestar, lentas o de otro proyecto) y las esperas duran la
décima parte. Falla si el bloque «Servicios» no lo dice, no se recupera solo, parpadea o enseña lo de otro proyecto. Lo mismo
con la ventana del registro de un servicio, que además no puede parar la vigilancia de los servicios ni acumular consultas:

```bash
node herramientas/navegador/servicios-sin-respuesta.mjs $T   # capturas en $T
```

## Las órdenes que no contestan

Con otro ManAgents, al que el guion deja colgado de verdad (`SIGSTOP`) y luego suelta: por eso hay que darle su pid, que no
puede ser el del tuyo. Falla si los botones de un servicio o de un agente no vuelven, si el aviso da la orden por fallida, si
«Tareas archivadas» se queda en «Leyendo…» o pisa lo que se abra después, o si al recuperarse no se ve lo que se cumplió. También
repite las órdenes. Arranca y para una unidad de systemd que no hace nada (`managents-ManAgents-prueba-sin-respuesta`). Con
`IDIOMA=en` en `lanzar.py`, en inglés. `$T/repo` es un repo de juguete; tarda unos dos minutos:

```bash
AGENTE_DE_MENTIRA=1 SERVICIO_DE_PRUEBA=1 RUTA_DEL_PROYECTO=$T/repo \
  python3 herramientas/navegador/lanzar.py falso 8791 $T/datos-falso > $T/managents-falso.log 2>&1 & PID=$!
node herramientas/navegador/ordenes-sin-respuesta.mjs $T $PID   # capturas en $T
```

Lo mismo al lanzar un agente, aprobar su trabajo, marcar una tarea y leer el proyecto, con la demostración y su agente
simulado (`$T/github` no puede existir, lo crea ella). Falla también si se ofrece lanzar otro sin saber si ya hay uno. Tarda
menos de un minuto:

```bash
LC_ALL=es_ES.UTF-8 MANAGENTS_DEMO_GITHUB=$T/github \
  python3 herramientas/navegador/demo-con-agente.py > $T/demo.log 2>&1 & PID=$!
node herramientas/navegador/agente-sin-respuesta.mjs $T $PID   # capturas en $T
```

## Las tarjetas de cifras

Igual, en cualquiera de los dos idiomas (en inglés las palabras son más largas). Recorre todos los proyectos a
diecisiete tamaños de ventana y de letra y falla si algo se sale del hueco de su tarjeta o pisa a otro. Va sin la
escena, así que vale cualquier Chrome y tarda menos de veinte segundos:

```bash
node herramientas/navegador/indicadores.mjs $T                      # todos; capturas en $T
node herramientas/navegador/indicadores.mjs $T 400x850x24           # solo este: ancho x alto x letra
```

## Rehacer las animaciones del README

Casi todas son de la aplicación de escritorio. Las graba `herramientas/escritorio/grabar-readme.py` en un KWin virtual,
sin abrir ninguna ventana en tu pantalla; hacen falta KWin, `python-gobject` y `ffmpeg`, y la aplicación compilada
(`cargo build --release`) o su ruta en `MANAGENTS_ESCRITORIO`. Escenas: `cabina`, `sesion`, `notas`, `servicios` y
`agente`, en `es` o en `en`:

```bash
T=$(mktemp -d)
python3 herramientas/escritorio/grabar-readme.py $T agente es && cp $T/agente.webp docs/imagenes/      # en inglés, a docs/imagenes/en/
```

Hasta tres a la vez van a su ritmo; con cinco se pierden cuadros. `servicios`, siempre sola. El ratón pulsa en puntos fijos,
distintos en cada idioma: si cambia el reparto de la ventana, hay que ajustarlos y mirar el resultado antes de guardarlo.
Todas salen a 1440 × 900, sin encoger: más pequeñas, el texto se ve borroso en una pantalla densa. `agente` lleva también un
GitHub de mentira, para aprobar su trabajo.

### Las de la web

Del panel web solo sale `varias-sesiones`, pero el guion sabe grabar todas. Sobre la demostración, así que no sale nada de nadie. `demo-con-agente.py` es `managents --demo` con un agente
autónomo simulado: el modelo es de mentira, pero el worktree, las pruebas, el commit y el informe son de
verdad, en su carpeta temporal. Aquí Chrome usa la gráfica: con `swiftshader` la escena va a 3 cuadros por
segundo.

Escenas: `cabina`, `sesion`, `notas`, `varias-sesiones`, `servicios` y `agente`. Cada una necesita una
demostración recién arrancada, porque deja su rastro (tareas archivadas, sesiones, un agente):

```bash
E=varias-sesiones; T=$(mktemp -d)
D=1.13207547   # 1440 entre el ancho de la escena: 1272 en `varias-sesiones`, 1440 en `sesion` y 1280 en las demás
google-chrome-stable --headless=new --remote-debugging-port=9333 --user-data-dir=$T/perfil --force-device-scale-factor=$D \
  --use-angle=gl --enable-gpu --ignore-gpu-blocklist --window-size=1440,900 --no-first-run about:blank > $T/chrome.log 2>&1 &
LC_ALL=es_ES.UTF-8 python3 herramientas/navegador/demo-con-agente.py > $T/demo.log 2>&1 &
node herramientas/navegador/grabar-readme.mjs $T $E     # $T/$E.mkv
ffmpeg -y -i $T/$E.mkv -vf fps=12 -c:v libwebp_anim -quality 75 -loop 0 docs/imagenes/$E.webp
kill %1 %2
```

Las del README en inglés, que usan también los demás idiomas menos el español, van en `docs/imagenes/en/`: `LC_ALL=en_US.UTF-8 LANGUAGE=` en la demostración e
`IDIOMA=en` en `grabar-readme.mjs`.

Se pueden grabar varias a la vez con otro puerto (`PUERTO_CHROME`), menos `servicios`: arranca una web de
verdad en el 8765 y las demás la verían en marcha.
Cada una deja unos 50 MB de perfil de Chrome en `$T/perfil`: bórralo al acabar, que si `/tmp` se llena la
grabación falla con «Disk quota exceeded».
El registro de esa web solo enseña lo de la demostración en curso: el diario de systemd guarda también lo de las
grabaciones anteriores.
