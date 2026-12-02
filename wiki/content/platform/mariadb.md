---
title: "MariaDB: как запросить базу данных для проекта"
weight: 36
---

Для каждого проекта запрашивайте отдельную базу на `mariadb-common`. В заявке GitOps укажите имя базы, владельца, пространство имён приложения, селектор подов, необходимые права, ожидаемый рост и требования к восстановлению. Не храните пароли в Git. Запросите отдельную учётную запись для миграций и, если нужно, личную запись с правом `SELECT` только для этой базы. Не передавайте учётную запись администратора и не выдавайте доступ ко всем базам.

Сопровождающий платформы управляет ресурсами `Database`, `User` и `Grant` в пространстве имён `mariadb` и разрешает сетевой доступ только нужным клиентским подам. Передавайте учётные данные в пространство имён приложения по закрытому каналу. Распространяйте только открытый сертификат центра сертификации. Подключайтесь к `mariadb-common-primary.mariadb.svc.cluster.local:3306`, а не к отдельному поду, и проверяйте имя узла и цепочку сертификатов. Убедитесь, что ваша база доступна, а чужая — нет. Внешняя точка подключения и членство в pgAdmin не нужны.

Основной узел подтверждает транзакции, не дожидаясь асинхронной реплики. При его потере возможна утрата уже подтверждённых транзакций; гарантированной временной границы потерь нет. Решение об аварийном повышении реплики принимает оператор. После смены ролей клиенты должны подключиться заново. Репликация и сохранённые тома не заменяют резервные копии. Не размещайте невосполнимые данные, пока не проверено независимое восстановление и не согласованы его цели.

### phpMyAdmin

Open [phpMyAdmin](https://mariadb.socrat.alchemmist.xyz/) and sign in with Authentik. No separate SQL password is entered. The gateway admits `homelab-owner` and `phpmyadmin-reader`; Apache listens only on loopback. The UI maps the verified subject to a personal MariaDB account. An unmapped identity is refused, including owners. To onboard a reader, provision a distinct account and password Secret, add its subject mapping and grant only the approved database privileges. Group membership alone grants no SQL privileges.
