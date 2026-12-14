- Fix: `dk <env> host create` (and `host --write`) no longer rewrite the whole `info.yaml` when they set
  `docker_host`: they replace that one line (or append it), so comments, quoting, indentation and CRLF line endings
  stay and the diff is just the key. If the file can't be edited safely (a duplicated or multi-line `docker_host`,
  several YAML documents, a BOM, invalid YAML) dk leaves it untouched and says what to set by hand; `host create`
  then reports that `docker_host` is unset instead of suggesting `host --write` (#323).
