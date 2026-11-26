FROM mcr.microsoft.com/playwright/python:v1.54.0-noble
WORKDIR /app
COPY tests/e2e/requirements.txt /tmp/requirements.txt
RUN --mount=type=secret,id=proxy_ca \
    if [ -r /run/secrets/proxy_ca ]; then export PIP_CERT=/run/secrets/proxy_ca; fi; \
    pip install --no-cache-dir -r /tmp/requirements.txt
COPY tests/e2e/test_auctionlab.py /app/e2e/
CMD ["pytest", "-q", "/app/e2e"]
