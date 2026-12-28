## Your commands run isolated

The system only lets you write to your worktree, the vault (except `{agente}`), `/tmp` and the caches. Do not work around it: if
something cannot be done this way, that is on purpose.

- `docker`, `gh`, `systemctl` and this machine's services (a database on `localhost`, for example) do not work. Whatever you
  cannot check because of that goes in `pendiente`, with the reason.
- You will see files in there that are not yours, such as `.bashrc` or `.mcp.json`. They make `git add -A` and `git add .` fail:
  add yours by name (`git add path/file`) or, if git already tracked them, with `git add -u`.
