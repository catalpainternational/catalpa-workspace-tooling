- Fix: `dk <env> host create --dry-run` now fails exactly as the real run does when no DigitalOcean project is
  configured (no `--project`, no `digitalocean.project_name` / `project_id`), instead of printing a plan with a
  `<project-id>` placeholder and exiting 0. `dk digoc droplets create --dry-run` does the same (#325).
