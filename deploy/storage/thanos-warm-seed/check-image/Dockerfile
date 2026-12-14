FROM docker.io/library/python:3.13-alpine@sha256:6bc28f6cfba85a85d34966da658f646347947ed5b8d39bfc66360dc7c4ea19fd AS deps
WORKDIR /app
COPY deploy/storage/thanos-warm-seed/check-image/requirements.txt /app/requirements.txt
COPY wheels/ /wheels/
RUN python3 -m pip install --no-index --find-links=/wheels --no-cache-dir --disable-pip-version-check --no-deps --only-binary=:all: --require-hashes -r /app/requirements.txt && python3 -m pip check

FROM docker.io/library/python:3.13-alpine@sha256:6bc28f6cfba85a85d34966da658f646347947ed5b8d39bfc66360dc7c4ea19fd
WORKDIR /app
COPY --from=deps /usr/local/lib/python3.13/site-packages/ /usr/local/lib/python3.13/site-packages/
COPY scripts/thanos_migration/check_object.py scripts/thanos_migration/health.py scripts/thanos_migration/inventory.py scripts/thanos_migration/readback.py scripts/thanos_migration/receipt.py scripts/thanos_migration/source.py scripts/thanos_migration/stage.py /usr/local/lib/python3.13/site-packages/scripts/thanos_migration/
RUN python3 -m pip uninstall --yes pip
USER 65532:65532
ENTRYPOINT ["python3", "-I", "-B", "-m", "scripts.thanos_migration.check_object"]
