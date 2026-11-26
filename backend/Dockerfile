FROM python:3.12.11-slim-bookworm AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/app/backend:/app
WORKDIR /app
COPY backend/requirements.txt /tmp/requirements.txt
RUN --mount=type=secret,id=proxy_ca \
    if [ -r /run/secrets/proxy_ca ]; then export PIP_CERT=/run/secrets/proxy_ca; fi; \
    pip install --no-cache-dir -r /tmp/requirements.txt
COPY backend/app /app/backend/app
COPY database /app/database
RUN mkdir -p /app/results/processed
EXPOSE 8000

FROM base AS test
COPY backend/requirements-test.txt /tmp/requirements-test.txt
RUN --mount=type=secret,id=proxy_ca \
    if [ -r /run/secrets/proxy_ca ]; then export PIP_CERT=/run/secrets/proxy_ca; fi; \
    pip install --no-cache-dir -r /tmp/requirements-test.txt
COPY tests /app/tests
COPY benchmarks /app/benchmarks
CMD ["pytest", "-q", "tests/unit", "tests/integration", "tests/concurrency", "tests/reliability"]

FROM base AS runtime
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
