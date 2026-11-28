FROM python:3.12-slim-bookworm
WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends chromium \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 65532 --no-create-home --shell /usr/sbin/nologin surfacelab
COPY server.py browser.py /app/
USER 65532:65532
ENV CHROME_PATH=/usr/bin/chromium
ENV CHROME_NO_SANDBOX=1
ENV TEMP=/tmp
ENV HOME=/tmp
ENV XDG_CONFIG_HOME=/tmp
ENV XDG_CACHE_HOME=/tmp
EXPOSE 8080
CMD ["python", "/app/server.py"]
