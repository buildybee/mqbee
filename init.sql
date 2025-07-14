-- Create the database that VerneMQ will use
CREATE DATABASE IF NOT EXISTS vernemq_db;

-- Create the vernmq_user for the API to create manage users 
CREATE USER IF NOT EXISTS 'vernmq_user'@'%' IDENTIFIED BY 'vernmq_password';
CREATE USER IF NOT EXISTS 'vernmq_user'@'localhost' IDENTIFIED BY 'vernmq_password';
GRANT ALL PRIVILEGES ON vernemq_db.* TO 'vernmq_user'@'%';
GRANT ALL PRIVILEGES ON vernemq_db.* TO 'vernmq_user'@'localhost';
FLUSH PRIVILEGES;

USE vernemq_db;

-- Create the table for Access Control Lists (ACLs)
CREATE TABLE vmq_auth_acl (
    mountpoint VARCHAR(10) NOT NULL,
    client_id VARCHAR(128) NOT NULL,
    username VARCHAR(128) NOT NULL,
    password VARCHAR(128),
    publish_acl TEXT,
    subscribe_acl TEXT,
    PRIMARY KEY (mountpoint, client_id, username)
);

-- Insert test users
INSERT INTO vmq_auth_acl 
    (mountpoint, client_id, username, password, publish_acl, subscribe_acl) 
VALUES 
    -- test-user with specific client_id
    ('', 'test-client', 'test-user', SHA2('123', 256), 
     '[{"pattern":"a/b/c"},{"pattern":"c/b/#"},{"pattern":"test/#"}]', 
     '[{"pattern":"a/b/c"},{"pattern":"c/b/#"},{"pattern":"test/#"}]'),
    
    -- test-user with wildcard client_id (allows any client_id)
    ('', '*', 'test-user', SHA2('123', 256), 
     '[{"pattern":"a/b/c"},{"pattern":"c/b/#"},{"pattern":"test/#"}]', 
     '[{"pattern":"a/b/c"},{"pattern":"c/b/#"},{"pattern":"test/#"}]'),
    
    -- admin user with full access
    ('', '*', 'admin', SHA2('admin123', 256), 
     '[{"pattern":"#"}]', 
     '[{"pattern":"#"}]'),
    
    -- sensor user with restricted access
    ('', '*', 'sensor1', SHA2('sensor123', 256), 
     '[{"pattern":"sensors/+/data"}]', 
     '[{"pattern":"sensors/+/config"}]');

-- Display the created users
SELECT username, client_id, 
       CASE WHEN password IS NOT NULL THEN 'SET' ELSE 'NOT SET' END as password_status,
       publish_acl, subscribe_acl 
FROM vmq_auth_acl;