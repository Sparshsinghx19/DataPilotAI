# DataPilot managed-execution runner image (docs/execution.md).
# Contains only the approved pandas runtime dependencies and a fixed entrypoint. Pipeline code is
# never installed here: the worker streams verified, compiler-generated files in at run time.
# Build (offline deployments: build once, then `docker save`/`docker load`):
#   docker build -t datapilot-runner:1 -f infra/runner/Dockerfile apps/api/app/execution
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN pip install "pandas==3.1.1" "numpy==2.5.5" \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin runner \
    && rm -rf /root/.cache

COPY sandbox_runner.py /opt/datapilot/runner.py

LABEL org.datapilot.runner="pandas" org.datapilot.runner-version="1"
USER 10001:10001
WORKDIR /work
ENTRYPOINT ["python", "-I", "-B", "/opt/datapilot/runner.py"]
