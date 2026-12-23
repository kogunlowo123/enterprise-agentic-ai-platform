#!/bin/sh
# Creates two databases with separate owners so the platform and the tool
# server cannot read each other's data. Runs once, on first start of the volume.
set -eu

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<SQL
CREATE ROLE platform_app LOGIN PASSWORD '${PLATFORM_DB_PASSWORD}';
CREATE ROLE tool_app LOGIN PASSWORD '${TOOL_DB_PASSWORD}';
CREATE DATABASE platform OWNER platform_app;
CREATE DATABASE tooldata OWNER tool_app;
REVOKE ALL ON DATABASE platform FROM PUBLIC;
REVOKE ALL ON DATABASE tooldata FROM PUBLIC;
SQL
