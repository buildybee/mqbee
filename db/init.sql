-- MYSQL_DATABASE must remain vernemq_db, matching .env.example.
USE vernemq_db;

CREATE TABLE IF NOT EXISTS mqtt_users (
  user_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  username VARCHAR(128) NOT NULL,
  password_hash VARCHAR(255) NOT NULL,
  is_admin BOOLEAN NOT NULL DEFAULT FALSE,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (user_id),
  UNIQUE KEY mqtt_users_username_unique (username)
);

CREATE TABLE IF NOT EXISTS mqtt_acl (
  user_id BIGINT UNSIGNED NOT NULL,
  client_id VARCHAR(128) NOT NULL DEFAULT '*',
  action ENUM('publish', 'subscribe') NOT NULL,
  topic_filter VARCHAR(256) NOT NULL,
  PRIMARY KEY (user_id, client_id, action, topic_filter),
  CONSTRAINT mqtt_acl_user_id_fk
    FOREIGN KEY (user_id) REFERENCES mqtt_users(user_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS mqtt_devices (
  owner_user_id BIGINT UNSIGNED NOT NULL,
  device_id VARCHAR(128) NOT NULL,
  PRIMARY KEY (owner_user_id, device_id),
  UNIQUE KEY mqtt_devices_device_id_unique (device_id),
  CONSTRAINT mqtt_devices_owner_user_id_fk
    FOREIGN KEY (owner_user_id) REFERENCES mqtt_users(user_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS mqtt_device_access (
  user_id BIGINT UNSIGNED NOT NULL,
  device_id VARCHAR(128) NOT NULL,
  can_publish BOOLEAN NOT NULL DEFAULT TRUE,
  can_subscribe BOOLEAN NOT NULL DEFAULT TRUE,
  PRIMARY KEY (user_id, device_id),
  CONSTRAINT mqtt_device_access_user_id_fk
    FOREIGN KEY (user_id) REFERENCES mqtt_users(user_id) ON DELETE CASCADE
);

-- Retained only to migrate existing VerneMQ users when they first authenticate.
CREATE TABLE IF NOT EXISTS vmq_auth_acl (
    mountpoint VARCHAR(10) NOT NULL,
    client_id VARCHAR(128) NOT NULL,
    username VARCHAR(128) NOT NULL,
    password VARCHAR(128),
    publish_acl TEXT,
    subscribe_acl TEXT,
    CONSTRAINT vmq_auth_acl_primary_key PRIMARY KEY (mountpoint,
    client_id, username)
);
