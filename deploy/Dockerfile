# A ganymede-flow project as a container: `gmd serve` with the project's flows, webhooks and schedules.
# Copy this file, docker-compose.yml and .dockerignore into your project folder, then see docs/deployment.md.
#
#   docker build -t my-flows .
#   docker run -p 8787:8787 -v gmd-data:/data -e ANTHROPIC_API_KEY -e GANYMEDE_SERVE_TOKEN my-flows
#
# Pin the version you tested with: docker build --build-arg GMD_VERSION=1.4.0 ...
FROM python:3.13-slim

ARG GMD_VERSION=
RUN pip install --no-cache-dir "ganymede-flow-cli${GMD_VERSION:+==${GMD_VERSION}}" \
    && useradd --create-home --uid 10001 gmd \
    && mkdir /data && chown gmd /data

WORKDIR /srv/project
COPY --chown=gmd . /srv/project

# The journal is the only state: keep it on a volume so runs survive a restart and an upgrade.
# For PostgreSQL, set GANYMEDE_JOURNAL to a postgresql:// URL (and install ganymede-flow[postgres]) instead.
ENV GANYMEDE_JOURNAL=/data/journal.db \
    PYTHONUNBUFFERED=1
VOLUME /data

USER gmd
EXPOSE 8787

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/health', timeout=3)"]

# 0.0.0.0 is for the container's own network: publish the port to a reverse proxy with TLS, not to the internet.
# `docker stop` sends SIGTERM, which stops the server cleanly; runs in progress resume on the next start.
CMD ["gmd", "serve", "--host", "0.0.0.0", "--port", "8787"]
