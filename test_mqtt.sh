#!/bin/bash

# MQTT Test Script for VerneMQ with MySQL Authentication
# This script tests various users and their permissions

MQTT_HOST="localhost"
MQTT_PORT="1883"
TIMEOUT=5

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# Function to print colored output
print_info() {
    echo -e "${BLUE}[INFO]${NC} $1"
}

print_success() {
    echo -e "${GREEN}[SUCCESS]${NC} $1"
}

print_error() {
    echo -e "${RED}[ERROR]${NC} $1"
}

print_warning() {
    echo -e "${YELLOW}[WARNING]${NC} $1"
}

# Function to test MQTT connection
test_mqtt_connection() {
    local username=$1
    local password=$2
    local client_id=$3
    local topic=$4
    local message=$5
    local test_name=$6
    
    print_info "Testing: $test_name"
    print_info "  User: $username, Client: $client_id, Topic: $topic"
    
    # Test publish
    echo "  Publishing message: '$message'"
    if mosquitto_pub -h $MQTT_HOST -p $MQTT_PORT -i "${client_id}_pub" -t "$topic" -m "$message" -u "$username" -P "$password" -d 2>/dev/null; then
        print_success "  ✓ Publish successful"
        
        # Test subscribe
        echo "  Subscribing to topic..."
        local received_message
        received_message=$(timeout $TIMEOUT mosquitto_sub -h $MQTT_HOST -p $MQTT_PORT -i "${client_id}_sub" -t "$topic" -u "$username" -P "$password" -C 1 2>/dev/null)
        
        if [ $? -eq 0 ] && [ -n "$received_message" ]; then
            print_success "  ✓ Subscribe successful - Received: '$received_message'"
            return 0
        else
            print_error "  ✗ Subscribe failed or no message received"
            return 1
        fi
    else
        print_error "  ✗ Publish failed"
        return 1
    fi
}

# Function to test publish/subscribe flow
test_pub_sub_flow() {
    local username=$1
    local password=$2
    local client_id=$3
    local topic=$4
    local message=$5
    local test_name=$6
    
    print_info "Testing Pub/Sub Flow: $test_name"
    print_info "  User: $username, Topic: $topic"
    
    # Start subscriber in background
    timeout $TIMEOUT mosquitto_sub -h $MQTT_HOST -p $MQTT_PORT -i "${client_id}_sub" -t "$topic" -u "$username" -P "$password" -d > /tmp/mqtt_sub_output 2>&1 &
    local sub_pid=$!
    
    # Wait a moment for subscriber to connect
    sleep 1
    
    # Publish message
    if mosquitto_pub -h $MQTT_HOST -p $MQTT_PORT -i "${client_id}_pub" -t "$topic" -m "$message" -u "$username" -P "$password" -d 2>/dev/null; then
        print_success "  ✓ Message published successfully"
        
        # Wait for subscriber to receive
        wait $sub_pid 2>/dev/null
        
        # Check if message was received
        if grep -q "$message" /tmp/mqtt_sub_output 2>/dev/null; then
            print_success "  ✓ Message received by subscriber"
            return 0
        else
            print_error "  ✗ Message not received by subscriber"
            return 1
        fi
    else
        print_error "  ✗ Publish failed"
        kill $sub_pid 2>/dev/null
        return 1
    fi
}

# Function to test authentication failure
test_auth_failure() {
    local username=$1
    local password=$2
    local test_name=$3
    
    print_info "Testing Authentication Failure: $test_name"
    print_info "  User: $username, Password: $password"
    
    if mosquitto_pub -h $MQTT_HOST -p $MQTT_PORT -i "test_fail" -t "test/topic" -m "test" -u "$username" -P "$password" -d 2>/dev/null; then
        print_error "  ✗ Authentication should have failed but succeeded"
        return 1
    else
        print_success "  ✓ Authentication correctly failed"
        return 0
    fi
}

# Function to test ACL permissions
test_acl_permissions() {
    local username=$1
    local password=$2
    local allowed_topic=$3
    local denied_topic=$4
    local test_name=$5
    
    print_info "Testing ACL Permissions: $test_name"
    print_info "  User: $username"
    print_info "  Allowed topic: $allowed_topic"
    print_info "  Denied topic: $denied_topic"
    
    # Test allowed topic
    if mosquitto_pub -h $MQTT_HOST -p $MQTT_PORT -i "acl_test_allowed" -t "$allowed_topic" -m "allowed" -u "$username" -P "$password" -d 2>/dev/null; then
        print_success "  ✓ Allowed topic publish successful"
    else
        print_error "  ✗ Allowed topic publish failed"
        return 1
    fi
    
    # Test denied topic
    if mosquitto_pub -h $MQTT_HOST -p $MQTT_PORT -i "acl_test_denied" -t "$denied_topic" -m "denied" -u "$username" -P "$password" -d 2>/dev/null; then
        print_error "  ✗ Denied topic publish should have failed but succeeded"
        return 1
    else
        print_success "  ✓ Denied topic publish correctly failed"
        return 0
    fi
}

# Main test execution
main() {
    echo "======================================"
    echo "       VerneMQ MQTT Test Suite"
    echo "======================================"
    echo
    
    # Check if VerneMQ is running
    print_info "Checking VerneMQ connectivity..."
    if ! nc -z $MQTT_HOST $MQTT_PORT 2>/dev/null; then
        print_error "Cannot connect to VerneMQ at $MQTT_HOST:$MQTT_PORT"
        print_error "Please ensure VerneMQ is running"
        exit 1
    fi
    print_success "VerneMQ is accessible"
    echo
    
    # Test 1: Basic functionality with test-user
    print_info "=== Test 1: Basic Authentication and Pub/Sub ==="
    test_mqtt_connection "test-user" "123" "test-client" "test/basic" "Hello World" "Basic test-user functionality"
    echo
    
    # Test 2: Pub/Sub flow with test-user
    print_info "=== Test 2: Pub/Sub Flow ==="
    test_pub_sub_flow "test-user" "123" "flow-test" "test/flow" "Flow test message" "test-user pub/sub flow"
    echo
    
    # Test 3: Admin user with full access
    print_info "=== Test 3: Admin User Full Access ==="
    test_mqtt_connection "admin" "admin123" "admin-client" "admin/test" "Admin message" "Admin user test"
    echo
    
    # Test 4: Sensor user with restricted access
    print_info "=== Test 4: Sensor User Restricted Access ==="
    test_mqtt_connection "sensor1" "sensor123" "sensor-client" "sensors/temp/data" "25.5" "Sensor user allowed topic"
    echo
    
    # Test 5: Authentication failures
    print_info "=== Test 5: Authentication Failures ==="
    test_auth_failure "test-user" "wrong-password" "Wrong password"
    test_auth_failure "nonexistent-user" "123" "Non-existent user"
    echo
    
    # Test 6: ACL Permissions
    print_info "=== Test 6: ACL Permission Tests ==="
    test_acl_permissions "sensor1" "sensor123" "sensors/humidity/data" "admin/restricted" "Sensor ACL test"
    echo
    
    # Test 7: Multiple topics for test-user
    print_info "=== Test 7: Multiple Topics for test-user ==="
    test_mqtt_connection "test-user" "123" "multi-test1" "a/b/c" "Message 1" "test-user topic a/b/c"
    test_mqtt_connection "test-user" "123" "multi-test2" "c/b/anything" "Message 2" "test-user topic c/b/anything"
    echo
    
    print_info "======================================"
    print_success "Test suite completed!"
    print_info "======================================"
}

# Run the main function
main "$@" 