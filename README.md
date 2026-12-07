# BeeGreen MQTT Stack

## Project layout

- `app.py`, `acl_renderer.py`, `acl_sync.py`, and `static/` contain the auth API, dashboard, and ACL helpers.
- `config/nanomq/` contains the static and HTTP ACL broker configurations.
- `db/` contains the database bootstrap and user ID migration.
- `deploy/` contains the container build files, cloud setup, and systemd units.
- `scripts/` contains the ACL watcher, TLS generator, and cloud integration test.
- `certs/` contains the broker TLS files. Public certificates are visible to Git and private keys are ignored.

## Required Files

For a new local deployment, copy `.env.example` to `.env`.

```sh
cp .env.example .env
```

Replace each password and `JWT_SECRET_KEY` with a separate value from
`openssl rand -hex 32` before starting the stack.

Optional `.env` values:

```env
MYSQL_DATA_DIR=./database
NANOMQ_ACL_DIR=./runtime/acl
TLS_CERT_DIR=./certs
CORS_ALLOWED_ORIGINS=http://127.0.0.1:5000
```

## Broker TLS files

Put the broker certificate and its matching private key in `certs/cert.pem` and
`certs/key.pem`. The certificate must cover the hostname or IP used by clients.
Distribute the broker's public CA certificate to MQTT clients as their trust
anchor. For a local deployment, use `certs/ca.pem`.

Compose mounts the TLS directory at runtime. Supply the private key separately
when setting up a new deployment.

## ACL Mode

`NANOMQ_ACL_MODE=static` is the default. It uses the generated ACL file and automatic reload.

Set `NANOMQ_ACL_MODE=http` to have NanoMQ call `/internal/mqtt/acl` for each publish and subscribe check. It reads the database directly, so the ACL file and reload watcher are not used.

After changing the mode, recreate the API and broker:

```sh
podman compose up --build -d --force-recreate auth-api nanomq
```

## Data Model

`mqtt_users.user_id` is the numeric primary key. `username` is a unique login and MQTT identity.

`mqtt_acl` stores general per-user topic rules, such as `users/<username>/#`, with a client-ID scope. `mqtt_device_access` stores per-user publish/subscribe access to `<device_id>/#`; it drives device assignment in both ACL modes.

`mqtt_device_credentials` stores one hashed MQTT password per owner/device assignment. Device MQTT usernames begin with `dev-`, so they cannot be confused with user logins. A user's app password is never sent to a device.

## Start

```sh
podman network exists beegreen_public || podman network create beegreen_public
podman network exists beegreen_backend || podman network create --internal beegreen_backend
podman compose up --build -d
podman compose ps
```

On an existing Compose deployment, run `podman compose run --rm db-init`
before starting the updated auth service so the device setup table is available.

## Mounts

| Host path | Container path | Purpose |
| --- | --- | --- |
| `${MYSQL_DATA_DIR:-./database}` | `/var/lib/mysql` | MySQL data |
| `${NANOMQ_ACL_DIR:-./runtime/acl}` | `/var/lib/nanomq-acl` | Generated ACL, auth API |
| `${NANOMQ_ACL_DIR:-./runtime/acl}` | `/etc/nanomq/acl` | Generated ACL, NanoMQ |
| `${TLS_CERT_DIR:-./certs}` | `/etc/nanomq/certs` | Broker TLS certificate and key |

The ACL file is `runtime/acl/nanomq_acl.conf` by default. Adding or removing a device rewrites it. ACL renders are queued with a MySQL advisory lock, and NanoMQ automatically reloads when the file changes.

```sh
podman compose logs nanomq
```

The watcher logs `NanoMQ ACL reloaded` after a successful reload.

## Endpoints

For mobile-app integration, including complete request and response examples,
device onboarding, MQTT topics, and TLS setup, see
[README_APP_DEVELOPER.md](./README_APP_DEVELOPER.md).

Flask UI/API: `http://127.0.0.1:5000`.

| Method | Path | Auth |
| --- | --- | --- |
| GET | `/` | None |
| GET | `/api/health` | None |
| POST | `/api/auth/register` | None |
| POST | `/api/auth/login` | None |
| GET | `/api/user/profile` | JWT |
| GET | `/api/devices` | JWT |
| POST | `/api/device-setups` | JWT |
| GET | `/api/device-setups/<setup_id>` | JWT |
| POST, DELETE | `/api/devices/<device_id>` | JWT |
| POST | `/api/devices/<device_id>/credentials` | JWT |
| GET | `/api/mqtt/topics` | JWT |
| GET | `/api/admin/users` | Admin JWT |
| POST | `/api/admin/acl/rebuild` | Admin JWT |
| POST | `/internal/mqtt/auth` | NanoMQ only |
| POST | `/internal/mqtt/acl` | Internal only |

Use `Authorization: Bearer <access_token>` for JWT routes.

Call `POST /api/device-setups` while the phone is online, then give the returned
MQTT pair to the ticker over its setup AP. The ticker's first MQTT login adds
it to the user's device list or replaces its old credentials under the same
account. The backend learns the device ID from the ticker. After a reinstall,
`GET /api/devices` restores the signed-in account's list. See the
[end-to-end onboarding flow](./README_APP_DEVELOPER.md#end-to-end-onboarding-flow).

```json
{
  "setup_id": "dev-s-<generated-identifier>",
  "mqtt_username": "dev-s-<generated-identifier>",
  "mqtt_password": "<generated-once>",
  "expires_in": 1800
}
```

For a registered device, `POST /api/devices/<device_id>/credentials` generates
a new password and returns it once. Update the device before its next MQTT
connection. If pending credentials are lost before registration, repeat local
pairing with a fresh pair. Deleting a registered device removes its credential
and topic access.

## MQTT

| Transport | Address |
| --- | --- |
| MQTTS | `<broker-ip>:8883` |
| MQTT over WSS | `wss://<broker-ip>:8884/mqtt` |

## Cloud integration test

Run the disposable end-to-end suite from a machine with Python `requests`,
`mosquitto_pub`, `mosquitto_sub`, the broker CA file, and root SSH access to the
cloud host:

```sh
python3 scripts/cloud_e2e_test.py \
  --host <broker-ip> --ca ./beegreen-ca.pem --ssh-key ~/.ssh/beegreen-deploy
```

The suite checks the live schema's unique device ID and cascading foreign keys,
user registration and login, first-connect setup, same-owner reset, offline
credential upload and conflict handling, simultaneous
commands to both devices, MQTT/TLS message delivery, topic isolation,
unauthorized API calls, password rotation, device deletion, and cleanup of its
temporary users and dependent records. It uses port 8883 and verifies new MQTT
connections. It does not exercise the browser dashboard, WSS, historical
database migration, already connected client revocation, or load and restart
behavior.

The MQTT CA generated by `scripts/refresh-local-tls.sh` verifies the broker's
server certificate. Provision `ca.pem` on each device along with its own MQTT
username and password. Reissuing the server certificate preserves the CA when
the existing CA certificate and key match. Setting `ROTATE_CA=1` requires
updating every device's trusted CA.

## Cloud host with Podman and systemd

Copy the project tree to `/opt/beegreen-mqtt`, then run the setup script.

```sh
sudo bash /opt/beegreen-mqtt/deploy/cloud-setup.sh <broker-public-ip>
```

The script creates root-only credentials, an IP-matching TLS certificate, two
Podman networks, and systemd Quadlet services. It initializes an empty MySQL
database and keeps it in `/opt/beegreen-mqtt/database`. Running the script again
keeps the database, credentials, and CA, then rebuilds and restarts the API and
broker. The MySQL container has no published port.

```sh
systemctl status beegreen-mysql beegreen-auth beegreen-nanomq
journalctl -u beegreen-nanomq -n 50 --no-pager
```

The API is bound to the host's loopback address. From your workstation, open a
tunnel to use the UI and create an MQTT account:

```sh
ssh -F /dev/null -i ~/.ssh/beegreen-deploy -L 15000:127.0.0.1:5000 root@<broker-public-ip>
```

Visit `http://127.0.0.1:15000`, or register with `POST
http://127.0.0.1:15000/api/auth/register` using JSON containing a `username`
and a password of at least 12 characters. A new account can publish and subscribe
under `users/<username>/#`. Device access can be assigned through the API.

Copy `/opt/beegreen-mqtt/certs/ca.pem` to each MQTT client as its trusted CA.
For example:

```sh
scp -F /dev/null -i ~/.ssh/beegreen-deploy root@<broker-public-ip>:/opt/beegreen-mqtt/certs/ca.pem ./beegreen-ca.pem
mosquitto_pub -h <broker-public-ip> -p 8883 --cafile ./beegreen-ca.pem \
  -u <username> -P <password> -t users/<username>/hello -m test
```

## Public browser dashboard

To make the existing dashboard available without an SSH tunnel, run on the
cloud host:

```sh
sudo bash /opt/beegreen-mqtt/deploy/public-dashboard-setup.sh <broker-public-ip>
```

Open `https://<broker-public-ip>/` directly in a browser. The public HTTPS
proxy serves the dashboard, `/static/*`, and `/api/*`. The API container remains
bound to `127.0.0.1:5000`.

The MQTT console connects to `wss://<broker-public-ip>:8884/mqtt` using the
signed-in account. Check **Show in console** beside a registered device to
subscribe to `<device_id>/#`. Unchecking a device removes its messages from the
console and stops its subscription. The console displays up to 200 messages.
The browser bundle is vendored from MQTT.js 5.16.0 with its license in
`static/vendor/`.

The setup obtains a browser-trusted Let's Encrypt IP certificate and enables
the `beegreen-web-cert-renew.timer` systemd timer. IP certificates are valid for
about six days, so the timer checks for renewal twice daily. Port 80 must stay
available for Certbot's renewal challenge; the dashboard itself is served on
port 443.

```sh
systemctl status beegreen-web beegreen-web-cert-renew.timer
journalctl -u beegreen-web-cert-renew.service -n 50 --no-pager
```
