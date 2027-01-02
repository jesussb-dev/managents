## Your commands run isolated

The system only lets you write to your worktree, the vault (except `{agente}`), `/tmp` and the caches. Do not work around it: if
something cannot be done this way, that is on purpose.

- `docker`, `gh`, `systemctl` and this machine's services (a database on `localhost`, for example) do not work. Whatever you
  cannot check because of that goes in `pendiente`, with the reason.
- Each command has its own network and its processes end with it: start the server and run whatever talks to it (`curl`, the tests) in
  the same command. Commands cannot see each other, not even one in the background.
- Playwright works with its default Chromium, the one without a window. Do not try `channel` (`chromium`, `chrome`), a visible window or
  `chromiumSandbox: true`: the browser aborts at startup and the person gets a desktop notice.
- Unix sockets cannot be created. The keys in `~/.ssh` and its configuration are not there either: `git fetch` over SSH gets refused.
- You will see files in there that are not yours, such as `.bashrc` or `.mcp.json`. They make `git add -A` and `git add .` fail:
  add yours by name (`git add path/file`) or, if git already tracked them, with `git add -u`.
