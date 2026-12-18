- `dk <env> check` on a rendered host applies the same credentials rule and fix text as `host provision`
  and `host create`: an empty, whitespace-only or otherwise unusable secret in `credentials.yaml` now fails it.
  It runs only when sops is on PATH and a `credentials.yaml` exists; otherwise one line says the credentials
  were not checked and the exit code is unchanged (#375).
