# One image for both parts: the bot (default) and the server (entrypoint python -u server.py).
FROM python:3.13-slim
RUN pip install --no-cache-dir "psycopg[binary]==3.2.13"
WORKDIR /app
COPY bot.py server.py ui.py ui.html config.example.toml ./
RUN mkdir /config && chown 65534:65534 /config
# The bot starts as root only to give /config to PUID:PGID, then runs as them (Unraid: 99:100). Started as
# another user (compose's `user:`), it just runs as that user.
ENV PUID=65534 PGID=65534
VOLUME /config
EXPOSE 8091
ENTRYPOINT ["python", "-u", "bot.py"]
