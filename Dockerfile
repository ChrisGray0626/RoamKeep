FROM python:3.12-slim-bookworm
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates ffmpeg \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY --from=ghcr.io/astral-sh/uv:0.13.0 /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
# 与 compose.example.yaml 的容器挂载目标一致。
ENV DISCOVERY_DIR=/discovery LIBRARY_DIR=/library DATA_DIR=/data
COPY roamkeep/ ./roamkeep/
ENTRYPOINT ["python", "-m", "roamkeep"]
CMD ["run"]
