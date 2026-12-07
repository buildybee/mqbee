#!/usr/bin/env python3
"""Disposable public API and MQTTS integration test for a cloud broker."""

import argparse
import secrets
import subprocess
import time

import requests


def check(condition, message):
    if not condition:
        raise AssertionError(message)
    print("PASS", message, flush=True)


def sql_hex(value):
    return "0x" + value.encode().hex()


def db_query(host, ssh_key, sql):
    remote = (
        "podman exec beegreen-mysql sh -lc 'MYSQL_PWD=$MYSQL_ROOT_PASSWORD "
        'mysql -uroot vernemq_db -N -e "' + sql + '"\''
    )
    result = subprocess.run(
        ["ssh", "-F", "/dev/null", "-i", ssh_key, "-o", "BatchMode=yes",
         "root@" + host, remote], capture_output=True, text=True, timeout=30,
    )
    if result.returncode != 0:
        raise RuntimeError("database verification failed: " + result.stderr.strip())
    return result.stdout.strip().splitlines()


def mqtt_args(host, ca, username, password):
    return ["-h", host, "-p", "8883", "--cafile", ca, "-u", username, "-P", password]


def publish(host, ca, identity, topic, payload, client_id=None):
    return subprocess.run(
        ["mosquitto_pub", *mqtt_args(host, ca, *identity), "-i", client_id or "it-" + secrets.token_hex(5),
         "-t", topic, "-m", payload, "-q", "1"],
        capture_output=True, text=True, timeout=12,
    )


def receive(host, ca, subscriber, publisher, topic, payload, should_receive=True):
    client = subprocess.Popen(
        ["mosquitto_sub", *mqtt_args(host, ca, *subscriber), "-i", "it-" + secrets.token_hex(5),
         "-t", topic, "-C", "1", "-W", "4"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        time.sleep(0.6)
        result = publish(host, ca, publisher, topic, payload)
        if should_receive:
            check(result.returncode == 0, "allowed MQTT publish")
        output, _ = client.communicate(timeout=8)
        check((output.strip() == payload) == should_receive,
              ("delivery" if should_receive else "isolation") + " on " + topic)
    finally:
        if client.poll() is None:
            client.kill()
            client.communicate()


def control_multiple(host, ca, app_identity, devices, credentials, suffix):
    clients = []
    try:
        for device, credential in zip(devices, credentials):
            client = subprocess.Popen(
                ["mosquitto_sub", *mqtt_args(host, ca, *credential),
                 "-i", "it-" + secrets.token_hex(5), "-t", device + "/command",
                 "-C", "1", "-W", "8"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            clients.append(client)
        time.sleep(0.6)
        expected = ["command-" + suffix + "-" + str(index) for index in range(len(devices))]
        for device, payload in zip(devices, expected):
            check(publish(host, ca, app_identity, device + "/command", payload).returncode == 0,
                  "app publishes command to " + device)
        for device, client, payload in zip(devices, clients, expected):
            output, _ = client.communicate(timeout=10)
            check(output.strip() == payload, "device receives only its command: " + device)
    finally:
        for client in clients:
            if client.poll() is None:
                client.kill()
                client.communicate()


def start_setup(api, token):
    response = api("POST", "/device-setups", token)
    check(response.status_code == 201 and response.headers.get("Cache-Control") == "no-store",
          "app creates a setup without a device ID")
    setup = response.json()
    return "/device-setups/" + setup["setup_id"], (setup["mqtt_username"], setup["mqtt_password"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", required=True)
    parser.add_argument("--ca", required=True)
    parser.add_argument("--ssh-key", required=True, help="root SSH key, used only to remove test users")
    args = parser.parse_args()
    base = "https://" + args.host + "/api"
    suffix = secrets.token_hex(5)
    names = ["itown_" + suffix, "itother_" + suffix]
    devices = ["itdev_" + suffix + "_a", "itdev_" + suffix + "_b"]
    setup_device = "itsetup_" + suffix
    passwords = [secrets.token_urlsafe(24) for _ in names]
    session = requests.Session()

    def api(method, path, token=None, **kwargs):
        headers = {"Authorization": "Bearer " + token} if token else {}
        return session.request(method, base + path, headers=headers, timeout=15, **kwargs)

    try:
        check(api("GET", "/health").status_code == 200, "public API health")
        schema = db_query(args.host, args.ssh_key, (
            "SELECT COUNT(*) FROM information_schema.statistics "
            "WHERE table_schema=DATABASE() AND table_name=" + sql_hex("mqtt_devices") +
            " AND index_name=" + sql_hex("mqtt_devices_device_id_unique") +
            " AND non_unique=0; "
            "SELECT COUNT(*) FROM information_schema.referential_constraints "
            "WHERE constraint_schema=DATABASE() AND delete_rule=" + sql_hex("CASCADE") +
            " AND constraint_name IN (" + ",".join(map(sql_hex, (
                "mqtt_acl_user_id_fk", "mqtt_devices_owner_user_id_fk",
                "mqtt_device_access_user_id_fk", "mqtt_device_credentials_device_fk",
                "mqtt_device_setups_owner_user_id_fk"))) + ")"
        ))
        check(schema == ["1", "5"], "unique device ID and cascading foreign keys")
        check(api("POST", "/devices/unauthorized").status_code == 401,
              "device registration requires app token")
        tokens = []
        for name, password in zip(names, passwords):
            check(api("POST", "/auth/register", json={"username": name, "password": password}).status_code == 201,
                  "app user registration")
            check(api("POST", "/auth/register", json={"username": name, "password": password}).status_code == 400,
                  "duplicate app username rejected")
            check(api("POST", "/auth/login", json={"username": name, "password": "wrong"}).status_code == 401,
                  "wrong app password rejected")
            response = api("POST", "/auth/login", json={"username": name, "password": password})
            check(response.status_code == 200, "app login")
            tokens.append(response.json()["access_token"])
        owner, outsider = tokens
        check(api("GET", "/user/profile", owner).json().get("username") == names[0],
              "app user profile")
        check(api("POST", "/devices/bad%20id", owner).status_code == 400,
              "invalid device ID rejected")
        creds = []
        response = api("POST", "/devices/" + devices[0], owner)
        check(response.status_code == 200, "owner adds device with server-generated credentials")
        body = response.json()
        check(body.get("credentials_created") and bool(body.get("mqtt_password")) and
              body.get("mqtt_username", "").startswith("dev-") and
              response.headers.get("Cache-Control") == "no-store", "one-time device credential")
        creds.append((body["mqtt_username"], body["mqtt_password"]))
        receive(args.host, args.ca, (names[0], passwords[0]), creds[0],
                devices[0] + "/telemetry", "first-device-online-" + suffix)

        offline_path = "/devices/" + devices[1]
        offline_creds = ("dev-" + secrets.token_hex(13), secrets.token_urlsafe(23))
        offline_claim = dict(zip(("mqtt_username", "mqtt_password"), offline_creds))
        check(publish(args.host, args.ca, offline_creds, devices[1] + "/telemetry", "pending").returncode != 0,
              "device MQTT login is rejected before upload")
        check(api("POST", offline_path, owner, json={"mqtt_username": offline_creds[0]}).status_code == 400,
              "partial offline credentials are rejected")
        check(api("POST", offline_path, owner, json={**offline_claim, "mqtt_password": "a" * 32}).status_code == 400,
              "oversized MQTT password is rejected")
        check(api("GET", "/devices", owner).json().get("devices") == [devices[0]],
              "invalid upload creates no device")
        for initial_upload in (True, False):
            response = api("POST", offline_path, owner, json=offline_claim)
            check(response.status_code == 200, "offline credential upload or identical retry succeeds")
            body = response.json()
            check(body.get("credentials_created") is initial_upload and body.get("mqtt_username") == offline_creds[0]
                  and body.get("mqtt_password") is None and body.get("acl_ready") is True
                  and response.headers.get("Cache-Control") == "no-store",
                  "offline upload reports ACL status and keeps the password out of the response")
        password_hash_exists = db_query(args.host, args.ssh_key, (
            "SELECT COUNT(*) FROM mqtt_device_credentials WHERE device_id=" + sql_hex(devices[1]) +
            " AND password_hash LIKE " + sql_hex("scrypt:%")
        ))
        check(password_hash_exists == ["1"], "uploaded password stored as a hash")
        check(api("POST", offline_path, owner, json={**offline_claim, "mqtt_password": secrets.token_urlsafe(23)}).status_code == 409,
              "offline retry cannot replace an installed password")
        check(api("POST", offline_path, outsider, json=offline_claim).status_code == 409,
              "another account cannot upload credentials for an owned device")
        check(api("POST", offline_path + "_duplicate", owner, json=offline_claim).status_code == 409,
              "offline username collision does not claim a second device")
        creds.append(offline_creds)
        check(creds[0][0] != creds[1][0] and creds[0][1] != creds[1][1],
              "each device has distinct MQTT credentials")
        check(api("GET", "/devices", owner).json().get("devices") == sorted(devices),
              "one user owns both devices")
        repeat = api("POST", "/devices/" + devices[0], owner)
        check(repeat.status_code == 200 and repeat.json().get("mqtt_password") is None,
              "repeat registration does not reveal password")
        check(api("POST", "/devices/" + devices[0], outsider).status_code == 409,
              "second account cannot claim the same device ID")
        check(api("GET", "/devices", outsider).json().get("devices") == [],
              "second account has no device access")
        check(api("POST", "/devices/" + devices[0] + "/credentials", outsider).status_code == 404,
              "second account cannot rotate device password")
        check(api("DELETE", "/devices/" + devices[0], outsider).status_code == 404,
              "second account cannot delete device")
        check(api("POST", "/auth/login", json={"username": creds[0][0], "password": creds[0][1]}).status_code == 401,
              "device credential cannot log in to the app")
        check(publish(args.host, args.ca, (names[0], "wrong"), "users/" + names[0] + "/test", "x").returncode != 0,
              "wrong app MQTT password rejected")
        check(publish(args.host, args.ca, (creds[0][0], "wrong"), devices[0] + "/test", "x").returncode != 0,
              "wrong device MQTT password rejected")
        receive(args.host, args.ca, (names[0], passwords[0]), (names[0], passwords[0]),
                "users/" + names[0] + "/test", "app-" + suffix)
        for device, cred in zip(devices, creds):
            receive(args.host, args.ca, (names[0], passwords[0]), cred,
                    device + "/telemetry", "telemetry-" + suffix)
            receive(args.host, args.ca, cred, (names[0], passwords[0]),
                    device + "/command", "command-" + suffix)
        control_multiple(args.host, args.ca, (names[0], passwords[0]), devices, creds, suffix)
        receive(args.host, args.ca, (names[1], passwords[1]), creds[0],
                devices[0] + "/isolation", "private-" + suffix, False)
        receive(args.host, args.ca, (names[1], passwords[1]), (names[0], passwords[0]),
                "users/" + names[0] + "/isolation", "private-" + suffix, False)
        receive(args.host, args.ca, creds[1], creds[0],
                devices[0] + "/isolation", "private-" + suffix, False)
        receive(args.host, args.ca, (names[0], passwords[0]), creds[0],
                devices[1] + "/isolation", "private-" + suffix, False)
        receive(args.host, args.ca, (names[0], passwords[0]), creds[0],
                "users/" + names[0] + "/device-isolation", "private-" + suffix, False)
        rotated = api("POST", "/devices/" + devices[0] + "/credentials", owner)
        check(rotated.status_code == 200 and rotated.json()["mqtt_username"] == creds[0][0] and
              rotated.json()["mqtt_password"] != creds[0][1] and
              rotated.headers.get("Cache-Control") == "no-store", "device password rotation")
        check(publish(args.host, args.ca, creds[0], devices[0] + "/test", "x").returncode != 0,
              "old device password rejected on new connection")
        new_cred = (creds[0][0], rotated.json()["mqtt_password"])
        receive(args.host, args.ca, (names[0], passwords[0]), new_cred,
                devices[0] + "/after-rotation", "rotated-" + suffix)
        check(api("DELETE", "/devices/" + devices[0], owner).status_code == 200,
              "owner deletes first device")
        check(publish(args.host, args.ca, new_cred, devices[0] + "/test", "x").returncode != 0,
              "deleted device MQTT credential revoked")
        check(api("GET", "/devices", owner).json().get("devices") == [devices[1]],
              "second device remains registered")
        deleted = db_query(args.host, args.ssh_key, (
            "SELECT COUNT(*) FROM mqtt_devices WHERE device_id=" + sql_hex(devices[0]) + "; "
            "SELECT COUNT(*) FROM mqtt_device_credentials WHERE device_id=" + sql_hex(devices[0]) + "; "
            "SELECT COUNT(*) FROM mqtt_device_access WHERE device_id=" + sql_hex(devices[0])
        ))
        check(deleted == ["0", "0", "0"], "device deletion removes database assignments and credential")
        receive(args.host, args.ca, (names[0], passwords[0]), creds[1],
                devices[1] + "/still-working", "survives-" + suffix)

        first_setup, first_pair = start_setup(api, owner)
        topic = setup_device + "/telemetry"
        check(api("GET", first_setup, owner).json().get("status") == "pending",
              "setup waits for the first MQTT login")
        check(api("GET", first_setup, outsider).status_code == 404,
              "setup status belongs to the issuing account")
        check(api("GET", "/devices", owner).json().get("devices") == [devices[1]],
              "pending setup creates no device entry")
        check(publish(args.host, args.ca, first_pair, topic, "paired", setup_device).returncode == 0,
              "first MQTT login claims the device")
        first_status = api("GET", first_setup, owner).json()
        check(first_status.get("status") == "complete" and first_status.get("device_id") == setup_device,
              "setup reports the device ID from MQTT")

        reset_setup, reset_pair = start_setup(api, owner)
        check(publish(args.host, args.ca, first_pair, topic, "before-reset", setup_device).returncode == 0,
              "issuing a setup keeps the device credential active until activation")
        check(publish(args.host, args.ca, reset_pair, topic, "after-reset", setup_device).returncode == 0,
              "same owner can set up the device again")
        check(api("GET", reset_setup, owner).json().get("status") == "complete",
              "same-owner setup completes")
        check(api("GET", first_setup, owner).json().get("status") == "superseded",
              "replacement retires the previous setup")
        check(publish(args.host, args.ca, first_pair, topic, "revoked", setup_device).returncode != 0,
              "same-owner setup revokes the old MQTT credential")

        outsider_setup, outsider_pair = start_setup(api, outsider)
        check(publish(args.host, args.ca, outsider_pair, topic, "rejected", setup_device).returncode != 0,
              "another account cannot replace an owned device's credentials")
        check(api("GET", outsider_setup, outsider).json().get("status") == "ownership_conflict",
              "app can surface an ownership conflict")
        check(api("GET", "/devices", outsider).json().get("devices") == [] and
              api("GET", "/devices", owner).json().get("devices") == sorted([devices[1], setup_device]),
              "the device is listed once under its original owner")
        check(publish(args.host, args.ca, reset_pair, topic, "reconnect", setup_device).returncode == 0,
              "active credentials support reconnects after a rejected claim")
    finally:
        names_hex = ",".join(map(sql_hex, names))
        sql = "DELETE FROM mqtt_users WHERE username IN (" + names_hex + ")"
        db_query(args.host, args.ssh_key, sql)
        devices_hex = ",".join(map(sql_hex, [*devices, setup_device]))
        remaining = db_query(args.host, args.ssh_key, (
            "SELECT COUNT(*) FROM mqtt_users WHERE username IN (" + names_hex + "); "
            "SELECT COUNT(*) FROM mqtt_devices WHERE device_id IN (" + devices_hex + "); "
            "SELECT COUNT(*) FROM mqtt_device_credentials WHERE device_id IN (" + devices_hex + "); "
            "SELECT COUNT(*) FROM mqtt_device_access WHERE device_id IN (" + devices_hex + ")"
        ))
        check(remaining == ["0", "0", "0", "0"], "temporary users and dependent records removed")


if __name__ == "__main__":
    main()
