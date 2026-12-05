#!/bin/sh
set -eu

case "$MYSQL_DATABASE:$APP_DB_USER" in
    *[!A-Za-z0-9_:]*)
        echo "MYSQL_DATABASE and APP_DB_USER may contain only letters, numbers, and underscores" >&2
        exit 1
        ;;
esac

case "$APP_DB_PASSWORD" in
    *[!A-Fa-f0-9]*)
        echo "APP_DB_PASSWORD must be a hexadecimal value generated with openssl rand -hex" >&2
        exit 1
        ;;
esac

attempt=0
until mysqladmin -h "${MYSQL_HOST:-127.0.0.1}" -uroot -p"$MYSQL_ROOT_PASSWORD" ping --silent; do
    attempt=$((attempt + 1))
    if [ "$attempt" -ge 30 ]; then
        echo "MySQL TCP listener did not become ready" >&2
        exit 1
    fi
    sleep 2
done

mysql -h "${MYSQL_HOST:-127.0.0.1}" -uroot -p"$MYSQL_ROOT_PASSWORD" "$MYSQL_DATABASE" <<SQL
CREATE USER IF NOT EXISTS '$APP_DB_USER'@'%' IDENTIFIED BY '$APP_DB_PASSWORD';
GRANT SELECT, INSERT, UPDATE, DELETE ON \`$MYSQL_DATABASE\`.* TO '$APP_DB_USER'@'%';
FLUSH PRIVILEGES;
SQL

if [ -n "${SCHEMA_PATH:-}" ]; then
    mysql -h "${MYSQL_HOST:-127.0.0.1}" -uroot -p"$MYSQL_ROOT_PASSWORD" < "$SCHEMA_PATH"
fi

if [ -n "${USER_ID_MIGRATION_PATH:-}" ]; then
    mysql -h "${MYSQL_HOST:-127.0.0.1}" -uroot -p"$MYSQL_ROOT_PASSWORD" < "$USER_ID_MIGRATION_PATH"
fi