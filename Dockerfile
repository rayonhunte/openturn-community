FROM oven/bun:1.4.3@sha256:ec06c3b6cea04192ae6770c434f668ca41d343ad19fa6472216c7b48be39c598 AS frontend
WORKDIR /build
COPY package.json bun.lock ./
RUN bun install --frozen-lockfile --ignore-scripts
COPY web ./web
RUN bun run build
# The built script is minified: the notices of the packages inside it go into the image beside it.
RUN mkdir licenses && for name in react react-dom scheduler lucide-react; do \
      cp "node_modules/$name/LICENSE" "licenses/$name.txt" || exit 1; done

FROM python:3.12.13-slim-bookworm@sha256:4766d8b510c428e595d74b9cc5bbb2fae8e26316fffb4adc89908d79aacd58a2 AS runtime
WORKDIR /app
COPY requirements-runtime.lock.txt ./
RUN pip install --no-cache-dir --require-hashes --only-binary=:all: -r requirements-runtime.lock.txt
COPY backend ./backend
COPY languages ./languages
COPY LICENSE NOTICE THIRD_PARTY.md ./
COPY web/index.html ./web/index.html
COPY web/landing.html ./web/landing.html
COPY web/privacy.html ./web/privacy.html
COPY --from=frontend /build/dist ./dist
COPY --from=frontend /build/licenses ./licenses
RUN useradd --uid 10001 --create-home appuser
USER appuser
ENV PORT=8080 OPENTURN_HOST=0.0.0.0 OPENTURN_RUNTIME=hosted-private \
    OPENTURN_AUTH_MODE=secure OPENTURN_STORE=postgres PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
EXPOSE 8080
CMD ["python", "-m", "backend"]

FROM runtime AS operator
COPY migrations ./migrations
COPY alembic.ini ./alembic.ini
CMD ["python", "-m", "backend.retention", "status"]

# Closed-preview sandbox demo only: fictional data in SQLite, loopback bind behind a same-host tunnel.
# The public demo only; run it with host networking. The secure images above and below are unchanged.
FROM runtime AS demo
USER root
RUN mkdir /data && chown appuser:appuser /data
USER appuser
ENV OPENTURN_HOST=127.0.0.1 OPENTURN_RUNTIME=local OPENTURN_AUTH_MODE=demo \
    OPENTURN_STORE=sqlite OPENTURN_DB=/data/openturn.sqlite
VOLUME /data

# HTTPS front door of the self-hosted Compose stack: unprivileged, with its settings built in.
FROM caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0 AS proxy
RUN setcap -r /usr/bin/caddy && chown -R 10001:10001 /data /config
COPY --chmod=0644 selfhost/Caddyfile /etc/caddy/Caddyfile
USER 10001:10001

FROM runtime AS web
