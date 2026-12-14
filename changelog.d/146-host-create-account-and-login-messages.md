- `dk <env> host create` says which account and project it will use before it does anything (the doctl context,
  from `digitalocean.context` or `--context`, and the project). A missing doctl login now says what to run: `access token
  is required` for an unknown or empty context names the context and `dk digoc auth init --context NAME`, and
  `host create --dry-run` without a login shows the plan (noting that the SSH keys couldn't be listed) instead of a
  traceback. A Fedora CoreOS droplet that never answers SSH is reported as a probable failed first boot
  (coreos/ignition#2314) with the destroy-and-recreate commands, instead of an `ssh-keyscan` retry (part of #146).
