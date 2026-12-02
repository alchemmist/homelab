---
title: "MariaDB: как запросить базу данных для проекта"
weight: 36
---

Для каждого проекта запрашивайте отдельную базу на `mariadb-common`. В заявке GitOps укажите имя базы, владельца, пространство имён приложения, селектор подов, необходимые права, ожидаемый рост и требования к восстановлению. Не храните пароли в Git. Запросите отдельную учётную запись для миграций и, если нужно, личную запись с правом `SELECT` только для этой базы. Не передавайте учётную запись администратора и не выдавайте доступ ко всем базам.

Сопровождающий платформы управляет ресурсами `Database`, `User` и `Grant` в пространстве имён `mariadb` и разрешает сетевой доступ только нужным клиентским подам. Передавайте учётные данные в пространство имён приложения по закрытому каналу. Распространяйте только открытый сертификат центра сертификации. Подключайтесь к `mariadb-common-primary.mariadb.svc.cluster.local:3306`, а не к отдельному поду, и проверяйте имя узла и цепочку сертификатов. Убедитесь, что ваша база доступна, а чужая — нет. Внешняя точка подключения и членство в pgAdmin не нужны.

Основной узел подтверждает транзакции, не дожидаясь асинхронной реплики. При его потере возможна утрата уже подтверждённых транзакций; гарантированной временной границы потерь нет. Решение об аварийном повышении реплики принимает оператор. После смены ролей клиенты должны подключиться заново. Репликация и сохранённые тома не заменяют резервные копии. Не размещайте невосполнимые данные, пока не проверено независимое восстановление и не согласованы его цели.

### phpMyAdmin

The UI requires Authentik OIDC through oauth2-proxy. As with pgAdmin, owners retain access. For other users, grant or revoke UI access in Authentik under Directory → Groups → `phpmyadmin-reader` → Users. Do not grant `homelab-owner` for this purpose. Sign in again after membership changes; existing gateway sessions can remain valid for up to 30 minutes. Authentik access does not grant SQL privileges: use a personal scoped MariaDB account after sign-in. Direct HTTP port-forward login is not the supported access path. Open [phpMyAdmin](https://mariadb.socrat.alchemmist.xyz/). Anonymous requests redirect to Authentik over verified HTTPS. After signing in, use your scoped database credentials.
