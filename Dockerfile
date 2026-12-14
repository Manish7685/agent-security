# Demo image of the dashboard (design milestone M13): scripted runs only, no API key, no host mounts.
FROM node:24-alpine AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/index.html web/tsconfig.json web/vite.config.ts ./
COPY web/src ./src
RUN npm run build

FROM python:3.12-slim
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy PYTHONUTF8=1
RUN pip install --no-cache-dir uv==0.13.9
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
COPY server/pyproject.toml server/uv.lock ./server/
COPY server/src ./server/src
RUN uv sync --project server --locked --no-dev
COPY --from=web /web/dist ./web/dist
RUN useradd --uid 10001 --no-create-home app && mkdir /data && chown app /data
USER app
ENV SEC_DASHBOARD_HOST=0.0.0.0 SEC_DASHBOARD_RESULTS=/data SEC_DASHBOARD_WEB=/app/web/dist
EXPOSE 8000
HEALTHCHECK --interval=10s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://localhost:8000/api/health')"]
CMD ["/app/server/.venv/bin/python", "-m", "agent_dashboard"]
