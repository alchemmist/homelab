\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '2s';
SET LOCAL statement_timeout = '15s';
SET LOCAL search_path = pg_catalog;
DO $$
DECLARE
    db_name text := current_database();
    owner_id oid;
    owner_name text;
    mode text;
    target text;
    role_id oid;
    ns text;
    relation record;
BEGIN
    IF db_name IN ('app', 'postgres', 'template0', 'template1') OR pg_is_in_recovery() THEN
        RAISE EXCEPTION 'A primary application database is required';
    END IF;
    SELECT datdba, pg_get_userbyid(datdba) INTO STRICT owner_id, owner_name
        FROM pg_database WHERE datname = db_name;
    IF EXISTS (SELECT FROM pg_roles WHERE oid = owner_id AND rolsuper) THEN
        RAISE EXCEPTION 'Refusing superuser-owned database';
    END IF;
    FOREACH mode IN ARRAY ARRAY['reader', 'writer'] LOOP
        target := db_name || '_' || mode;
        IF target = 'wishlist_reader' THEN
            CONTINUE;
        END IF;
        SELECT oid INTO STRICT role_id FROM pg_roles WHERE rolname = target
            AND NOT (rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls);
        IF role_id = owner_id OR EXISTS (SELECT FROM pg_auth_members WHERE roleid = role_id OR member = role_id) THEN
            RAISE EXCEPTION 'Expected an unused group: %', target;
        END IF;
        EXECUTE format('GRANT CONNECT ON DATABASE %I TO %I', db_name, target);
        FOR ns IN
            SELECT DISTINCT n.nspname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relowner = owner_id AND c.relkind IN ('r','p','v','m','S')
            AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
            AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                            AND d.objid = c.oid AND d.deptype = 'e')
        LOOP
            EXECUTE format('GRANT USAGE ON SCHEMA %I TO %I', ns, target);
            FOR relation IN
                SELECT c.relname, c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE c.relowner = owner_id AND n.nspname = ns AND c.relkind IN ('r','p','v','m','S')
                AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                                AND d.objid = c.oid AND d.deptype = 'e')
            LOOP
                IF relation.relkind = 'S' THEN
                    IF mode = 'writer' THEN
                        EXECUTE format('GRANT USAGE ON SEQUENCE %I.%I TO %I', ns, relation.relname, target);
                    END IF;
                ELSE
                    EXECUTE format('GRANT %s ON TABLE %I.%I TO %I',
                        CASE WHEN mode = 'writer' AND relation.relkind IN ('r','p')
                             THEN 'SELECT,INSERT,UPDATE,DELETE' ELSE 'SELECT' END,
                        ns, relation.relname, target);
                END IF;
            END LOOP;
            EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA %I GRANT %s ON TABLES TO %I',
                owner_name, ns, CASE WHEN mode = 'writer' THEN 'SELECT,INSERT,UPDATE,DELETE' ELSE 'SELECT' END, target);
            IF mode = 'writer' THEN
                EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA %I GRANT USAGE ON SEQUENCES TO %I',
                    owner_name, ns, target);
            END IF;
        END LOOP;
    END LOOP;
END $$;
COMMIT;
