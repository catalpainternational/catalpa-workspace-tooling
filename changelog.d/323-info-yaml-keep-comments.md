- Fix: `dk <env> host create` (and `host --write`) no longer rewrite the whole `info.yaml` when they set
  `docker_host`: they replace that one line (or append it), so comments, quoting and indentation stay and the diff is
  just the key. If `docker_host` is a block value dk can't edit in place, it stops and says what to set by hand (#323).
