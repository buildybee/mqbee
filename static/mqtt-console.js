const mqttConsole = (() => {
    const status = document.getElementById('mqtt-console-status');
    const messages = document.getElementById('mqtt-console-messages');
    const decoder = new TextDecoder();
    const maxMessages = 200;
    const maxPayloadBytes = 8192;
    const selectDeviceMessage = messages.dataset.emptyMessage;
    let client = null;
    let filters = new Set();
    const requestedFilters = new Map();

    document.getElementById('mqtt-console-clear').addEventListener('click', () => {
        messages.replaceChildren();
    });

    function syncSubscriptions() {
        if (!client?.connected) {
            return;
        }

        const connection = client;
        const removed = [...requestedFilters.keys()].filter(filter => !filters.has(filter));

        if (removed.length) {
            for (const filter of removed) {
                requestedFilters.delete(filter);
            }
            connection.unsubscribe(removed, error => {
                if (connection === client && error) {
                    status.textContent = `MQTT unsubscribe failed: ${error.message}`;
                }
            });
        }

        for (const filter of filters) {
            if (requestedFilters.has(filter)) {
                continue;
            }
            const request = Symbol();
            requestedFilters.set(filter, request);
            connection.subscribe(filter, { qos: 0 }, (error, grants) => {
                if (connection !== client || requestedFilters.get(filter) !== request) {
                    return;
                }
                if (error || grants?.[0]?.qos !== 0) {
                    requestedFilters.delete(filter);
                    status.textContent = `MQTT subscription failed for ${filter}`;
                }
            });
        }
    }

    function addMessage(topic, payload, packet) {
        const deviceId = topic.split('/', 1)[0];
        if (!filters.has(`${deviceId}/#`)) {
            return;
        }

        const received = new Date();
        const time = document.createElement('time');
        time.dateTime = received.toISOString();
        time.textContent = received.toLocaleTimeString();
        const name = document.createElement('strong');
        name.textContent = topic;
        const body = document.createElement('pre');
        body.textContent = decoder.decode(payload.subarray(0, maxPayloadBytes));
        if (payload.length > maxPayloadBytes) {
            body.append(`\n[Showing ${maxPayloadBytes} of ${payload.length} bytes]`);
        }

        const entry = document.createElement('li');
        entry.className = 'console-message';
        entry.dataset.deviceId = deviceId;
        entry.append(time, '  ', name);
        if (packet.retain) {
            entry.append('  (retained)');
        }
        entry.append(body);
        messages.prepend(entry);
        if (messages.childElementCount > maxMessages) {
            messages.lastElementChild.remove();
        }
    }

    function disconnect() {
        const connection = client;
        client = null;
        connection?.end(true);
        filters.clear();
        requestedFilters.clear();
        messages.replaceChildren();
        messages.dataset.emptyMessage = selectDeviceMessage;
        status.textContent = '';
    }

    function connect(username, password) {
        disconnect();
        status.textContent = 'Connecting to MQTT…';
        try {
            const connection = window.mqtt.connect(`wss://${window.location.hostname}:8884/mqtt`, {
                clientId: `dashboard-${crypto.randomUUID()}`,
                username,
                password,
                protocolVersion: 4,
                clean: true,
                reconnectPeriod: 2000,
                connectTimeout: 10000,
                resubscribe: false,
            });
            client = connection;
            connection.on('connect', () => {
                if (connection === client) {
                    requestedFilters.clear();
                    status.textContent = 'MQTT connected';
                    syncSubscriptions();
                }
            });
            connection.on('reconnect', () => {
                if (connection === client) {
                    status.textContent = 'Reconnecting to MQTT…';
                }
            });
            connection.on('offline', () => {
                if (connection === client) {
                    status.textContent = 'MQTT disconnected. Reconnecting…';
                }
            });
            connection.on('error', error => {
                if (connection === client) {
                    status.textContent = `MQTT connection error: ${error.message}`;
                }
            });
            connection.on('message', (topic, payload, packet) => {
                if (connection === client) {
                    addMessage(topic, payload, packet);
                }
            });
        } catch (error) {
            status.textContent = `MQTT console unavailable: ${error.message}`;
        }
    }

    function watchDevices(devices) {
        filters = new Set(devices.map(device => `${device}/#`));
        messages.dataset.emptyMessage = filters.size ? 'No MQTT messages received' : selectDeviceMessage;
        for (const entry of [...messages.children]) {
            if (!filters.has(`${entry.dataset.deviceId}/#`)) {
                entry.remove();
            }
        }
        syncSubscriptions();
    }

    return { connect, disconnect, watchDevices };
})();
