- The closed-DC backup install (`dc_backup`) now creates each secret file it stages locally with mode 0600 from the
  start, so under a permissive umask it is never briefly readable by other local users. The staging directory was
  already private, so this closes a window and needs no action (#343).
