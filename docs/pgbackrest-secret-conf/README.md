# pgbackrest-secret-conf has moved

The helper, its test suite and the db image that ships it are in [`images/db/`](../../images/db/README.md)
(#391). What stays here:

- `test-dk-read-recovery.sh` and `local-e2e/`: dk's read-recovery end-to-end rig. It still builds its own stub
  image from `local-e2e/` with **its own copy** of the helper, so that copy can drift from
  `images/db/pgbackrest-secret-conf`; retargeting it at the real image is a follow-up.

The contract the helper implements is in [PGBACKREST_ENV.md](../PGBACKREST_ENV.md) ("contract v1") and the list of
what dk assumes of the image is [DB_IMAGE_CONTRACT.md](../DB_IMAGE_CONTRACT.md).
