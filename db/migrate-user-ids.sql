USE vernemq_db;

DELIMITER //

CREATE PROCEDURE migrate_mqtt_user_ids()
BEGIN
  DECLARE legacy_schema BOOLEAN;

  SELECT COUNT(*) = 0 INTO legacy_schema
  FROM information_schema.columns
  WHERE table_schema = DATABASE()
    AND table_name = 'mqtt_users'
    AND column_name = 'user_id';

  IF legacy_schema THEN
    ALTER TABLE mqtt_users
      ADD COLUMN user_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT FIRST,
      ADD UNIQUE KEY mqtt_users_user_id_unique (user_id);

    ALTER TABLE mqtt_acl ADD COLUMN user_id BIGINT UNSIGNED NULL AFTER username;
    UPDATE mqtt_acl AS acl
    JOIN mqtt_users AS users ON users.username = acl.username
    SET acl.user_id = users.user_id;
    ALTER TABLE mqtt_acl DROP FOREIGN KEY mqtt_acl_user_fk;
    ALTER TABLE mqtt_acl DROP PRIMARY KEY;
    ALTER TABLE mqtt_acl
      MODIFY COLUMN user_id BIGINT UNSIGNED NOT NULL,
      ADD PRIMARY KEY (user_id, client_id, action, topic_filter),
      ADD CONSTRAINT mqtt_acl_user_id_fk
        FOREIGN KEY (user_id) REFERENCES mqtt_users(user_id) ON DELETE CASCADE;
    ALTER TABLE mqtt_acl DROP COLUMN username;

    ALTER TABLE mqtt_devices ADD COLUMN owner_user_id BIGINT UNSIGNED NULL AFTER owner_username;
    UPDATE mqtt_devices AS devices
    JOIN mqtt_users AS users ON users.username = devices.owner_username
    SET devices.owner_user_id = users.user_id;
    ALTER TABLE mqtt_devices DROP FOREIGN KEY mqtt_devices_user_fk;
    ALTER TABLE mqtt_devices DROP PRIMARY KEY;
    ALTER TABLE mqtt_devices
      MODIFY COLUMN owner_user_id BIGINT UNSIGNED NOT NULL,
      ADD PRIMARY KEY (owner_user_id, device_id),
      ADD CONSTRAINT mqtt_devices_owner_user_id_fk
        FOREIGN KEY (owner_user_id) REFERENCES mqtt_users(user_id) ON DELETE CASCADE;
    ALTER TABLE mqtt_devices DROP COLUMN owner_username;

    ALTER TABLE mqtt_device_access ADD COLUMN user_id BIGINT UNSIGNED NULL AFTER username;
    UPDATE mqtt_device_access AS access_rule
    JOIN mqtt_users AS users ON users.username = access_rule.username
    SET access_rule.user_id = users.user_id;
    ALTER TABLE mqtt_device_access DROP FOREIGN KEY mqtt_device_access_user_fk;
    ALTER TABLE mqtt_device_access DROP PRIMARY KEY;
    ALTER TABLE mqtt_device_access
      MODIFY COLUMN user_id BIGINT UNSIGNED NOT NULL,
      ADD PRIMARY KEY (user_id, device_id),
      ADD CONSTRAINT mqtt_device_access_user_id_fk
        FOREIGN KEY (user_id) REFERENCES mqtt_users(user_id) ON DELETE CASCADE;
    ALTER TABLE mqtt_device_access DROP COLUMN username;

    ALTER TABLE mqtt_users
      DROP PRIMARY KEY,
      ADD PRIMARY KEY (user_id),
      ADD UNIQUE KEY mqtt_users_username_unique (username);
    ALTER TABLE mqtt_users DROP INDEX mqtt_users_user_id_unique;

    INSERT IGNORE INTO mqtt_device_access (user_id, device_id, can_publish, can_subscribe)
    SELECT owner_user_id, device_id, TRUE, TRUE FROM mqtt_devices;
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM information_schema.statistics
    WHERE table_schema = DATABASE()
      AND table_name = 'mqtt_devices'
      AND index_name = 'mqtt_devices_device_id_unique'
  ) THEN
    ALTER TABLE mqtt_devices
      ADD UNIQUE KEY mqtt_devices_device_id_unique (device_id);
  END IF;
END//

DELIMITER ;

CALL migrate_mqtt_user_ids();
DROP PROCEDURE migrate_mqtt_user_ids;

-- Each physical device uses a credential independent of its owner's password.
-- A credential belongs to one owner/device assignment and disappears with it.
CREATE TABLE IF NOT EXISTS mqtt_device_credentials (
  owner_user_id BIGINT UNSIGNED NOT NULL,
  device_id VARCHAR(128) NOT NULL,
  mqtt_username VARCHAR(64) NOT NULL,
  password_hash VARCHAR(255) NOT NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (owner_user_id, device_id),
  UNIQUE KEY mqtt_device_credentials_username_unique (mqtt_username),
  CONSTRAINT mqtt_device_credentials_device_fk
    FOREIGN KEY (owner_user_id, device_id)
    REFERENCES mqtt_devices(owner_user_id, device_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS mqtt_device_setups (
  mqtt_username VARCHAR(64) NOT NULL,
  owner_user_id BIGINT UNSIGNED NOT NULL,
  password_hash VARCHAR(255) NULL,
  expires_at DATETIME NOT NULL,
  status ENUM('pending', 'complete', 'ownership_conflict', 'device_id_conflict') NOT NULL DEFAULT 'pending',
  device_id VARCHAR(128) NULL,
  acl_ready BOOLEAN NOT NULL DEFAULT FALSE,
  PRIMARY KEY (mqtt_username),
  CONSTRAINT mqtt_device_setups_owner_user_id_fk
    FOREIGN KEY (owner_user_id) REFERENCES mqtt_users(user_id) ON DELETE CASCADE
);
