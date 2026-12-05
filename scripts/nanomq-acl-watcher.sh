#!/bin/sh
set -eu

acl_mode=${NANOMQ_ACL_MODE:-static}
acl_file=${NANOMQ_ACL_FILE:-/etc/nanomq/acl/nanomq_acl.conf}

acl_revision() {
    cksum "$acl_file" 2>/dev/null || true
}

watch_acl() {
    last_revision=$(acl_revision)
    while true; do
        sleep 1
        current_revision=$(acl_revision)
        if [ "$current_revision" != "$last_revision" ] && [ -n "$current_revision" ]; then
            if nanomq reload --conf "$configuration_file"; then
                echo "NanoMQ ACL reloaded"
                last_revision=$current_revision
            fi
        fi
    done
}

case "$acl_mode" in
    static)
        configuration_file=/etc/nanomq/configs/static.conf
        watch_acl &
        ;;
    http)
        configuration_file=/etc/nanomq/configs/http.conf
        ;;
    *)
        echo "Invalid NANOMQ_ACL_MODE: $acl_mode" >&2
        exit 2
        ;;
esac

exec nanomq start --conf "$configuration_file"