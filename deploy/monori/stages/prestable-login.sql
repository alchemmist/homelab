BEGIN;
SET LOCAL lock_timeout = '2s';
SET LOCAL statement_timeout = '10s';
SET LOCAL ROLE monori_owner;
DO $$
BEGIN
    IF current_database() <> 'monori'
       OR has_column_privilege('monori_prestable', 'public.users', 'is_admin', 'UPDATE')
       OR has_schema_privilege('monori_prestable', 'public', 'CREATE') THEN
        RAISE EXCEPTION 'Unexpected Prestable boundary';
    END IF;
END $$;
CREATE SCHEMA monori_prestable AUTHORIZATION monori_owner;
REVOKE ALL ON SCHEMA monori_prestable FROM PUBLIC;
GRANT USAGE ON SCHEMA monori_prestable TO monori_prestable;
GRANT UPDATE (last_login) ON public.users TO monori_prestable;
CREATE VIEW monori_prestable.users WITH (security_invoker = true) AS
SELECT * FROM public.users;
CREATE FUNCTION monori_prestable.login_stamp() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $$
BEGIN
    UPDATE public.users SET last_login = NEW.last_login WHERE id = OLD.id;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    OLD.last_login := NEW.last_login;
    RETURN OLD;
END $$;
REVOKE ALL ON FUNCTION monori_prestable.login_stamp() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION monori_prestable.login_stamp() TO monori_prestable;
CREATE TRIGGER login_stamp INSTEAD OF UPDATE ON monori_prestable.users
FOR EACH ROW EXECUTE FUNCTION monori_prestable.login_stamp();
GRANT SELECT, UPDATE (is_admin, last_login) ON monori_prestable.users TO monori_prestable;
RESET ROLE;
SET LOCAL ROLE monori_prestable;
DO $$
BEGIN
    IF 'users'::regclass <> 'monori_prestable.users'::regclass
       OR has_schema_privilege(current_user, 'monori_prestable', 'CREATE')
       OR has_column_privilege(current_user, 'public.users', 'is_admin', 'UPDATE') THEN
        RAISE EXCEPTION 'Unsafe Prestable projection';
    END IF;
END $$;
UPDATE users SET is_admin = 1, last_login = NULL WHERE false;
COMMIT;
