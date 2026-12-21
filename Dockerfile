# One image for every part of the app: the MCP server, the planning run (CronJob) and the chef's commands.
# What runs is decided by the command in the Kubernetes manifest, not by the image.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1

# dependencies first: this layer is cached until pyproject.toml / uv.lock change
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project

COPY restaurant ./restaurant
COPY docs ./docs
COPY scripts ./scripts

# no root, and a writable place for the embedding cache
RUN useradd --uid 10001 --create-home app && mkdir -p data && chown app data
USER app
ENV PATH="/app/.venv/bin:$PATH"

EXPOSE 8010
# default = the MCP server over HTTP; the CronJob and the Jobs override the command
CMD ["python", "-m", "restaurant.mcp_server", "--http"]
