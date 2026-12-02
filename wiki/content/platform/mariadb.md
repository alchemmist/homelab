---
title: "MariaDB: requesting a project database"
weight: 36
---

Request one database per project on `mariadb-common`. In your GitOps request specify the database name, owner, application namespace and pod selector, required privileges, expected growth, and recovery requirements. Do not commit credentials. Ask for a separate migration identity and, if needed, a personal SELECT-only account limited to this database. Never share the administrator account or grant access to all databases.

The platform maintainer owns Database, User and Grant resources in `mariadb` and a narrowly scoped network rule for the client workload. Deliver credentials privately to the application namespace and distribute only the public CA. Connect to `mariadb-common-primary.mariadb.svc.cluster.local:3306` with hostname and CA verification, not to an individual pod. Verify the intended database is accessible and an unrelated database is not. No external endpoint or pgAdmin membership is required.

One primary acknowledges commits without waiting for its asynchronous replica. Losing the primary may lose acknowledged transactions; there is no fixed time bound. Emergency promotion requires an operator decision. Clients must reconnect after a role change. Replication and retained volumes are not backups. Do not onboard irreplaceable data until an independent restore has been tested and its recovery objectives agreed.

### phpMyAdmin

The `mariadb-platform` application includes phpMyAdmin. There is no public ingress. An authorized Kubernetes operator can run `kubectl -n mariadb port-forward --address 127.0.0.1 svc/phpmyadmin 8080:80` and open `http://127.0.0.1:8080`. Use your own scoped MariaDB login. The UI has no stored database password, disables root login, and verifies the primary Service's TLS certificate using the operator CA. Do not expose the port-forward on a LAN interface.
