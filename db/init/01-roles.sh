#!/bin/sh
set -eu
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    -v app_password="$FLOWER_APP_DB_PASSWORD" <<'SQL'
CREATE ROLE flower_api LOGIN PASSWORD :'app_password';
REVOKE ALL ON DATABASE flowers FROM PUBLIC;
GRANT CONNECT ON DATABASE flowers TO flower_api;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO flower_api;
SQL
