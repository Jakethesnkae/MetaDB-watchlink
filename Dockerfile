# One image for both parts: the bot (default) and the server (entrypoint python -u server.py).
FROM python:3.13-slim
RUN pip install --no-cache-dir "psycopg[binary]==3.2.13"
WORKDIR /app
COPY bot.py server.py ui.py ui.html config.example.toml ./
RUN mkdir /config && chown 65534:65534 /config
USER 65534
VOLUME /config
EXPOSE 8091
ENTRYPOINT ["python", "-u", "bot.py"]
