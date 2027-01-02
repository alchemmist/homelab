BEGIN;
SET LOCAL lock_timeout = '2s';
SET LOCAL statement_timeout = '5s';
DO $$
BEGIN
  IF current_database() <> 'socrat' OR pg_is_in_recovery() OR NOT EXISTS (
    SELECT FROM pg_catalog.pg_class
    WHERE oid = 'public.amqp_principal'::regclass AND relowner = current_user::regrole
  ) OR NOT EXISTS (SELECT FROM public.alembic_version WHERE version_num = '0032_broker') THEN
    RAISE EXCEPTION 'Expected the Socrat Bot primary, current migration and table owner';
  END IF;
END
$$;
INSERT INTO public.amqp_principal(channel, scopes, expires)
VALUES ('bot-alerts', 'messages:send messages:advanced', extract(epoch FROM now() + interval '30 days')),
       ('bot-failures', 'messages:send messages:advanced', extract(epoch FROM now() + interval '30 days'))
ON CONFLICT DO NOTHING;
COMMIT;
