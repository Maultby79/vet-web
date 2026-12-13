#!/bin/sh
# Runs once, the first time the database volume is created.
# The app connects as "vetweb", which is deliberately NOT a superuser and NOT allowed to bypass
# row-level security. (If it could, the school-separation lock in the database would do nothing.)
set -e
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<SQL
CREATE ROLE vetweb LOGIN PASSWORD '${VET_DB_PASSWORD}' NOSUPERUSER NOBYPASSRLS CREATEDB;
CREATE DATABASE vetweb OWNER vetweb;
SQL
