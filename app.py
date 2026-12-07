#!/usr/bin/env python3

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
from datetime import datetime, timedelta

import mysql.connector
from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS
from flask_jwt_extended import JWTManager, create_access_token, get_jwt_identity, jwt_required
from mysql.connector import Error
from mysql.connector.errorcode import ER_DUP_ENTRY
from werkzeug.security import check_password_hash, generate_password_hash

from acl_renderer import acl_mode, render_acl_file


logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
ACL_MODE = acl_mode()


def required_setting(name):
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"{name} must be set")
    return value


app = Flask(__name__, static_folder="static")
app.config["JWT_SECRET_KEY"] = required_setting("JWT_SECRET_KEY")
app.config["JWT_ACCESS_TOKEN_EXPIRES"] = timedelta(hours=24)

allowed_origins = [
    origin.strip()
    for origin in os.environ.get("CORS_ALLOWED_ORIGINS", "").split(",")
    if origin.strip()
]
CORS(app, resources={r"/api/*": {"origins": allowed_origins}})
jwt = JWTManager(app)

DB_CONFIG = {
    "host": required_setting("DB_HOST"),
    "database": required_setting("DB_NAME"),
    "user": required_setting("DB_USER"),
    "password": required_setting("DB_PASSWORD"),
    "port": int(os.environ.get("DB_PORT", "3306")),
}

USERNAME_PATTERN = re.compile(r"^[a-zA-Z0-9_]{3,128}$")
DEVICE_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,128}$")
DEVICE_MQTT_USERNAME_PREFIX = "dev-"
DEVICE_SETUP_USERNAME_PREFIX = "dev-s-"
DEVICE_SETUP_LIFETIME_SECONDS = 30 * 60
# The ticker reserves one byte in each 32-byte field for the null terminator.
DEVICE_MQTT_CREDENTIAL_MAX_LENGTH = 31
DEVICE_MQTT_USERNAME_PATTERN = re.compile(r"dev-[a-z0-9_-]{1,27}")
DEVICE_MQTT_PASSWORD_PATTERN = re.compile(r"[A-Za-z0-9_-]{22,31}")


class DatabaseManager:
    @staticmethod
    def get_connection():
        try:
            return mysql.connector.connect(**DB_CONFIG)
        except Error as error:
            logger.error("Database connection error: %s", error)
            return None

    @staticmethod
    def execute_query(query, params=(), fetch=False):
        connection = DatabaseManager.get_connection()
        if not connection:
            return None

        cursor = None
        try:
            cursor = connection.cursor(dictionary=True)
            cursor.execute(query, params)
            if fetch:
                return cursor.fetchall()
            connection.commit()
            return cursor.rowcount
        except Error as error:
            connection.rollback()
            logger.error("Database query error: %s", error)
            return None
        finally:
            if cursor:
                cursor.close()
            connection.close()


def make_password_hash(password):
    return generate_password_hash(password, method="scrypt:32768:8:1")


def generate_device_credentials(mqtt_username=None):
    if mqtt_username is None or len(mqtt_username) > DEVICE_MQTT_CREDENTIAL_MAX_LENGTH:
        mqtt_username = DEVICE_MQTT_USERNAME_PREFIX + secrets.token_hex(13)
    return mqtt_username, secrets.token_urlsafe(23)


def topic_matches(topic_filter, topic):
    filter_levels = topic_filter.split("/")
    topic_levels = topic.split("/")

    for index, filter_level in enumerate(filter_levels):
        if filter_level == "#":
            return index == len(filter_levels) - 1
        if index >= len(topic_levels):
            return False
        if filter_level not in {"+", topic_levels[index]}:
            return False
    return len(filter_levels) == len(topic_levels)


def subscription_is_allowed(allowed_filter, requested_filter):
    allowed_levels = allowed_filter.split("/")
    requested_levels = requested_filter.split("/")

    for index, allowed_level in enumerate(allowed_levels):
        if allowed_level == "#":
            return index == len(allowed_levels) - 1
        if index >= len(requested_levels):
            return False

        requested_level = requested_levels[index]
        if requested_level == "#":
            return False
        if allowed_level == "+":
            continue
        if requested_level != allowed_level:
            return False
    return len(allowed_levels) == len(requested_levels)


class UserManager:
    @staticmethod
    def create_user(username, password):
        if not USERNAME_PATTERN.fullmatch(username):
            return False, "Username must be 3-128 letters, numbers, or underscores"
        if len(password) < 12:
            return False, "Password must be at least 12 characters long"

        connection = DatabaseManager.get_connection()
        if not connection:
            return False, "Database unavailable"

        cursor = None
        try:
            cursor = connection.cursor()
            cursor.execute(
                "INSERT INTO mqtt_users (username, password_hash) VALUES (%s, %s)",
                (username, make_password_hash(password)),
            )
            user_id = cursor.lastrowid
            cursor.executemany(
                """
                INSERT INTO mqtt_acl (user_id, client_id, action, topic_filter)
                VALUES (%s, '*', %s, %s)
                """,
                [
                    (user_id, "publish", f"users/{username}/#"),
                    (user_id, "subscribe", f"users/{username}/#"),
                ],
            )
            connection.commit()
            return True, "User created successfully"
        except Error as error:
            connection.rollback()
            if getattr(error, "errno", None) == 1062:
                return False, "User already exists"
            logger.error("User creation error: %s", error)
            return False, "Failed to create user"
        finally:
            if cursor:
                cursor.close()
            connection.close()

    @staticmethod
    def migrate_legacy_user(username, password):
        legacy_records = DatabaseManager.execute_query(
            "SELECT client_id, password, publish_acl, subscribe_acl FROM vmq_auth_acl WHERE username = %s",
            (username,),
            fetch=True,
        )
        if not legacy_records:
            return False

        legacy_hash = hashlib.sha256(password.encode()).hexdigest()
        if not any(
            record["password"] and hmac.compare_digest(record["password"], legacy_hash)
            for record in legacy_records
        ):
            return False

        connection = DatabaseManager.get_connection()
        if not connection:
            return False

        cursor = None
        try:
            cursor = connection.cursor()
            cursor.execute(
                "INSERT INTO mqtt_users (username, password_hash) VALUES (%s, %s)",
                (username, make_password_hash(password)),
            )
            user_id = cursor.lastrowid
            for record in legacy_records:
                for action, field in (("publish", "publish_acl"), ("subscribe", "subscribe_acl")):
                    for entry in json.loads(record[field] or "[]"):
                        topic_filter = entry.get("pattern")
                        if not topic_filter:
                            continue
                        topic_filter = topic_filter.replace("${username}", username).replace("%u", username)
                        cursor.execute(
                            """
                            INSERT IGNORE INTO mqtt_acl (user_id, client_id, action, topic_filter)
                            VALUES (%s, %s, %s, %s)
                            """,
                            (user_id, record["client_id"], action, topic_filter),
                        )
            connection.commit()
            logger.info("Migrated legacy MQTT account: %s", username)
            return True
        except (Error, TypeError, ValueError) as error:
            connection.rollback()
            logger.error("Legacy account migration error: %s", error)
            return False
        finally:
            if cursor:
                cursor.close()
            connection.close()

    @staticmethod
    def authenticate_user(username, password):
        records = DatabaseManager.execute_query(
            "SELECT password_hash FROM mqtt_users WHERE username = %s",
            (username,),
            fetch=True,
        )
        if records:
            return check_password_hash(records[0]["password_hash"], password)
        return UserManager.migrate_legacy_user(username, password)

    @staticmethod
    def get_user_info(username):
        accounts = DatabaseManager.execute_query(
            "SELECT username FROM mqtt_users WHERE username = %s",
            (username,),
            fetch=True,
        )
        if not accounts:
            return None

        records = DatabaseManager.execute_query(
            """
            SELECT acl.action, acl.topic_filter
            FROM mqtt_acl AS acl
            JOIN mqtt_users AS users ON users.user_id = acl.user_id
            WHERE users.username = %s
            ORDER BY acl.action, acl.topic_filter
            """,
            (username,),
            fetch=True,
        )
        if records is None:
            return None

        return {
            "username": username,
            "publish_acl": [
                {"pattern": record["topic_filter"]}
                for record in records
                if record["action"] == "publish"
            ],
            "subscribe_acl": [
                {"pattern": record["topic_filter"]}
                for record in records
                if record["action"] == "subscribe"
            ],
        }

    @staticmethod
    def has_admin_role(username):
        records = DatabaseManager.execute_query(
            "SELECT is_admin FROM mqtt_users WHERE username = %s",
            (username,),
            fetch=True,
        )
        return bool(records and records[0]["is_admin"])

    @staticmethod
    def allows(username, client_id, access, topic):
        action = {"1": "subscribe", "2": "publish"}.get(access, access)
        if action not in {"publish", "subscribe"}:
            return False

        records = DatabaseManager.execute_query(
            """
                        SELECT acl.topic_filter
                        FROM mqtt_acl AS acl
                        JOIN mqtt_users AS users ON users.user_id = acl.user_id
                        WHERE users.username = %s
                            AND acl.action = %s
                            AND (acl.client_id = '*' OR acl.client_id = %s)
            """,
            (username, action, client_id),
            fetch=True,
        )
        if records is None:
            return False

        for record in records:
            if action == "publish" and topic_matches(record["topic_filter"], topic):
                return True
            if action == "subscribe" and subscription_is_allowed(record["topic_filter"], topic):
                return True

        device_records = DatabaseManager.execute_query(
            """
            SELECT access_rule.device_id, access_rule.can_publish, access_rule.can_subscribe
            FROM mqtt_device_access AS access_rule
            JOIN mqtt_users AS users ON users.user_id = access_rule.user_id
            WHERE users.username = %s
            """,
            (username,),
            fetch=True,
        )
        if device_records is None:
            return False

        for record in device_records:
            topic_filter = f"{record['device_id']}/#"
            if action == "publish" and record["can_publish"] and topic_matches(topic_filter, topic):
                return True
            if action == "subscribe" and record["can_subscribe"] and subscription_is_allowed(topic_filter, topic):
                return True
        return False


class DeviceManager:
    @staticmethod
    def lock_device_claim(cursor, user_id, device_id):
        cursor.execute(
            """
            INSERT INTO mqtt_devices (owner_user_id, device_id)
            VALUES (%s, %s)
            ON DUPLICATE KEY UPDATE device_id = device_id
            """,
            (user_id, device_id),
        )
        cursor.execute(
            """
            SELECT owner_user_id, device_id FROM mqtt_devices
            WHERE device_id = %s FOR UPDATE
            """,
            (device_id,),
        )
        return cursor.fetchone()

    @staticmethod
    def grant_device_access(cursor, user_id, device_id):
        cursor.execute(
            """
            INSERT INTO mqtt_device_access (user_id, device_id, can_publish, can_subscribe)
            VALUES (%s, %s, TRUE, TRUE)
            ON DUPLICATE KEY UPDATE can_publish = TRUE, can_subscribe = TRUE
            """,
            (user_id, device_id),
        )

    @staticmethod
    def add_device_access(username, device_id, supplied_credentials=None):
        if not DEVICE_ID_PATTERN.fullmatch(device_id):
            return {"error": "Invalid device ID format"}, 400

        connection = DatabaseManager.get_connection()
        if not connection:
            return {"error": "Database unavailable"}, 503

        cursor = None
        password_to_return = None
        try:
            # Read the latest credential after waiting for the device row lock.
            connection.start_transaction(isolation_level="READ COMMITTED")
            cursor = connection.cursor(dictionary=True, buffered=True)
            cursor.execute("SELECT user_id FROM mqtt_users WHERE username = %s", (username,))
            user = cursor.fetchone()
            if not user:
                connection.rollback()
                return {"error": "User not found"}, 400
            user_id = user["user_id"]

            owner = DeviceManager.lock_device_claim(cursor, user_id, device_id)
            if not owner or owner["owner_user_id"] != user_id:
                connection.rollback()
                return {"error": "Device already registered to another user"}, 409
            device_id = owner["device_id"]
            cursor.execute(
                """
                SELECT mqtt_username, password_hash FROM mqtt_device_credentials
                WHERE owner_user_id = %s AND device_id = %s
                """,
                (user_id, device_id),
            )
            credential = cursor.fetchone()
            credentials_created = credential is None
            if credential:
                mqtt_username = credential["mqtt_username"]
                if supplied_credentials is not None:
                    supplied_username, supplied_password = supplied_credentials
                    if mqtt_username != supplied_username or not check_password_hash(
                        credential["password_hash"], supplied_password
                    ):
                        connection.rollback()
                        return {"error": "Device already has different MQTT credentials"}, 409
            else:
                mqtt_username, mqtt_password = supplied_credentials or generate_device_credentials()
                cursor.execute(
                    """
                    INSERT INTO mqtt_device_credentials
                        (owner_user_id, device_id, mqtt_username, password_hash)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (user_id, device_id, mqtt_username, make_password_hash(mqtt_password)),
                )
                if supplied_credentials is None:
                    password_to_return = mqtt_password

            DeviceManager.grant_device_access(cursor, user_id, device_id)
            connection.commit()
        except Error as error:
            connection.rollback()
            if supplied_credentials is not None and error.errno == ER_DUP_ENTRY:
                return {"error": "MQTT username is already in use"}, 409
            logger.error("Device registration database error: %s", error.errno)
            return {"error": "Failed to register device"}, 503
        finally:
            if cursor:
                cursor.close()
            connection.close()

        acl_ready, message = DeviceManager.rebuild_acl()
        return {
            "message": message,
            "device_id": device_id,
            "mqtt_username": mqtt_username,
            "mqtt_password": password_to_return,
            "credentials_created": credentials_created,
            "topic_filter": f"{device_id}/#",
            "acl_ready": acl_ready,
        }, 200

    @staticmethod
    def rotate_device_password(username, device_id):
        if not DEVICE_ID_PATTERN.fullmatch(device_id):
            return False, "Invalid device ID format"

        connection = DatabaseManager.get_connection()
        if not connection:
            return False, "Database unavailable"

        cursor = None
        try:
            cursor = connection.cursor(dictionary=True, buffered=True)
            cursor.execute(
                """
                SELECT devices.owner_user_id
                FROM mqtt_devices AS devices
                JOIN mqtt_users AS users ON users.user_id = devices.owner_user_id
                WHERE users.username = %s AND devices.device_id = %s
                FOR UPDATE
                """,
                (username, device_id),
            )
            device = cursor.fetchone()
            if not device:
                connection.rollback()
                return False, "Device not found"

            cursor.execute(
                """
                SELECT mqtt_username FROM mqtt_device_credentials
                WHERE owner_user_id = %s AND device_id = %s
                """,
                (device["owner_user_id"], device_id),
            )
            credential = cursor.fetchone()
            mqtt_username, mqtt_password = generate_device_credentials(
                credential["mqtt_username"] if credential else None
            )
            password_hash = make_password_hash(mqtt_password)
            if credential:
                cursor.execute(
                    """
                    UPDATE mqtt_device_credentials SET mqtt_username = %s, password_hash = %s
                    WHERE owner_user_id = %s AND device_id = %s
                    """,
                    (mqtt_username, password_hash, device["owner_user_id"], device_id),
                )
            else:
                cursor.execute(
                    """
                    INSERT INTO mqtt_device_credentials
                        (owner_user_id, device_id, mqtt_username, password_hash)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (device["owner_user_id"], device_id, mqtt_username, password_hash),
                )
            connection.commit()
        except Error as error:
            connection.rollback()
            logger.error("Device credential rotation error: %s", error)
            return False, "Failed to rotate device password"
        finally:
            if cursor:
                cursor.close()
            connection.close()

        acl_ready, message = DeviceManager.rebuild_acl("Device password rotated")
        return True, {
            "message": message,
            "device_id": device_id,
            "mqtt_username": mqtt_username,
            "mqtt_password": mqtt_password,
            "topic_filter": f"{device_id}/#",
            "acl_ready": acl_ready,
        }

    @staticmethod
    def remove_device_access(username, device_id):
        connection = DatabaseManager.get_connection()
        if not connection:
            return False, "Database unavailable"

        cursor = None
        try:
            cursor = connection.cursor()
            cursor.execute(
                """
                DELETE access_rule FROM mqtt_device_access AS access_rule
                JOIN mqtt_users AS users ON users.user_id = access_rule.user_id
                WHERE users.username = %s AND access_rule.device_id = %s
                """,
                (username, device_id),
            )
            if cursor.rowcount == 0:
                connection.rollback()
                return False, "Device not found"
            cursor.execute(
                """
                DELETE devices FROM mqtt_devices AS devices
                JOIN mqtt_users AS users ON users.user_id = devices.owner_user_id
                WHERE users.username = %s AND devices.device_id = %s
                """,
                (username, device_id),
            )
            connection.commit()
        except Error as error:
            connection.rollback()
            logger.error("Device access removal error: %s", error)
            return False, "Failed to remove device access"
        finally:
            if cursor:
                cursor.close()
            connection.close()

        return DeviceManager.rebuild_acl("Device access removed")

    @staticmethod
    def get_user_devices(username):
        records = DatabaseManager.execute_query(
            """
            SELECT access_rule.device_id
            FROM mqtt_device_access AS access_rule
            JOIN mqtt_users AS users ON users.user_id = access_rule.user_id
            WHERE users.username = %s
            ORDER BY access_rule.device_id
            """,
            (username,),
            fetch=True,
        )
        return [record["device_id"] for record in records or []]

    @staticmethod
    def authenticate_device(mqtt_username, password):
        if not mqtt_username.startswith(DEVICE_MQTT_USERNAME_PREFIX):
            return False
        records = DatabaseManager.execute_query(
            "SELECT password_hash FROM mqtt_device_credentials WHERE mqtt_username = %s",
            (mqtt_username,),
            fetch=True,
        )
        return bool(records and check_password_hash(records[0]["password_hash"], password))

    @staticmethod
    def allows_device(mqtt_username, access, topic):
        if not mqtt_username.startswith(DEVICE_MQTT_USERNAME_PREFIX):
            return False
        action = {"1": "subscribe", "2": "publish"}.get(access, access)
        if action not in {"publish", "subscribe"}:
            return False
        records = DatabaseManager.execute_query(
            "SELECT device_id FROM mqtt_device_credentials WHERE mqtt_username = %s",
            (mqtt_username,),
            fetch=True,
        )
        if not records:
            return False
        topic_filter = f"{records[0]['device_id']}/#"
        if action == "publish":
            return topic_matches(topic_filter, topic)
        return subscription_is_allowed(topic_filter, topic)

    @staticmethod
    def rebuild_acl(success_message="Device access granted"):
        if ACL_MODE == "http":
            return True, f"{success_message}; HTTP ACL mode is active"
        try:
            rule_count = render_acl_file()
            return True, f"{success_message}; rendered {rule_count} ACL rules"
        except (Error, OSError) as error:
            logger.error("ACL render error: %s", error)
            return False, "Device access changed but ACL rendering failed"


class DeviceSetupManager:
    @staticmethod
    def create(username):
        mqtt_username, mqtt_password = generate_device_credentials(
            DEVICE_SETUP_USERNAME_PREFIX + secrets.token_hex(12)
        )
        inserted = DatabaseManager.execute_query(
            """
            INSERT INTO mqtt_device_setups (mqtt_username, owner_user_id, password_hash, expires_at)
            SELECT %s, user_id, %s, TIMESTAMPADD(SECOND, %s, UTC_TIMESTAMP())
            FROM mqtt_users WHERE username = %s
            """,
            (mqtt_username, make_password_hash(mqtt_password), DEVICE_SETUP_LIFETIME_SECONDS, username),
        )
        if inserted is None:
            return {"error": "Device setup unavailable"}, 503
        if not inserted:
            return {"error": "User not found"}, 404
        return {
            "setup_id": mqtt_username,
            "mqtt_username": mqtt_username,
            "mqtt_password": mqtt_password,
            "expires_in": DEVICE_SETUP_LIFETIME_SECONDS,
        }, 201

    @staticmethod
    def get_status(username, setup_id):
        records = DatabaseManager.execute_query(
            """
            SELECT setup.device_id, setup.acl_ready,
              CASE
                WHEN setup.status = 'pending' AND setup.expires_at <= UTC_TIMESTAMP() THEN 'expired'
                WHEN setup.status = 'complete' AND credential.mqtt_username IS NULL THEN 'superseded'
                ELSE setup.status
              END AS status
            FROM mqtt_device_setups AS setup
            JOIN mqtt_users AS users ON users.user_id = setup.owner_user_id
            LEFT JOIN mqtt_device_credentials AS credential
              ON credential.mqtt_username = setup.mqtt_username
              AND credential.owner_user_id = setup.owner_user_id
              AND credential.device_id = setup.device_id
            WHERE users.username = %s AND setup.mqtt_username = %s
            """,
            (username, setup_id),
            fetch=True,
        )
        if records is None:
            return {"error": "Device setup unavailable"}, 503
        if not records:
            return {"error": "Device setup not found"}, 404
        setup = records[0]
        return {
            "setup_id": setup_id,
            "status": setup["status"],
            "device_id": setup["device_id"],
            "acl_ready": setup["status"] == "complete" and bool(setup["acl_ready"]),
        }, 200

    @staticmethod
    def activate_pending(cursor, setup, device_id):
        user_id = setup["owner_user_id"]
        mqtt_username = setup["mqtt_username"]
        device = DeviceManager.lock_device_claim(cursor, user_id, device_id)
        if device["owner_user_id"] != user_id or device["device_id"] != device_id:
            conflict = "ownership_conflict" if device["owner_user_id"] != user_id else "device_id_conflict"
            cursor.execute(
                """
                UPDATE mqtt_device_setups SET status = %s, password_hash = NULL
                WHERE mqtt_username = %s
                """,
                (conflict, mqtt_username),
            )
            return False

        cursor.execute(
            "DELETE FROM mqtt_device_credentials WHERE owner_user_id = %s AND device_id = %s",
            (user_id, device_id),
        )
        cursor.execute(
            """
            INSERT INTO mqtt_device_credentials (owner_user_id, device_id, mqtt_username, password_hash)
            VALUES (%s, %s, %s, %s)
            """,
            (user_id, device_id, mqtt_username, setup["password_hash"]),
        )
        DeviceManager.grant_device_access(cursor, user_id, device_id)
        cursor.execute(
            """
            UPDATE mqtt_device_setups SET status = 'complete', password_hash = NULL,
              device_id = %s, acl_ready = %s WHERE mqtt_username = %s
            """,
            (device_id, ACL_MODE == "http", mqtt_username),
        )
        return True

    @staticmethod
    def authenticate(mqtt_username, password, client_id):
        if not DEVICE_ID_PATTERN.fullmatch(client_id):
            return False

        connection = DatabaseManager.get_connection()
        if not connection:
            return False
        cursor = None
        try:
            connection.start_transaction(isolation_level="READ COMMITTED")
            cursor = connection.cursor(dictionary=True, buffered=True)
            cursor.execute(
                """
                SELECT mqtt_username, owner_user_id, password_hash, status, device_id, acl_ready,
                  expires_at <= UTC_TIMESTAMP() AS expired
                FROM mqtt_device_setups WHERE mqtt_username = %s FOR UPDATE
                """,
                (mqtt_username,),
            )
            setup = cursor.fetchone()
            if not setup or setup["mqtt_username"] != mqtt_username:
                return False

            if setup["status"] == "pending":
                if setup["expired"] or not check_password_hash(setup["password_hash"], password):
                    return False
                accepted = DeviceSetupManager.activate_pending(cursor, setup, client_id)
                connection.commit()
                if not accepted:
                    return False
            elif setup["status"] == "complete" and setup["device_id"] == client_id:
                cursor.execute(
                    """
                    SELECT password_hash FROM mqtt_device_credentials
                    WHERE mqtt_username = %s AND device_id = %s AND owner_user_id = %s
                    """,
                    (mqtt_username, client_id, setup["owner_user_id"]),
                )
                credential = cursor.fetchone()
                if not credential or not check_password_hash(credential["password_hash"], password):
                    return False
            else:
                return False
        except Error as error:
            connection.rollback()
            logger.error("Device setup authentication database error: %s", error.errno)
            return False
        finally:
            if cursor:
                cursor.close()
            connection.close()

        if ACL_MODE == "http" or setup["acl_ready"]:
            return True
        acl_ready, _ = DeviceManager.rebuild_acl()
        if acl_ready:
            DatabaseManager.execute_query(
                "UPDATE mqtt_device_setups SET acl_ready = TRUE WHERE mqtt_username = %s",
                (mqtt_username,),
            )
        return acl_ready


@app.route("/")
def serve_frontend():
    return send_from_directory("static", "index.html")


@app.route("/api/health", methods=["GET"])
def health_check():
    return jsonify({"status": "healthy", "timestamp": datetime.now().isoformat()})


@app.route("/api/auth/register", methods=["POST"])
def register():
    data = request.get_json(silent=True) or {}
    success, message = UserManager.create_user(data.get("username", ""), data.get("password", ""))
    if success:
        return jsonify({"message": message, "username": data["username"]}), 201
    return jsonify({"error": message}), 400


@app.route("/api/auth/login", methods=["POST"])
def login():
    data = request.get_json(silent=True) or {}
    username = data.get("username", "")
    if not UserManager.authenticate_user(username, data.get("password", "")):
        return jsonify({"error": "Invalid credentials"}), 401
    return jsonify({"access_token": create_access_token(identity=username), "username": username}), 200


@app.route("/api/user/profile", methods=["GET"])
@jwt_required()
def get_profile():
    user_info = UserManager.get_user_info(get_jwt_identity())
    if user_info is None:
        return jsonify({"error": "User not found"}), 404
    return jsonify(user_info), 200


@app.route("/api/devices", methods=["GET"])
@jwt_required()
def get_devices():
    return jsonify({"devices": DeviceManager.get_user_devices(get_jwt_identity())}), 200


@app.route("/api/device-setups", methods=["POST"])
@jwt_required()
def create_device_setup():
    result, status = DeviceSetupManager.create(get_jwt_identity())
    response = jsonify(result)
    response.headers["Cache-Control"] = "no-store"
    return response, status


@app.route("/api/device-setups/<setup_id>", methods=["GET"])
@jwt_required()
def get_device_setup(setup_id):
    result, status = DeviceSetupManager.get_status(get_jwt_identity(), setup_id)
    return jsonify(result), status


@app.route("/api/devices/<device_id>", methods=["POST"])
@jwt_required()
def add_device(device_id):
    supplied_credentials = None
    if request.get_data():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "Expected a JSON object"}), 400
        if data:
            mqtt_username = data.get("mqtt_username")
            mqtt_password = data.get("mqtt_password")
            if (
                not isinstance(mqtt_username, str)
                or not DEVICE_MQTT_USERNAME_PATTERN.fullmatch(mqtt_username)
                or mqtt_username.startswith(DEVICE_SETUP_USERNAME_PREFIX)
            ):
                return jsonify({"error": "Invalid or missing mqtt_username"}), 400
            if not isinstance(mqtt_password, str) or not DEVICE_MQTT_PASSWORD_PATTERN.fullmatch(mqtt_password):
                return jsonify({"error": "Invalid or missing mqtt_password"}), 400
            supplied_credentials = (mqtt_username, mqtt_password)

    result, status = DeviceManager.add_device_access(get_jwt_identity(), device_id, supplied_credentials)
    response = jsonify(result)
    response.headers["Cache-Control"] = "no-store"
    return response, status


@app.route("/api/devices/<device_id>/credentials", methods=["POST"])
@jwt_required()
def rotate_device_password(device_id):
    success, result = DeviceManager.rotate_device_password(get_jwt_identity(), device_id)
    if success:
        response = jsonify(result)
        response.headers["Cache-Control"] = "no-store"
        return response, 200
    return jsonify({"error": result}), 404 if result == "Device not found" else 400


@app.route("/api/devices/<device_id>", methods=["DELETE"])
@jwt_required()
def remove_device(device_id):
    success, message = DeviceManager.remove_device_access(get_jwt_identity(), device_id)
    if success:
        return jsonify({"message": message}), 200
    return jsonify({"error": message}), 404


@app.route("/api/mqtt/topics", methods=["GET"])
@jwt_required()
def get_mqtt_topics():
    user_info = UserManager.get_user_info(get_jwt_identity())
    if user_info is None:
        return jsonify({"error": "User not found"}), 404
    topics = {
        "publish": [entry["pattern"] for entry in user_info["publish_acl"]],
        "subscribe": [entry["pattern"] for entry in user_info["subscribe_acl"]],
    }
    return jsonify({"topics": topics}), 200


@app.route("/api/admin/users", methods=["GET"])
@jwt_required()
def list_users():
    if not UserManager.has_admin_role(get_jwt_identity()):
        return jsonify({"error": "Access denied"}), 403
    records = DatabaseManager.execute_query("SELECT username FROM mqtt_users ORDER BY username", fetch=True)
    users = [UserManager.get_user_info(record["username"]) for record in records or []]
    return jsonify({"users": users}), 200


@app.route("/api/admin/acl/rebuild", methods=["POST"])
@jwt_required()
def rebuild_acl():
    if not UserManager.has_admin_role(get_jwt_identity()):
        return jsonify({"error": "Access denied"}), 403
    success, message = DeviceManager.rebuild_acl("ACL rebuilt")
    if success:
        return jsonify({"message": message}), 200
    return jsonify({"error": message}), 500


@app.route("/internal/mqtt/auth", methods=["POST"])
def mqtt_auth():
    username = request.form.get("username", "")
    password = request.form.get("password", "")
    if username.startswith(DEVICE_SETUP_USERNAME_PREFIX):
        client_id = request.form.get("clientid", "")
        if password and DeviceSetupManager.authenticate(username, password, client_id):
            return "", 200
        return "", 403
    if username and password and (
        DeviceManager.authenticate_device(username, password)
        if username.startswith(DEVICE_MQTT_USERNAME_PREFIX)
        else UserManager.authenticate_user(username, password)
    ):
        return "", 200
    return "", 403


@app.route("/internal/mqtt/acl", methods=["POST"])
def mqtt_acl():
    username = request.form.get("username", "")
    client_id = request.form.get("clientid", "")
    access = request.form.get("access", "")
    topic = request.form.get("topic", "")
    if username and client_id and access and topic and (
        DeviceManager.allows_device(username, access, topic)
        if username.startswith(DEVICE_MQTT_USERNAME_PREFIX)
        else UserManager.allows(username, client_id, access, topic)
    ):
        return "", 200
    return "", 403


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
