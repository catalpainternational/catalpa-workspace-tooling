- For a project that declares the pgBackRest S3 key and secret as compose secrets, `dk` now also reads the
  `db` image's `io.catalpa.db.contract` label where it checks for `pgbackrest-secret-conf`. An image with no
  label gets a warning and works as before; one older than contract 1 is refused (#391).
