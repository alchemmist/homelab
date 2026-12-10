\set ON_ERROR_STOP on
BEGIN READ ONLY;
SET LOCAL statement_timeout = '8s';
WITH recent AS MATERIALIZED (
    SELECT id, status, "startedAt" FROM execution_entity
    WHERE "workflowId" = 'J9akzlydrf9XZiID' AND mode = 'webhook'
    ORDER BY id DESC LIMIT 20
), wanted(name, suffix) AS (
    VALUES ('Claim Triage Job','claim'), ('Match Open SPI','match'),
           ('Collect Evidence','collect'), ('Analyze Incident','analyze'), ('Publish SPI','publish')
), snapshots AS (
    SELECT e.*, d."workflowData" AS wf, d.data::json AS j FROM recent e
    JOIN execution_data d ON d."executionId" = e.id
    WHERE d."workflowData"->>'activeVersionId' = :'revision'
), runs AS (
    SELECT *, j->((j->((j->0->>'resultData')::int)->>'runData')::int) AS stages FROM snapshots
)
SELECT id, status, "startedAt",
       (SELECT count(*) FROM json_array_elements(wf->'nodes') n JOIN wanted w
        ON n->>'name' = w.name AND n->>'type' = 'n8n-nodes-base.httpRequest'
        AND n->'parameters'->>'method' = 'POST'
        AND n->'parameters'->>'url' = 'http://spi-triage.automation.svc.cluster.local:8080/' || w.suffix) AS dns_nodes,
       ARRAY(SELECT w.suffix FROM wanted w WHERE EXISTS (
           SELECT 1 FROM json_array_elements_text(j->((stages->>w.name)::int)) a(ref)
           WHERE j->>((j->(a.ref::int)->>'executionStatus')::int) = 'success'
       ) ORDER BY w.suffix) AS successful_stages
FROM runs ORDER BY id DESC;
COMMIT;
