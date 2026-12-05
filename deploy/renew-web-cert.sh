#!/usr/bin/env bash
set -euo pipefail

app_dir=/opt/beegreen-mqtt
cert_dir="$app_dir/acme/etc/live/beegreen-web"
web_cert_dir="$app_dir/secrets/web"

if [[ $(id -u) -ne 0 ]]; then
    echo "Run certificate renewal as root" >&2
    exit 2
fi

before=
if [[ -s $cert_dir/fullchain.pem ]]; then
    before=$(openssl x509 -in "$cert_dir/fullchain.pem" -noout -fingerprint -sha256)
fi

podman run --rm --network host \
    --volume "$app_dir/acme/etc:/etc/letsencrypt:Z" \
    --volume "$app_dir/acme/lib:/var/lib/letsencrypt:Z" \
    --volume "$app_dir/acme/log:/var/log/letsencrypt:Z" \
    docker.io/certbot/certbot:latest renew --non-interactive --no-random-sleep-on-renew

test -s "$cert_dir/fullchain.pem"
test -s "$cert_dir/privkey.pem"
after=$(openssl x509 -in "$cert_dir/fullchain.pem" -noout -fingerprint -sha256)

if [[ $before != "$after" || ! -s $web_cert_dir/fullchain.pem || ! -s $web_cert_dir/privkey.pem ]]; then
    install -m 0644 "$cert_dir/fullchain.pem" "$web_cert_dir/fullchain.pem"
    install -m 0600 "$cert_dir/privkey.pem" "$web_cert_dir/privkey.pem"
fi

if systemctl is-active --quiet beegreen-web.service; then
    podman exec beegreen-web caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile
fi
