#!/bin/bash

# Quick MQTT Test Script
# Usage: ./quick_test.sh [username] [password] [topic] [message]

MQTT_HOST="localhost"
MQTT_PORT="1883"

# Default values
USERNAME="${1:-test-user}"
PASSWORD="${2:-123}"
TOPIC="${3:-test/quick}"
MESSAGE="${4:-Hello from quick test}"

echo "========================================"
echo "        Quick MQTT Test"
echo "========================================"
echo "Host: $MQTT_HOST:$MQTT_PORT"
echo "User: $USERNAME"
echo "Topic: $TOPIC"
echo "Message: $MESSAGE"
echo "========================================"

# Test 1: Publish
echo "1. Testing publish..."
if mosquitto_pub -h $MQTT_HOST -p $MQTT_PORT -i "quick_pub" -t "$TOPIC" -m "$MESSAGE" -u "$USERNAME" -P "$PASSWORD" -d; then
    echo "✓ Publish successful"
else
    echo "✗ Publish failed"
    exit 1
fi

echo

# Test 2: Subscribe (with timeout)
echo "2. Testing subscribe (will timeout after 5 seconds)..."
echo "Starting subscriber..."
timeout 5 mosquitto_sub -h $MQTT_HOST -p $MQTT_PORT -i "quick_sub" -t "$TOPIC" -u "$USERNAME" -P "$PASSWORD" -d &
SUB_PID=$!

# Wait a moment for subscriber to connect
sleep 1

# Publish a test message
echo "Publishing test message..."
if mosquitto_pub -h $MQTT_HOST -p $MQTT_PORT -i "quick_pub2" -t "$TOPIC" -m "Quick test message" -u "$USERNAME" -P "$PASSWORD" -d; then
    echo "✓ Test message published"
else
    echo "✗ Test message publish failed"
fi

# Wait for subscriber to finish
wait $SUB_PID

echo
echo "========================================"
echo "Quick test completed!"
echo "========================================" 