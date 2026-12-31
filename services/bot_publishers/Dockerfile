FROM python:3.13-alpine@sha256:7984cf56ceaddebe4fefeb75d64000b9f45d8b77b11a09b24524da6cdc3af0c8
WORKDIR /app
COPY requirements.txt ./
RUN python -m pip install --require-hashes --only-binary=:all: --no-cache-dir -r requirements.txt
COPY contract.py ledger.py service.py ./bot_publishers/
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["python","-B","-m","bot_publishers.service"]
