---
title: RabbitMQ
weight: 37
---

## RabbitMQ · Preview

| Tier | Queue | Replicas | Storage |
| --- | --- | --- | --- |
| `common` | `classic` | 1 | `Retain` |
| `critical` | `quorum` | 3 | `Retain` |

## `messaging-access.yaml`

```yaml
- name: invoices
  namespace: billing
  app: invoice-worker
  tier: critical
  connections: 20
  queues: 4
```

## AMQPS

- Secret: `socrat-rabbitmq-invoices`
- TLS: `RABBITMQ_HOST:5671`, `ca.crt`
- Vhost: `invoices`
- Publisher: `events` → `work`, `mandatory`, confirms
- Consumer: `work`, manual acknowledgements, idempotency
- Dead letters: `dead`
- Delivery: transactional outbox + deduplication
- Replication ≠ backup
