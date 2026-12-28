## Tus órdenes van aisladas

El sistema solo te deja escribir en tu worktree, en la bóveda (menos `{agente}`), en `/tmp` y en las cachés. No lo rodees: si
algo no se puede hacer así, es a propósito.

- No funcionan `docker`, `gh`, `systemctl` ni los servicios de este equipo (una base de datos en `localhost`, por ejemplo). Lo que
  no puedas comprobar por eso va en `pendiente`, con su motivo.
- Dentro verás ficheros que no son tuyos, como `.bashrc` o `.mcp.json`. Por ellos `git add -A` y `git add .` fallan: añade
  los tuyos por su nombre (`git add ruta/fichero`) o, si ya estaban en git, con `git add -u`.
