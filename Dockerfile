# syntax=docker/dockerfile:1
FROM python:3.12-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /src
COPY pyproject.toml README.md ./
COPY src ./src
ARG EXTRAS=""
RUN python -m venv /venv && /venv/bin/pip install ".${EXTRAS}"

FROM python:3.12-slim
ENV PATH=/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    FORWARDED_ALLOW_IPS=127.0.0.1
RUN useradd --system --uid 10001 app
WORKDIR /app
COPY --from=build /venv /venv
COPY alembic.ini ./
COPY migrations ./migrations
COPY scripts ./scripts
USER app
EXPOSE 8000
# Most free PaaS tiers inject $PORT; default to 8000 locally.
CMD ["sh", "-c", "alembic upgrade head && pgext-catalog seed --if-empty && exec uvicorn pgext_catalog.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers"]
