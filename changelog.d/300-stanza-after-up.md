- Fix: on a compose env with `render: true` and pgBackRest write credentials, `dk <env>` (and `dk <env> compose up`
  that starts `db`) now creates the pgBackRest stanza right after the `up` if it is missing, so a fresh host's `db`
  restarts (every ~10 s, archive-push exit 103) only for the seconds until the stanza exists, not until someone
  runs `db configure stanza-create` (#300).
  Best effort: a failure warns and names the manual command, never fails the deploy. `stanza-create` also waits up
  to 60 s (wall clock) for initdb, and stops at once if `db` has exited. The stanza fallback to `info.yaml` for `secrets push` (#298) was
  already in. FCOS is unchanged.
