# One image for both parts: the bot (default; Python) and the Watchlink server (/app/watchlink-server; Go).
FROM golang:1.24 AS server
WORKDIR /src
COPY server/go.mod server/go.sum ./
RUN go mod download
COPY server/ ./
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /watchlink-server .

FROM python:3.13-slim
WORKDIR /app
COPY bot.py sources.py ui.py ui.html config.example.toml ./
COPY --from=server /watchlink-server /app/watchlink-server
RUN mkdir /config && chown 65534:65534 /config
# The bot starts as root only to give /config to PUID:PGID, then runs as them (Unraid: 99:100). Started as
# another user (compose's `user:`), it just runs as that user.
ENV PUID=65534 PGID=65534
VOLUME /config
EXPOSE 8091
ENTRYPOINT ["python", "-u", "bot.py"]
