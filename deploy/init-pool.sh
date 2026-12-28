#!/bin/sh
# Run once on an empty TimescaleDB volume, after the image installs the extension.
set -eu
: "${POOL_DB_PASSWORD:?set a dedicated pool password}"
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" <<'SQL'
\getenv pool_password POOL_DB_PASSWORD
BEGIN;
CREATE ROLE pool LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD :'pool_password';
GRANT CONNECT, TEMPORARY ON DATABASE pool TO pool;
GRANT USAGE, CREATE ON SCHEMA public TO pool;
COMMIT;
SQL
