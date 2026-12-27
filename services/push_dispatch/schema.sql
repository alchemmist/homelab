CREATE TABLE push_stage (
    id uuid PRIMARY KEY,
    tenant text NOT NULL CHECK (tenant IN ('blog-updates-worker', 'wiki-openapi-worker')),
    stage text NOT NULL,
    revision text NOT NULL CHECK (revision ~ '^[0-9a-f]{40}$'),
    body text NOT NULL,
    state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','claimed','done','hold')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL,
    claimed_at timestamptz,
    finished_at timestamptz,
    result text,
    UNIQUE (tenant, stage, revision),
    CHECK ((state = 'done') = (result IS NOT NULL))
);
CREATE INDEX push_stage_pending ON push_stage (tenant, created_at, id) WHERE state = 'queued';
