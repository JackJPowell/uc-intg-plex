FROM python:3.14-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /uvx /usr/local/bin/

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends npm \
    && npm install -g nodemon && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-install-project
RUN /opt/venv/bin/python -c "import ucapi, ucapi_framework, aiohttp, plexapi, plexwebsocket, PIL, pyee, packaging, pydantic"

COPY . .
CMD ["/opt/venv/bin/python", "-u", "intg-plex/driver.py"]
