#!/usr/bin/env bash
set -euo pipefail

app_dir=/opt/beegreen-mqtt
cert_dir="$app_dir/acme/etc/live/beegreen-web"
web_cert_dir="$app_dir/secrets/web"
mqtt_cert_dir="$app_dir/certs"

if [[ $(id -u) -ne 0 ]]; then
    echo "Run certificate renewal as root" >&2
    exit 2
fi

podman run --rm --network host \
    --volume "$app_dir/acme/etc:/etc/letsencrypt:Z" \
    --volume "$app_dir/acme/lib:/var/lib/letsencrypt:Z" \
    --volume "$app_dir/acme/log:/var/log/letsencrypt:Z" \
    docker.io/certbot/certbot:latest renew --non-interactive --no-random-sleep-on-renew

test -s "$cert_dir/fullchain.pem"
test -s "$cert_dir/privkey.pem"
openssl x509 -in "$cert_dir/fullchain.pem" -noout -checkend 0
cmp -s <(openssl x509 -in "$cert_dir/fullchain.pem" -noout -pubkey) \
       <(openssl pkey -in "$cert_dir/privkey.pem" -pubout)

if ! cmp -s "$cert_dir/fullchain.pem" "$web_cert_dir/fullchain.pem" || \
    ! cmp -s "$cert_dir/privkey.pem" "$web_cert_dir/privkey.pem"; then
    install -m 0644 "$cert_dir/fullchain.pem" "$web_cert_dir/fullchain.pem"
    install -m 0600 "$cert_dir/privkey.pem" "$web_cert_dir/privkey.pem"
fi

if systemctl is-active --quiet beegreen-web.service; then
    podman exec beegreen-web caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile
fi

# Deployments using the public certificate for MQTT provision these two files.
if [[ -f $mqtt_cert_dir/wss-fullchain.pem && -f $mqtt_cert_dir/wss-privkey.pem ]] && \
    { ! cmp -s "$cert_dir/fullchain.pem" "$mqtt_cert_dir/wss-fullchain.pem" ||
      ! cmp -s "$cert_dir/privkey.pem" "$mqtt_cert_dir/wss-privkey.pem"; }; then
    install -m 0644 "$cert_dir/fullchain.pem" "$mqtt_cert_dir/wss-fullchain.pem"
    install -m 0600 "$cert_dir/privkey.pem" "$mqtt_cert_dir/wss-privkey.pem"
    systemctl try-restart beegreen-nanomq.service
fi
