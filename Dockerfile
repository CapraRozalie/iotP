# Waste station collector: Golemio -> XML + ThingsBoard
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Run as a non-root user. UID/GID default to 1000 (the usual first desktop user) so the
# bind-mounted ./waste_station_data stays writable; override with --build-arg if needed.
ARG UID=1000
ARG GID=1000
# An existing group with that GID (e.g. 20 on macOS hosts) is reused.
RUN (getent group "${GID}" >/dev/null || groupadd --gid "${GID}" app) \
    && useradd --uid "${UID}" --gid "${GID}" --no-create-home --shell /usr/sbin/nologin app

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install . \
    && rm -rf src \
    && mkdir -p /app/waste_station_data \
    && chown app:"${GID}" /app/waste_station_data

USER app

# Exec form: python is PID 1 and receives SIGTERM directly for a clean shutdown.
CMD ["python", "-m", "iot_project.main"]
