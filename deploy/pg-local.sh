#!/bin/sh
# Postgres for the offline compose override (base image built from the host filesystem).
set -e
mkdir -p /tmp && chmod 1777 /tmp
BIN=/usr/lib/postgresql/16/bin
export PGDATA=/var/lib/postgresql/data/pg
mkdir -p "$PGDATA" /var/run/postgresql
chown -R postgres:postgres /var/lib/postgresql /var/run/postgresql
if [ ! -s "$PGDATA/PG_VERSION" ]; then
  su postgres -s /bin/sh -c "$BIN/initdb -D $PGDATA -U pdesk --auth-host=trust --auth-local=trust >/dev/null"
  echo "host all all 0.0.0.0/0 trust" >> "$PGDATA/pg_hba.conf"
  su postgres -s /bin/sh -c "$BIN/pg_ctl -D $PGDATA -o '-k /tmp' -w start >/dev/null && $BIN/createdb -h /tmp -U pdesk pdesk && $BIN/pg_ctl -D $PGDATA -w stop >/dev/null"
fi
exec su postgres -s /bin/sh -c "exec $BIN/postgres -D $PGDATA -c listen_addresses='*' -k /tmp"
