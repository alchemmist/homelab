BEGIN READ ONLY;
SET LOCAL statement_timeout = '5s';
WITH recent AS (
    SELECT "workflowId", mode, status, "createdAt", "stoppedAt", id
    FROM execution_entity
    WHERE "createdAt" >= now() - interval '30 minutes'
      AND "deletedAt" IS NULL AND mode <> 'manual'
)
SELECT w.name, r.mode,
       count(*) FILTER (WHERE r.status = 'success') AS successes,
       count(*) FILTER (WHERE r.status IN ('error', 'crashed')) AS failures,
       max(r."stoppedAt") FILTER (WHERE r.status = 'success') AS last_success,
       (array_agg(r.status ORDER BY r."createdAt" DESC, r.id DESC))[1] AS latest_status
FROM workflow_entity w
LEFT JOIN recent r ON w.id = r."workflowId"
WHERE w.active
GROUP BY w.id, w.name, r.mode
ORDER BY failures DESC, w.name;
ROLLBACK;
