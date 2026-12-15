- `dk <env> zabbix install --dry-run` no longer prints the Zabbix agent's `ZBX_TLSPSK` in its env-file preview: it
  shows `<redacted>`. The `$ <command>` line dk echoes before it runs a command (for example `-e KEY=VALUE` options)
  and the `diff` output go through the same helper (`catalpa_tooling/redact.py`), which is now the one place that
  decides what counts as a secret (#333).
