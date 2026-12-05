import json
import os
import tempfile
from collections import defaultdict

import mysql.connector
from mysql.connector import Error


ACL_RENDER_LOCK_NAME = "beegreen_nanomq_acl_render"
ACL_RENDER_LOCK_TIMEOUT_SECONDS = 30
ACL_MODES = {"static", "http"}


def database_config():
    return {
        "host": os.environ["DB_HOST"],
        "database": os.environ["DB_NAME"],
        "user": os.environ["DB_USER"],
        "password": os.environ["DB_PASSWORD"],
        "port": int(os.environ.get("DB_PORT", "3306")),
    }


def acl_file_path():
    return os.environ.get("NANOMQ_ACL_FILE", "/var/lib/nanomq-acl/nanomq_acl.conf")


def acl_mode():
    mode = os.environ.get("NANOMQ_ACL_MODE", "static").lower()
    if mode not in ACL_MODES:
        raise RuntimeError(f"NANOMQ_ACL_MODE must be one of: {', '.join(sorted(ACL_MODES))}")
    return mode


def acquire_render_lock():
    lock_connection = mysql.connector.connect(**database_config())
    lock_cursor = lock_connection.cursor()
    try:
        lock_cursor.execute(
            "SELECT GET_LOCK(%s, %s)",
            (ACL_RENDER_LOCK_NAME, ACL_RENDER_LOCK_TIMEOUT_SECONDS),
        )
        acquired = lock_cursor.fetchone()[0]
        if acquired != 1:
            raise OSError("Timed out waiting to render the NanoMQ ACL")
    except Exception:
        lock_cursor.close()
        lock_connection.close()
        raise
    return lock_connection, lock_cursor


def render_acl_file():
    lock_connection, lock_cursor = acquire_render_lock()
    connection = None
    cursor = None
    try:
        connection = mysql.connector.connect(**database_config())
        cursor = connection.cursor(dictionary=True)
        cursor.execute(
            """
                 SELECT users.username, access.device_id,
                   access.can_publish, access.can_subscribe
            FROM mqtt_device_access AS access
                 JOIN mqtt_users AS users ON users.user_id = access.user_id
                     ORDER BY users.username, access.device_id
            """
        )
        permissions = defaultdict(lambda: defaultdict(list))
        for row in cursor.fetchall():
            topic_filter = f"{row['device_id']}/#"
            if row["can_publish"] and row["can_subscribe"]:
                permissions[row["username"]]["pubsub"].append(topic_filter)
            elif row["can_publish"]:
                permissions[row["username"]]["publish"].append(topic_filter)
            elif row["can_subscribe"]:
                permissions[row["username"]]["subscribe"].append(topic_filter)

        cursor.execute(
            """
            SELECT mqtt_username, device_id FROM mqtt_device_credentials
            ORDER BY mqtt_username
            """
        )
        for row in cursor.fetchall():
            permissions[row["mqtt_username"]]["pubsub"].append(f"{row['device_id']}/#")

        rules = []
        for username in sorted(permissions):
            for action in ("pubsub", "publish", "subscribe"):
                topics = permissions[username].get(action)
                if topics:
                    rules.append(
                        {
                            "permit": "allow",
                            "username": username,
                            "action": action,
                            "topics": topics,
                        }
                    )

        rendered_rule_count = len(rules)
        if not rules:
            rules.append(
                {
                    "permit": "deny",
                    "username": "#",
                    "action": "pubsub",
                    "topics": ["#"],
                }
            )

        destination = acl_file_path()
        directory = os.path.dirname(destination)
        os.makedirs(directory, exist_ok=True)
        descriptor, temporary_path = tempfile.mkstemp(prefix=".nanomq_acl.", dir=directory)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as temporary_file:
                temporary_file.write("rules = ")
                json.dump(rules, temporary_file, indent=2)
                temporary_file.write("\n")
                temporary_file.flush()
                os.fsync(temporary_file.fileno())
            os.chmod(temporary_path, 0o644)
            os.replace(temporary_path, destination)
        except Exception:
            os.unlink(temporary_path)
            raise

        return rendered_rule_count
    finally:
        try:
            lock_cursor.execute("SELECT RELEASE_LOCK(%s)", (ACL_RENDER_LOCK_NAME,))
            lock_cursor.fetchone()
        finally:
            if cursor:
                cursor.close()
            if connection:
                connection.close()
            lock_cursor.close()
            lock_connection.close()
