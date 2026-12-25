FROM python:3.13-alpine@sha256:7984cf56ceaddebe4fefeb75d64000b9f45d8b77b11a09b24524da6cdc3af0c8
WORKDIR /app
RUN python -m pip install --no-cache-dir 'psycopg[binary]==3.3.10' pika==1.3.2
COPY ledger.py gateway.py /app/push_dispatch/
USER 1000:1000
CMD ["python", "-B", "-m", "push_dispatch.gateway"]
