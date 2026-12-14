- `dk <env> host create` on an env whose droplet already exists warns when that droplet's image, size or region
  differs from what was requested (e.g. a changed `digitalocean.image`), and says they apply only to a new droplet.
  It still reuses the droplet and continues; both the droplet in the project and one outside it are checked (#160).
