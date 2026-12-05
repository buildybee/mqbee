#!/usr/bin/env bash
set -euo pipefail

if [[ $(id -u) -ne 0 || $# -ne 1 ]]; then
    echo "Usage (as root): $0 <public-ipv4-address>" >&2
    exit 2
fi

broker_ip=$1
python3 -c 'import ipaddress, sys; ipaddress.IPv4Address(sys.argv[1])' "$broker_ip"
app_dir=$(cd "$(dirname "$0")/.." && pwd)
if [[ $app_dir != /opt/beegreen-mqtt ]]; then
    echo "Install this project at /opt/beegreen-mqtt before running setup" >&2
    exit 2
fi

for directory in "$app_dir/acme" "$app_dir/acme/etc" "$app_dir/acme/lib" \
                 "$app_dir/acme/log" "$app_dir/secrets/web"; do
    [[ -d $directory ]] || install -d -m 0700 "$directory"
done
install -d -m 0755 "$app_dir/runtime"

podman image exists docker.io/certbot/certbot:latest || podman pull docker.io/certbot/certbot:latest
podman image exists docker.io/library/caddy:2 || podman pull docker.io/library/caddy:2

cert_dir="$app_dir/acme/etc/live/beegreen-web"
if [[ ! -s $cert_dir/fullchain.pem || ! -s $cert_dir/privkey.pem ]] || \
   ! openssl x509 -in "$cert_dir/fullchain.pem" -noout -checkip "$broker_ip" >/dev/null 2>&1; then
    podman run --rm --network host \
        --volume "$app_dir/acme/etc:/etc/letsencrypt:Z" \
        --volume "$app_dir/acme/lib:/var/lib/letsencrypt:Z" \
        --volume "$app_dir/acme/log:/var/log/letsencrypt:Z" \
        docker.io/certbot/certbot:latest certonly --standalone \
        --required-profile shortlived --ip-address "$broker_ip" \
        --cert-name beegreen-web --non-interactive --agree-tos \
        --register-unsafely-without-email
fi

openssl x509 -in "$cert_dir/fullchain.pem" -noout -checkip "$broker_ip"
openssl x509 -in "$cert_dir/fullchain.pem" -noout -checkend 0
install -m 0644 "$cert_dir/fullchain.pem" "$app_dir/secrets/web/fullchain.pem"
install -m 0600 "$cert_dir/privkey.pem" "$app_dir/secrets/web/privkey.pem"

sed "s/{{BROKER_IP}}/$broker_ip/g" "$app_dir/deploy/Caddyfile.template" > "$app_dir/runtime/Caddyfile"
chmod 0644 "$app_dir/runtime/Caddyfile"

podman run --rm \
    --volume "$app_dir/runtime/Caddyfile:/etc/caddy/Caddyfile:ro,Z" \
    --volume "$app_dir/secrets/web:/etc/caddy/certs:ro,Z" \
    docker.io/library/caddy:2 caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile

install -m 0644 "$app_dir/deploy/quadlet/beegreen-web.container" /etc/containers/systemd/beegreen-web.container
chmod 0755 "$app_dir/deploy/renew-web-cert.sh"
install -m 0644 "$app_dir/deploy/beegreen-web-cert-renew.service" /etc/systemd/system/beegreen-web-cert-renew.service
install -m 0644 "$app_dir/deploy/beegreen-web-cert-renew.timer" /etc/systemd/system/beegreen-web-cert-renew.timer
systemctl daemon-reload
systemctl restart beegreen-web.service
systemctl enable --now beegreen-web-cert-renew.timer
curl --retry 5 --retry-connrefused --retry-delay 1 --max-time 5 --silent --show-error --fail \
    "https://$broker_ip/api/health"
echo "Public dashboard ready: https://$broker_ip/"
