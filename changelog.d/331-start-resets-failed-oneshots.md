- `dk <env> start` on a quadlet env clears failed one-shots (`migrate`, `collectstatic`) that are `PartOf=` the units it
  starts, so one that failed at boot runs again with `django` (#331).
