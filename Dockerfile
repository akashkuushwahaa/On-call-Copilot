FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" UV_COMPILE_BYTECODE=1 PYTHONUNBUFFERED=1
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY copilot/ copilot/
RUN uv sync --frozen --no-dev
RUN useradd -r -u 10001 app
USER 10001
EXPOSE 8080
CMD ["uvicorn", "copilot.main:app", "--host", "0.0.0.0", "--port", "8080"]
