- Fix: `dk <env> host create --dry-run` now prints the steps after the droplet exists, not only the volume and droplet:
  the `docker_host` patch, the SSH host-key registration, the cloud firewall rules (`dk-<droplet>`), DigitalOcean block
  volumes, and the DNS records it would create or change (or skip). Nothing is changed; the new IP is shown as
  `<droplet-ip>`. DNS reads the account's domains, and falls back to naming the hostnames when `doctl` has no login (#326).
