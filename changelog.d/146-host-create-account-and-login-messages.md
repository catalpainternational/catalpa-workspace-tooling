- `dk <env> host create` says which account and project it will use before it does anything (the doctl context,
  from `digitalocean.context` or `--context`, and the project). A missing doctl login now says what to run: `access token
  is required` for an unknown or empty context names the context and `doctl auth init --context NAME` (and `doctl auth list` to see the contexts), and
  `host create --dry-run` without a login shows the plan (noting that the SSH keys couldn't be listed) instead of a
  traceback. A Fedora CoreOS droplet that doesn't answer SSH in time gets advice to check the cloud firewall and wait, then to
  suspect a failed first boot (coreos/ignition#2314) and recreate it (commands carry `--context`), instead of an
  `ssh-keyscan` retry (part of #146).
