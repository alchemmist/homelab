BEGIN;
CREATE SCHEMA monori_clock;
REVOKE ALL ON SCHEMA monori_clock FROM PUBLIC;
CREATE TABLE monori_clock.claim (
    generation integer PRIMARY KEY CHECK (generation > 0),
    claimed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    reviewed_at timestamptz,
    sha text NOT NULL CHECK (sha ~ '^[0-9a-f]{40}$'),
    last_run_number integer NOT NULL CHECK (last_run_number >= 0),
    run_id bigint NOT NULL,
    attempt smallint NOT NULL,
    job_id bigint NOT NULL,
    CHECK ((attempt = 0 AND run_id = 0 AND job_id = 0) OR
           (attempt IN (1, 2) AND run_id > 0 AND job_id > 0))
);
CREATE UNIQUE INDEX one_release_per_sha ON monori_clock.claim (sha) WHERE attempt = 0;
CREATE UNIQUE INDEX one_retry_per_attempt ON monori_clock.claim (run_id, attempt) WHERE attempt > 0;
GRANT USAGE ON SCHEMA monori_clock TO monori_clock_writer;
GRANT SELECT, INSERT (generation, sha, last_run_number, run_id, attempt, job_id)
    ON monori_clock.claim TO monori_clock_writer;
COMMIT;
