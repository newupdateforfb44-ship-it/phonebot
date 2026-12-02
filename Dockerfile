FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
      adb curl ca-certificates proxychains4 \
    && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL https://pkgs.tailscale.com/stable/debian/bookworm.noarmor.gpg \
      -o /usr/share/keyrings/tailscale-archive-keyring.gpg \
 && curl -fsSL https://pkgs.tailscale.com/stable/debian/bookworm.tailscale-keyring.list \
      -o /etc/apt/sources.list.d/tailscale.list \
 && apt-get update && apt-get install -y --no-install-recommends tailscale \
 && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir pyTelegramBotAPI

COPY phonebot.py /app/phonebot.py
COPY start.sh /app/start.sh
COPY proxychains.conf /app/proxychains.conf
RUN chmod +x /app/start.sh

WORKDIR /app
EXPOSE 8080
CMD ["/app/start.sh"]
