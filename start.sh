#!/bin/bash
set -x

# 1. Start Tailscale in userspace mode
tailscaled --tun=userspace-networking --socks5-server=127.0.0.1:1055 &
sleep 3

tailscale up --authkey="$TS_AUTHKEY" --hostname=phonebot-render --accept-dns=false
for i in $(seq 1 20); do
  tailscale status >/dev/null 2>&1 && break
  sleep 3
done
tailscale status || echo "WARNING: tailscale not connected yet"

# 2. Start the adb server through the Tailscale SOCKS proxy
proxychains4 -f /app/proxychains.conf adb start-server

# 3. Background keeper: re-run 'adb connect' every 2 minutes, forever.
#    If the connection is alive, this is a harmless no-op ("already connected").
#    If it dropped (phone reboot, adbd restart), this silently restores it
#    WITHOUT needing the same port — as long as the port in TARGET is right.
if [ -n "$TARGET" ]; then
  TEL_IP="${TARGET%%:*}"
  PORT_="${TARGET##*:}"
  proxychains4 -f /app/proxychains.conf adb connect "$TEL_IP:$PORT_" || true
  (
    while true; do
      sleep 120
      proxychains4 -f /app/proxychains.conf adb connect "$TEL_IP:$PORT_" >/dev/null 2>&1
    done
  ) &
fi
adb devices

# 4. Run the bot (foreground — Render watches this process)
exec python -u phonebot.py
