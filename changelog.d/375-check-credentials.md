- `dk <env> check` on a rendered-host (quadlet) env now applies the same credentials rule and fix text as
  `host provision` and the `host create` preflight: a secret that is empty or missing in `credentials.yaml`,
  or a composed secret that is empty, whitespace-only, has a line break or is wrapped in quotes, fails it.
  It runs only for `check` itself (not the host commands), when sops is on PATH and a `credentials.yaml`
  exists; otherwise one line says the credentials were not checked and the exit code is unchanged. With sops
  on PATH but no usable key, `check` now exits 1 where it passed before. Decrypted text that is not valid YAML
  no longer leaks the parser's message (it quotes the offending line); every `sops -d` caller now prints
  fixed text (#375).
