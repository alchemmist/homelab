FROM python:3.13-alpine@sha256:7984cf56ceaddebe4fefeb75d64000b9f45d8b77b11a09b24524da6cdc3af0c8 AS base
RUN apk add --no-cache \
    'busybox>=1.37.0-r35' 'busybox-binsh>=1.37.0-r35' 'ssl_client>=1.37.0-r35' \
    'libcrypto3>=3.5.10-r0' 'libssl3>=3.5.10-r0' 'sqlite-libs>=3.54.1-r2' 'zlib>=1.4-r0'

FROM base AS assets
COPY build/ /build/
RUN python /build/fetch_assets.py /downloads

FROM base AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 RAYON_NUM_THREADS=1 PYTHONPATH=/app
COPY --from=assets /downloads/ /opt/spi-tokenizer/
COPY build/LICENSE-2.0.txt /opt/spi-tokenizer/LICENSE-2.0.txt
COPY build/MODEL-README.md /opt/spi-tokenizer/README.md
COPY build/legal/ /opt/spi-tokenizer/legal/
RUN python -m pip install --no-cache-dir --no-index --no-deps /opt/spi-tokenizer/*.whl && rm /opt/spi-tokenizer/*.whl
COPY build/library_manifest.py /tmp/library_manifest.py
RUN python /tmp/library_manifest.py && rm /tmp/library_manifest.py
RUN python -m pip install --no-cache-dir "psycopg[binary]==3.2.13" pika==1.3.2
COPY backend/ /app/
COPY frontend/ /ui/
RUN mkdir -p /app/spi && ln -s ../github_broker.py /app/spi/github_broker.py \
 && chmod 0555 /app /app/spi /ui /opt/spi-tokenizer \
 && chmod 0444 /app/*.py /ui/* /opt/spi-tokenizer/*.json /opt/spi-tokenizer/*.jinja
USER 10001:10001
RUN python -c 'from local_token_counter import LocalCounter; LocalCounter(); import bot_transport; import jwt; from cryptography.hazmat.primitives.asymmetric import rsa'
WORKDIR /app
EXPOSE 8080
CMD ["python", "-B", "/app/service.py"]

# Node is an offline contract-test dependency, never part of the release image.
FROM runtime AS test
USER 0
RUN apk add --no-cache nodejs=24.24.0-r0
COPY backend/ /workspace/backend/
COPY frontend/ /workspace/frontend/
COPY integrations/ /workspace/integrations/
COPY tests/ /workspace/tests/
RUN python -m pip install --no-cache-dir pytest==9.0.3
COPY scripts/test_all.py /workspace/scripts/test_all.py
COPY scripts/harbor_ci_auth.py /workspace/scripts/harbor_ci_auth.py
RUN chmod -R a+rX /workspace
USER 10001:10001
WORKDIR /workspace
CMD ["python", "-B", "scripts/test_all.py"]

FROM runtime AS release
USER 0
RUN python -m pip uninstall --yes pip
USER 10001:10001
