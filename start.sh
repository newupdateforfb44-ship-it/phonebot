#!/bin/bash
set -x

: "${TS_AUTHKEY:?TS_AUTHKEY not set}"

# 1. Tailscale in userspace mode (SOCKS5 on 1055)
tailscaled --tun=userspace-networking --socks5-server=127.0.0.1:1055 &

set +x
tailscale up --authkey="$TS_AUTHKEY" --hostname=phonebot-render \
            --accept-dns=false --timeout=60s || exit 1
set -x

# 2. adb shim: every adb call (incl. server restarts) goes through the proxy
cat > /usr/local/bin/adb <<'EOF'
#!/bin/bash
exec proxychains4 -q -f /app/proxychains.conf /usr/bin/adb "$@"
EOF
chmod +x /usr/local/bin/adb
adb start-server

# 3. Reconnect keeper — NOTE: if the phone reboots, the port usually
#    changes and TARGET must be updated manually in the Render dashboard.
if [ -n "$TARGET" ]; then
  TEL_IP="${TARGET%%:*}"; PORT_="${TARGET##*:}"
  adb connect "$TEL_IP:$PORT_" || true
  (
    while true; do sleep 120; adb connect "$TEL_IP:$PORT_" >/dev/null 2>&1; done
  ) &
fi
adb devices

# 4. Bot in the foreground (Render watches this process)
exec python -u phonebot.py
