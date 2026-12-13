FROM python:3.12-slim

ARG INSTALL_ML=true
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 HF_HOME=/models \
    HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 DO_NOT_TRACK=1 \
    FASTMCP_CHECK_FOR_UPDATES=off OTEL_SDK_DISABLED=true

WORKDIR /app
# curl: for a site's LiteLLM login script (llm-auth/README.md); nothing in Mamba itself uses it
RUN apt-get update && apt-get install -y --no-install-recommends curl && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml ./
COPY app ./app
RUN if [ "$INSTALL_ML" = "true" ]; then \
      pip install --extra-index-url https://download.pytorch.org/whl/cpu torch torchvision && pip install --extra-index-url https://download.pytorch.org/whl/cpu -e ".[ml]"; \
    else pip install -e .; fi

COPY alembic.ini ./
COPY alembic ./alembic
COPY sample_docs ./sample_docs
COPY evals ./evals

RUN useradd -r -u 10001 mamba && mkdir -p /models /sim-data && chown -R mamba /app /models /sim-data
USER mamba
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
