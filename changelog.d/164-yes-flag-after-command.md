- A `-y`/`--yes` after the command of `manage`, `exec`, `run`, `docker` or `compose exec|run` now reaches that
  command instead of being taken as dk's. dk's own flag goes before the command: `dk dev --yes manage …`.
  `compose down -v --yes` and the other commands are unchanged (#164).
