FROM docker:28.5.2-cli AS docker_tools
FROM python:3.12.11-slim-bookworm
COPY --from=docker_tools /usr/local/bin/docker /usr/local/bin/docker
COPY --from=docker_tools /usr/local/libexec/docker/cli-plugins/docker-compose /usr/local/libexec/docker/cli-plugins/docker-compose
WORKDIR /workspace/database_project
COPY benchmarks/requirements.lock /tmp/benchmark-requirements.txt
RUN --mount=type=secret,id=proxy_ca if [ -r /run/secrets/proxy_ca ]; then export PIP_CERT=/run/secrets/proxy_ca; fi; pip install --no-cache-dir --require-hashes -r /tmp/benchmark-requirements.txt
COPY . .
ENV PYTHONUNBUFFERED=1 MPLBACKEND=Agg
