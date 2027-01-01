BEGIN;
SET LOCAL lock_timeout = '2s';
SET LOCAL statement_timeout = '5s';
DO $$
BEGIN
  IF current_database() <> 'socrat' OR NOT EXISTS (
    SELECT FROM pg_catalog.pg_class
    WHERE oid = 'public.amqp_principal'::regclass AND relowner = current_user::regrole
  ) THEN
    RAISE EXCEPTION 'Expected socrat database and amqp_principal owner';
  END IF;
END
$$;
CREATE OR REPLACE VIEW public.socrat_amqp_grant_expiry_v1 WITH (security_barrier = true) AS
WITH lanes(channel) AS (
  VALUES ('bot-alerts'), ('bot-failures'), ('bot-spi'), ('bot-wishlist'), ('bot-releases')
)
SELECT lanes.channel,
       CASE WHEN p.expires > 0 AND p.expires < 'Infinity'::double precision
            THEN p.expires ELSE 0 END AS expires_seconds
FROM lanes LEFT JOIN public.amqp_principal AS p USING (channel);
REVOKE ALL ON public.socrat_amqp_grant_expiry_v1 FROM PUBLIC;
GRANT CONNECT ON DATABASE socrat TO cnpg_metrics_exporter;
GRANT USAGE ON SCHEMA public TO cnpg_metrics_exporter;
GRANT SELECT ON public.socrat_amqp_grant_expiry_v1 TO cnpg_metrics_exporter;
COMMIT;
