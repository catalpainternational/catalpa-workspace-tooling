# STUB (PR 2b, red phase): every function exits 99 so the tests fail until the real library lands.
CATALPA_DB_INIT_LIB=1
for _f in check_secret_file create_role create_database grant_app_all grant_readonly psql table_exists set_password describe; do
	eval "catalpa_${_f}() { echo 'catalpa-db: stub' >&2; exit 99; }"
done
unset _f
