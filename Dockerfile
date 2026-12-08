# The obcina-data MCP server over HTTP, as deployed on Render.
#
#   docker build -t obcina-data .
#   docker run --rm -p 8000:10000 obcina-data
#
# Then the MCP endpoint is http://localhost:8000/mcp. The image holds no secrets:
# the server needs no API key.
FROM python:3.14-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /bin/uv

WORKDIR /app
ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1

# Dependencies first, so that a code change does not reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

# The package and the dashboard files the database is built from.
COPY README.md ./
COPY obcina_agent ./obcina_agent
COPY public/data/transactions.json public/data/SR.geojson ./public/data/
COPY src/data/realEstateData.ts src/data/municipalityAccessibilityLatest.ts \
     src/data/municipalityCoordinates.ts ./src/data/
RUN uv sync --locked --no-dev \
 && .venv/bin/python -m obcina_agent.build_db \
 && .venv/bin/python -m obcina_agent.validate_db

# The server runs as an unprivileged user that cannot write to /app.
RUN useradd --uid 10001 --no-create-home app
USER app

ENV HOST=0.0.0.0 \
    PORT=10000
EXPOSE 10000
CMD [".venv/bin/python", "-m", "obcina_agent.http_server"]
