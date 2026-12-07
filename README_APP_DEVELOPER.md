# BeeGreen app developer handoff

This document describes the BeeGreen API and MQTT contract for user registration,
device onboarding, and control of multiple devices. Replace `broker.example.com`
in the examples with the hostname or IP of your deployment. The API
implementation is in [app.py](./app.py).

## Addresses and credentials

| Purpose | Address | Credential |
| --- | --- | --- |
| HTTPS API | `https://broker.example.com/api` | JWT for protected routes |
| Browser management dashboard | `https://broker.example.com/` | User login |
| MQTT over TLS/TCP | `broker.example.com:8883` | MQTT username and password |
| MQTT over WebSocket TLS | `wss://broker.example.com:8884/mqtt` | MQTT username and password |

The mobile app's **HTTP bearer token is not an MQTT password**. For MQTT, a
human user connects with the same username and password used for app login. A
device connects with its own generated MQTT username and password. The login
response does not include a separate MQTT token, so an app connecting directly
to MQTT must obtain and securely retain the user's password for reconnects.
JWT access tokens expire after **24 hours**; there is no refresh-token endpoint.
Log in again when a token expires.

The WSS listener is configured, but the automated cloud suite currently tests
MQTT/TLS on port 8883. Validate WSS with the intended app SDK before relying on
it. A native mobile MQTT client can use port 8883.

The public dashboard calls the API from the same HTTPS origin. A browser app
hosted on another origin needs that origin added to the server's
`CORS_ALLOWED_ORIGINS` setting; native mobile HTTP clients are not subject to
browser CORS checks.

## End-to-end onboarding flow

Use the same **Set up device** flow for a new or previously registered ticker.
The user provides the home Wi-Fi settings. The backend learns the device ID
from the ticker's MQTT login.

1. Register a new user with `POST /auth/register` if needed, then log in with
   `POST /auth/login` while online. Store the returned JWT in secure app
   storage. Load `GET /devices` to restore the account's device list, including
   after an app reinstall.
2. Send a bodyless `POST /device-setups` with the JWT.
   The response contains `setup_id`, `mqtt_username`, `mqtt_password`, and
   `expires_in` in seconds. The pending setup is valid for 30 minutes. Save
   the setup ID and pair securely before joining the ticker's setup AP.
3. Send the ticker its home Wi-Fi settings and the MQTT pair over the
   authenticated, encrypted pairing channel. Use the broker hostname or
   IP, port `8883`, and its public CA. Keep the account password and JWT on
   the phone.
4. The ticker joins home Wi-Fi and connects to MQTT with the new pair, using
   its stable hardware ID as the MQTT client ID. The ID must be 1–128 ASCII
   letters, digits, `_`, or `-`. The backend adds a new ticker to the account.
   For one already owned by the account, it replaces the stored MQTT
   credentials and keeps the existing device entry. This happens on the
   ticker's first accepted login with the pending pair. The new pair works
   for reconnects.
5. Once the phone is online again, check `GET /device-setups/<setup_id>`. When
   `status` is `complete` and `acl_ready` is `true`, refresh `GET /devices`.
   Confirm a fresh message from the ticker, then clear the temporary password
   from the phone.

The app and firmware handle the local pairing transport. The backend uses the
server-issued MQTT pair and the ticker-reported ID to register the device.
Proof of physical possession would require a factory claim code or a signed
device challenge.

An expired setup needs a fresh pair. `ownership_conflict` means the ticker
belongs to another account. `device_id_conflict` means the ticker's ID casing
differs from the stored ID. `superseded` means the completed setup's pair has
since been replaced or removed.

### Example HTTP sequence

All request bodies below are JSON, and protected calls use
`Authorization: Bearer <access_token>`.

```http
POST https://broker.example.com/api/auth/register
Content-Type: application/json

{"username":"alice_01","password":"a-strong-password-at-least-12-chars"}
```

Success: HTTP `201` with
`{"message":"User created successfully","username":"alice_01"}`.

```http
POST https://broker.example.com/api/auth/login
Content-Type: application/json

{"username":"alice_01","password":"a-strong-password-at-least-12-chars"}
```

Success: HTTP `200` with
`{"access_token":"<jwt>","username":"alice_01"}`.

```http
POST https://broker.example.com/api/device-setups
Authorization: Bearer <access_token>
```

The server issues a fresh pair for setup with HTTP `201` and
`Cache-Control: no-store`.

```json
{
  "setup_id": "dev-s-<generated-identifier>",
  "mqtt_username": "dev-s-<generated-identifier>",
  "mqtt_password": "<generated-secret>",
  "expires_in": 1800
}
```

```http
GET https://broker.example.com/api/device-setups/<setup_id>
Authorization: Bearer <access_token>
```

The setup status starts as `pending` with `device_id: null`. After the ticker
connects, the server returns its device ID.

```json
{
  "setup_id": "dev-s-<generated-identifier>",
  "status": "complete",
  "device_id": "4FDFF1-DFF1",
  "acl_ready": true
}
```

## Public API reference

Paths in this table are relative to `https://broker.example.com/api`.

| Method and path | Auth | Success | Use |
| --- | --- | --- | --- |
| `GET /health` | None | `200` `{"status":"healthy","timestamp":"..."}` | Service health |
| `POST /auth/register` | None | `201` username and message | Create a user; username is 3–128 letters, digits, or `_`; password is at least 12 characters |
| `POST /auth/login` | None | `200` `access_token`, `username` | Log in for a 24-hour JWT |
| `GET /user/profile` | JWT | `200` username, `publish_acl`, `subscribe_acl` | Read the user's general MQTT topic rules |
| `GET /devices` | JWT | `200` `{"devices":["..."]}` | List owned devices, sorted by ID |
| `POST /device-setups` | JWT | `201` setup ID, one-time MQTT pair, and expiry in seconds | Create setup credentials before the ticker reports its ID |
| `GET /device-setups/<setup_id>` | JWT | `200` setup ID, status, device ID, and `acl_ready` | Check the setup from the account that issued it |
| `POST /devices/<device_id>` | JWT | `200` device record | Direct registration for existing clients that already know the ID |
| `POST /devices/<device_id>/credentials` | JWT | `200` new MQTT password, username, topic filter, `acl_ready`, message | Rotate a device password |
| `DELETE /devices/<device_id>` | JWT | `200` message | Remove ownership, topic access, and device credential |
| `GET /mqtt/topics` | JWT | `200` `{"topics":{"publish":[...],"subscribe":[...]}}` | Read general user topic rules |
| `GET /admin/users` | Admin JWT | `200` `{"users":[...]}` | List user profiles; normal users get `403` |
| `POST /admin/acl/rebuild` | Admin JWT | `200` message | Rebuild static ACL; cloud HTTP ACL mode reports it is active |

`GET /mqtt/topics` returns general rules such as `users/alice_01/#`. It does
**not** enumerate device topics. Use `GET /devices` and form each device's
`<device_id>/#` topic filter. A user can publish and subscribe within every
device ID they own.

Example read responses after onboarding two devices:

```text
GET /devices
{"devices":["kitchen_sensor_01","living_room_01"]}

GET /user/profile
{"username":"alice_01","publish_acl":[{"pattern":"users/alice_01/#"}],"subscribe_acl":[{"pattern":"users/alice_01/#"}]}

GET /mqtt/topics
{"topics":{"publish":["users/alice_01/#"],"subscribe":["users/alice_01/#"]}}
```

### Device credential rotation and deletion

```http
POST https://broker.example.com/api/devices/kitchen_sensor_01/credentials
Authorization: Bearer <access_token>
```

The response has `mqtt_username`, a **new** `mqtt_password`, `device_id`,
`topic_filter`, `acl_ready`, and `message`. Rotation replaces legacy MQTT
usernames longer than 31 characters and keeps usernames that fit. Provision
both returned credentials on the device. The old password fails on a **new**
MQTT connection. An already connected client may remain connected until it
reconnects; this endpoint does not forcibly disconnect it.

```http
DELETE https://broker.example.com/api/devices/kitchen_sensor_01
Authorization: Bearer <access_token>
```

Deletion removes that device's credential and the owner's access. Other
devices owned by the user continue working. Re-adding a deleted ID creates a
new credential. Only the owner can rotate or delete a device.

### Errors and missing features

| Status | Typical reason |
| --- | --- |
| `400` | Invalid account details, device ID, or MQTT credential upload |
| `401` | Invalid app login or missing/expired JWT |
| `403` | Authenticated user lacks admin role |
| `404` | Device absent or not owned by the caller on rotate/delete |
| `409` | Device owned by another account, device has a different MQTT pair, or MQTT username is in use |
| `503` | Database unavailable during device registration. Retry the same request |

Application errors generally return `{"error":"..."}`. JWT validation
errors may instead return `{"msg":"..."}`; handle both forms. There is no
password change/reset API, user deletion API, JWT refresh API, or HTTP command
publishing API in this version. There is also no telemetry history API. MQTT
commands are published by the app client.

## MQTT contract for one or many devices

The app connects to `broker.example.com:8883` with TLS, the broker CA, and the
**human** username/password. Each device connects to the same broker with its
own generated `dev-...` username/password. The broker does not require a
client certificate. Use a unique MQTT client ID for each app session and
device; reusing one client ID can disconnect the other connection.

For device `kitchen_sensor_01`:

| Direction | Example topic | Publisher | Subscriber |
| --- | --- | --- | --- |
| Device telemetry | `kitchen_sensor_01/telemetry` | Device | App |
| Device control | `kitchen_sensor_01/command` | App | Device |

For a second device, use `living_room_01/telemetry` and
`living_room_01/command`. One app MQTT connection can subscribe separately to
both telemetry topics and publish commands to both command topics. Use explicit
topic subscriptions for each owned ID; a broad `+/telemetry` subscription is
not within the current per-device ACL.

The broker checks `<device_id>/#` for each device and each owner's assigned
IDs. It grants both publish and subscribe within those filters; `/telemetry`
and `/command` are application conventions, not broker-enforced directions.
The JSON or binary payload format, command acknowledgements, retained-message
policy, and device discovery protocol are not defined by this server. Agree on
those with the firmware developer.

## MQTT TLS CA and certificate handling

The HTTPS API on port `443` and the MQTT broker on port `8883` use separate
certificate chains. The MQTT server certificate is created by
[refresh-local-tls.sh](./scripts/refresh-local-tls.sh) with the broker IP in its
subject alternative name. Give the app and devices the public `ca.pem` from
the deployment operator; do **not** distribute `ca.key` or `key.pem`. The CA
is not returned by an API endpoint. Verify the broker hostname/IP against its
certificate and do not disable TLS verification.

Reissuing the broker's server certificate normally preserves the same CA.
Running the certificate script with `ROTATE_CA=1` changes the trust root, so
all apps and devices must receive the new CA certificate.

## Private broker callbacks

`POST /internal/mqtt/auth` and `POST /internal/mqtt/acl` are NanoMQ callbacks.
The public HTTPS proxy does not expose them. Mobile apps and devices must not
call them; the broker handles authentication and topic authorization when they
connect or publish/subscribe.

The cloud broker depends on the internal auth service and its database to
authenticate MQTT reconnects. In HTTP ACL mode it also uses that service for
topic checks. If the internal service is down, a device with valid saved
credentials must wait for it to recover before it can log in again.

## Verification

[cloud_e2e_test.py](./scripts/cloud_e2e_test.py) tests app registration, first
MQTT login, same-owner reset, ownership rejection, delayed credential upload and
retry, distinct concurrent commands, MQTT/TLS delivery, topic isolation, deletion,
database constraints, and cleanup against the live cloud broker. It creates
disposable users and needs operator SSH access to remove them. See
[README.md](./README.md#cloud-integration-test) for the command and test limits.
