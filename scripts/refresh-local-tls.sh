#!/bin/sh
set -eu

identity=${1:-${BROKER_TLS_IDENTITY:-}}
if [ -z "$identity" ]; then
    echo "Usage: $0 <broker DNS name or static IP address>" >&2
    exit 1
fi

case "$identity" in
    *[!A-Za-z0-9.-]* | .* | *..* | *.)
        echo "Broker identity contains unsupported characters" >&2
        exit 1
        ;;
esac

case "$identity" in
    *[!0-9.]* ) subject_alt_name="DNS:$identity" ;;
    * ) subject_alt_name="IP:$identity" ;;
esac

script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
project_dir=$(CDPATH= cd -- "$script_dir/.." && pwd)
certificate_dir=${CERT_DIR:-"$project_dir/certs"}
ca_key="$certificate_dir/ca.key"
ca_cert="$certificate_dir/ca.pem"
server_key="$certificate_dir/key.pem"
server_cert="$certificate_dir/cert.pem"
server_leaf_cert="$certificate_dir/server-cert.pem"
extension_file=$(mktemp)

cleanup() {
    rm -f "$extension_file"
}
trap cleanup EXIT INT TERM

mkdir -p "$certificate_dir"

has_valid_ca() {
    [ -s "$ca_key" ] && [ -s "$ca_cert" ] && openssl x509 -in "$ca_cert" -noout -ext basicConstraints 2>/dev/null | grep -q 'CA:TRUE'
}

if [ "${ROTATE_CA:-0}" = "1" ] || ! has_valid_ca; then
    openssl req -x509 -newkey rsa:2048 -nodes \
        -keyout "$ca_key" \
        -out "$ca_cert" \
        -days 3650 \
        -subj "/CN=BeeGreen Local MQTT CA" \
        -addext "basicConstraints=critical,CA:TRUE" \
        -addext "keyUsage=critical,keyCertSign,cRLSign" \
        -addext "subjectKeyIdentifier=hash"
fi

cat > "$extension_file" <<EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=$subject_alt_name
authorityKeyIdentifier=keyid,issuer
subjectKeyIdentifier=hash
EOF

openssl req -newkey rsa:2048 -nodes \
    -keyout "$server_key" \
    -out "$certificate_dir/server.csr" \
    -subj "/CN=$identity"

openssl x509 -req \
    -in "$certificate_dir/server.csr" \
    -CA "$ca_cert" \
    -CAkey "$ca_key" \
    -CAcreateserial \
    -out "$server_leaf_cert" \
    -days 825 \
    -sha256 \
    -extfile "$extension_file"

rm -f "$certificate_dir/server.csr"
cat "$server_leaf_cert" "$ca_cert" > "$server_cert"
chmod 600 "$ca_key" "$server_key"
chmod 644 "$ca_cert" "$server_cert" "$server_leaf_cert"

openssl verify -CAfile "$ca_cert" "$server_leaf_cert"
openssl x509 -in "$server_leaf_cert" -noout -subject -issuer -dates -ext subjectAltName

echo "Embed $ca_cert in MQTT_TLS_CA_CERT."