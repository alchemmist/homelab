\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '2s';
SET LOCAL statement_timeout = '10s';
DO $$
BEGIN
    IF current_database() <> 'wishlist' OR NOT EXISTS (
        SELECT FROM pg_roles WHERE rolname = 'pgadmin_wishlist_reader' AND NOT rolcanlogin
    ) OR NOT pg_has_role('pgadmin_wishlist_reader', 'wishlist_reader', 'USAGE') THEN
        RAISE EXCEPTION 'Expected staged NOLOGIN role in wishlist';
    END IF;
    IF EXISTS (
        SELECT FROM pg_roles WHERE rolname IN ('pgadmin_wishlist_reader', 'wishlist_reader')
        AND (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls OR rolcanlogin)
    ) OR EXISTS (
        SELECT FROM pg_auth_members WHERE member IN ('pgadmin_wishlist_reader'::regrole, 'wishlist_reader'::regrole)
        AND (roleid <> 'wishlist_reader'::regrole OR admin_option)
    ) THEN
        RAISE EXCEPTION 'Unexpected role privileges';
    END IF;
END $$;
GRANT CONNECT ON DATABASE wishlist TO wishlist_reader;
GRANT USAGE ON SCHEMA public TO wishlist_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO wishlist_reader;
ALTER DEFAULT PRIVILEGES FOR ROLE wishlist IN SCHEMA public GRANT SELECT ON TABLES TO wishlist_reader;
DO $$
DECLARE
    reader CONSTANT text := 'pgadmin_wishlist_reader';
BEGIN
    IF has_database_privilege(reader, 'wishlist', 'CREATE,TEMP')
       OR has_schema_privilege(reader, 'public', 'CREATE')
       OR EXISTS (
           SELECT FROM pg_class WHERE relnamespace = 'public'::regnamespace
           AND relkind IN ('r','p','v','m','f') AND (
               NOT has_table_privilege(reader, oid, 'SELECT') OR
               has_any_column_privilege(reader, oid, 'INSERT,UPDATE,REFERENCES') OR
               has_table_privilege(reader, oid, 'DELETE,TRUNCATE,TRIGGER,MAINTAIN')
           )
       ) OR EXISTS (
           SELECT FROM pg_proc WHERE pronamespace = 'public'::regnamespace
           AND prosecdef AND has_function_privilege(reader, oid, 'EXECUTE')
       ) THEN
        RAISE EXCEPTION 'Unexpected effective privileges';
    END IF;
END $$;
COMMIT;
