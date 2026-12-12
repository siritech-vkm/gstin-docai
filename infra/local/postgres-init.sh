#!/bin/sh
# Local/dev only: creates the owner and app roles plus the database.
# Production roles are created by infra (Terraform + Secrets Manager), never with these passwords.
set -eu
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" <<SQL
CREATE ROLE gstin_owner LOGIN PASSWORD '${GSTIN_OWNER_PASSWORD}';
CREATE ROLE gstin_app LOGIN PASSWORD '${GSTIN_APP_PASSWORD}' NOBYPASSRLS;
CREATE DATABASE gstin OWNER gstin_owner;
REVOKE ALL ON DATABASE gstin FROM PUBLIC;
GRANT CONNECT ON DATABASE gstin TO gstin_app;
SQL
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname gstin <<SQL
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
ALTER SCHEMA public OWNER TO gstin_owner;
SQL
