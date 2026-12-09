# 同一份静态构建交给 HTTPS 入口和后端的发布清单。
FROM node:24.22.2-bookworm-slim AS frontend
WORKDIR /src/frontend
COPY frontend/package*.json frontend/.npmrc ./
RUN npm install --global npm@11.19.1 && npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim-bookworm AS package
ENV PYTHONDONTWRITEBYTECODE=1
WORKDIR /src
COPY deploy/ deploy/
COPY backend/ backend/
COPY docs/ docs/
COPY frontend/package*.json frontend/
COPY --from=frontend /src/frontend/dist frontend/dist
RUN python -c "from pathlib import Path; from deploy.release import package; package(Path.cwd(), Path('/opt/mboss'))"

FROM python:3.13-slim-bookworm AS api
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DJANGO_SETTINGS_MODULE=config.settings.prod
WORKDIR /opt/mboss
COPY --from=package /opt/mboss/ ./
RUN pip install --no-cache-dir --only-binary=:all: --require-hashes -r backend/requirements.lock.txt \
    && useradd --system --uid 10001 --no-create-home mboss \
    && mkdir -p /var/lib/mboss/logs && chown -R mboss:mboss /var/lib/mboss
USER mboss
CMD ["python", "-B", "deploy/serve.py"]

FROM caddy:2-alpine AS web
COPY --from=frontend /src/frontend/dist/ /srv/mboss/
COPY deploy/Caddyfile /etc/caddy/Caddyfile
