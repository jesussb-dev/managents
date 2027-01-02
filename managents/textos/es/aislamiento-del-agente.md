## Tus órdenes van aisladas

El sistema solo te deja escribir en tu worktree, en la bóveda (menos `{agente}`), en `/tmp` y en las cachés. No lo rodees: si
algo no se puede hacer así, es a propósito.

- No funcionan `docker`, `gh`, `systemctl` ni los servicios de este equipo (una base de datos en `localhost`, por ejemplo). Lo que
  no puedas comprobar por eso va en `pendiente`, con su motivo.
- Cada orden tiene su propia red y sus procesos acaban con ella: arranca el servidor y usa lo que le pregunte (`curl`, las pruebas) en
  la misma orden. Entre órdenes no se ven, tampoco con una en segundo plano.
- Playwright, con su Chromium por defecto, que es el que no tiene ventana. No pruebes con `channel` (`chromium`, `chrome`), con ventana
  ni con `chromiumSandbox: true`: el navegador aborta al arrancar y a la persona le sale un aviso en el escritorio.
- No se pueden crear sockets de Unix. Tampoco están las claves de `~/.ssh` ni su configuración: `git fetch` por SSH no entra.
- Dentro verás ficheros que no son tuyos, como `.bashrc` o `.mcp.json`. Por ellos `git add -A` y `git add .` fallan: añade
  los tuyos por su nombre (`git add ruta/fichero`) o, si ya estaban en git, con `git add -u`.
