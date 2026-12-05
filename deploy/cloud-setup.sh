#!/usr/bin/env bash
set -euo pipefail

if [[ $(id -u) -ne 0 || $# -ne 1 ]]; then
    echo "Usage (as root): $0 <broker-public-ip>" >&2
    exit 2
fi

broker_ip=$1
app_dir=$(cd "$(dirname "$0")/.." && pwd)
if [[ $app_dir != /opt/beegreen-mqtt ]]; then
    echo "Install this project at /opt/beegreen-mqtt before running setup" >&2
    exit 2
fi

for directory in "$app_dir/secrets" "$app_dir/secrets/tls" "$app_dir/certs" "$app_dir/database"; do
    [[ -d $directory ]] || install -d -m 0700 "$directory"
done
install -d -m 0755 "$app_dir/runtime/acl" /etc/containers/systemd

mysql_env="$app_dir/secrets/mysql.env"
auth_env="$app_dir/secrets/auth.env"
db_init_env="$app_dir/secrets/db-init.env"

if [[ ! -e $mysql_env && ! -e $auth_env && ! -e $db_init_env ]]; then
    umask 077
    mysql_password=$(openssl rand -hex 32)
    app_password=$(openssl rand -hex 32)
    jwt_secret=$(openssl rand -hex 32)
    printf 'MYSQL_ROOT_PASSWORD=%s\nMYSQL_DATABASE=vernemq_db\n' "$mysql_password" > "$mysql_env"
    printf 'DB_HOST=mysql\nDB_NAME=vernemq_db\nDB_USER=beegreen_api\nDB_PASSWORD=%s\nJWT_SECRET_KEY=%s\nNANOMQ_ACL_MODE=http\nCORS_ALLOWED_ORIGINS=\n' "$app_password" "$jwt_secret" > "$auth_env"
    printf 'MYSQL_HOST=mysql\nMYSQL_ROOT_PASSWORD=%s\nMYSQL_DATABASE=vernemq_db\nAPP_DB_USER=beegreen_api\nAPP_DB_PASSWORD=%s\nSCHEMA_PATH=/migrations/init.sql\nUSER_ID_MIGRATION_PATH=/migrations/migrate-user-ids.sql\n' "$mysql_password" "$app_password" > "$db_init_env"
elif [[ ! -s $mysql_env || ! -s $auth_env || ! -s $db_init_env ]]; then
    echo "Cloud secret files are incomplete; refusing to replace existing credentials" >&2
    exit 1
fi

if [[ ! -s $app_dir/certs/cert.pem || ! -s $app_dir/certs/key.pem || ! -s $app_dir/certs/ca.pem ]] || \
   ! openssl x509 -in "$app_dir/certs/cert.pem" -noout -checkip "$broker_ip" >/dev/null 2>&1 || \
   ! openssl x509 -in "$app_dir/certs/cert.pem" -noout -checkend 0 >/dev/null 2>&1; then
    CERT_DIR="$app_dir/secrets/tls" sh "$app_dir/scripts/refresh-local-tls.sh" "$broker_ip"
    install -m 0600 "$app_dir/secrets/tls/key.pem" "$app_dir/certs/key.pem"
    install -m 0644 "$app_dir/secrets/tls/cert.pem" "$app_dir/certs/cert.pem"
    install -m 0644 "$app_dir/secrets/tls/ca.pem" "$app_dir/certs/ca.pem"
fi

podman build -t localhost/beegreen-auth:cloud -f "$app_dir/deploy/containers/Containerfile.auth" "$app_dir"
podman build -t localhost/beegreen-nanomq:cloud -f "$app_dir/deploy/containers/Containerfile.nanomq" "$app_dir"

for file in "$app_dir"/deploy/quadlet/beegreen-backend.network \
            "$app_dir"/deploy/quadlet/beegreen-public.network \
            "$app_dir"/deploy/quadlet/beegreen-mysql.container \
            "$app_dir"/deploy/quadlet/beegreen-auth.container \
            "$app_dir"/deploy/quadlet/beegreen-nanomq.container; do
    install -m 0644 "$file" "/etc/containers/systemd/$(basename "$file")"
done
install -m 0644 "$app_dir/deploy/beegreen-db-init.service" /etc/systemd/system/beegreen-db-init.service

systemctl daemon-reload
if systemctl is-active --quiet beegreen-nanomq.service; then
    systemctl restart beegreen-auth.service
    systemctl restart beegreen-nanomq.service
else
    systemctl start beegreen-nanomq.service
fi
for service in beegreen-mysql.service beegreen-auth.service beegreen-nanomq.service; do
    systemctl is-active --quiet "$service"
done
echo "BeeGreen MQTT is running. Trust $app_dir/certs/ca.pem in MQTT clients."
