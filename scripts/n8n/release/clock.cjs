const { randomUUID } = require("node:crypto");

const read = `SELECT generation, sha, last_run_number, run_id::text, attempt, reviewed_at IS NOT NULL AS reviewed
FROM monori_clock.claim
UNION ALL SELECT 0, NULL, 0, '0', 0, false
ORDER BY generation DESC LIMIT 1`;
const reserve = `WITH won AS (
  INSERT INTO monori_clock.claim (generation, sha, last_run_number, run_id, attempt, job_id)
  VALUES ($1::integer + 1, $2, $3, $4, $5, $6)
  ON CONFLICT DO NOTHING RETURNING 1
) SELECT EXISTS (SELECT FROM won) AS acquired`;

function clock({ github, ledger }) {
  for (const ref of [github, ledger]) {
    if (
      !ref ||
      Object.keys(ref).sort().join() !== "id,name" ||
      ![ref.id, ref.name].every((v) => typeof v === "string" && v.trim())
    )
      throw new Error("Expected GitHub and ledger credential references only");
  }
  const nodes = [],
    connections = {};
  const step = (
    x,
    y,
    name,
    type,
    typeVersion,
    parameters,
    targets,
    extra = {},
  ) => {
    nodes.push({
      id: randomUUID(),
      position: [240 * x, 200 * y],
      name,
      type: `n8n-nodes-base.${type}`,
      typeVersion,
      parameters,
      ...extra,
    });
    if (targets.length)
      connections[name] = {
        main: targets.map((node) =>
          node ? [{ node, type: "main", index: 0 }] : [],
        ),
      };
  };
  const expr = (text) => `={{ ${text} }}`;
  const first = (name) => `$('${name}').first().json`;
  const gate = (x, y, name, test, yes, no) =>
    step(
      x,
      y,
      name,
      "if",
      2.2,
      {
        conditions: {
          options: {
            caseSensitive: true,
            typeValidation: "strict",
            version: 2,
          },
          conditions: [
            {
              id: randomUUID(),
              leftValue: expr(test),
              rightValue: "",
              operator: {
                type: "boolean",
                operation: "true",
                singleValue: true,
              },
            },
          ],
          combinator: "and",
        },
        options: {},
      },
      [yes, no],
    );
  const set = (x, y, name, value, next) =>
    step(
      x,
      y,
      name,
      "set",
      3.4,
      {
        mode: "raw",
        jsonOutput: expr(value),
        options: {},
      },
      [next],
    );
  const db = (x, y, name, query, args, next) =>
    step(
      x,
      y,
      name,
      "postgres",
      2.6,
      {
        operation: "executeQuery",
        query,
        options: { queryReplacement: expr(`[${args}]`) },
      },
      [next],
      { credentials: { postgres: ledger }, retryOnFail: false },
    );
  const api = (
    x,
    y,
    name,
    path,
    next,
    { post = false, body, pagination } = {},
  ) => {
    const base = "https://api.github.com/repos/alchemmist/monori/";
    step(
      x,
      y,
      name,
      "httpRequest",
      4.2,
      {
        method: post ? "POST" : "GET",
        url: (path.includes("{{") ? "=" : "") + base + path,
        authentication: "genericCredentialType",
        genericAuthType: "httpHeaderAuth",
        sendHeaders: true,
        headerParameters: {
          parameters: [
            { name: "Accept", value: "application/vnd.github+json" },
            { name: "X-GitHub-Api-Version", value: "2022-11-28" },
          ],
        },
        ...(body && {
          sendBody: true,
          contentType: "json",
          specifyBody: "json",
          jsonBody: expr(body),
        }),
        options: {
          timeout: 15000,
          redirect: { redirect: { followRedirects: false } },
          response: {
            response: {
              responseFormat: post ? "text" : "json",
              fullResponse: post,
            },
          },
          ...(pagination && { pagination: { pagination } }),
        },
      },
      next ? [next] : [],
      { credentials: { httpHeaderAuth: github }, retryOnFail: false },
    );
  };
  const aggregate = (x, y, name, next) =>
    step(
      x,
      y,
      name,
      "aggregate",
      1,
      {
        aggregate: "aggregateAllItemData",
        destinationFieldName: "pages",
        options: {},
      },
      [next],
    );
  const workflow = "actions/workflows/github-release.yml";
  const runs = `${workflow}/runs?per_page=100`;
  const previous = first("Read last claim");
  const snapshot = first("List Release runs");
  const latest = `${snapshot}.workflow_runs[0]`;
  const sha = `${first("Read main")}.commit.sha`;
  const validSha = (v) =>
    `typeof ${v} === 'string' && /^[0-9a-f]{40}$/.test(${v})`;
  const positive = (v) => `Number.isSafeInteger(${v}) && ${v} > 0`;
  const page = `Number.isSafeInteger($json.total_count) && $json.total_count >= 0 &&
    Array.isArray($json.workflow_runs) && $json.workflow_runs.length === Math.min(100,$json.total_count)`;

  step(
    0,
    0,
    "Every five minutes",
    "scheduleTrigger",
    1.2,
    {
      rule: { interval: [{ field: "minutes", minutesInterval: 5 }] },
    },
    ["Read last claim"],
  );
  db(1, 0, "Read last claim", read, "", "List Release runs");
  api(2, 0, "List Release runs", runs, "All releases terminal?");
  gate(
    3,
    0,
    "All releases terminal?",
    `${page} && $json.workflow_runs.every(r =>
    r.status === 'completed' && ${positive("r.id")} && ${positive("r.run_number")} &&
    ${positive("r.run_attempt")} && ${validSha("r.head_sha")})`,
    "Last claim visible?",
  );
  gate(
    4,
    0,
    "Last claim visible?",
    `${previous}.generation === 0 || ${previous}.reviewed === true || $json.workflow_runs.some(r =>
    ${previous}.attempt === 0 ?
      r.run_number > ${previous}.last_run_number && r.event === 'workflow_dispatch' &&
      r.head_branch === 'main' && r.display_title === 'Release ' + ${previous}.sha :
      String(r.id) === String(${previous}.run_id) && r.run_attempt > ${previous}.attempt)`,
    "More than one page?",
  );
  gate(
    5,
    0,
    "More than one page?",
    "$json.total_count > 100",
    "Active statuses",
    "Read main",
  );
  set(
    6,
    -1,
    "Active statuses",
    "{status:['requested','pending','queued','waiting','in_progress']}",
    "One per status",
  );
  step(
    7,
    -1,
    "One per status",
    "splitOut",
    1,
    { fieldToSplitOut: "status", options: {} },
    ["Find older active runs"],
  );
  api(
    8,
    -1,
    "Find older active runs",
    `${workflow}/runs?per_page=1&status={{ $json.status }}`,
    "Collect counts",
  );
  aggregate(9, -1, "Collect counts", "All counts zero?");
  gate(
    10,
    -1,
    "All counts zero?",
    "$json.pages.length === 5 && $json.pages.every(p => p.total_count === 0 && p.workflow_runs.length === 0)",
    "Read main",
  );
  api(11, 0, "Read main", "branches/main", "Protected main?");
  gate(
    12,
    0,
    "Protected main?",
    `$json.name === 'main' && $json.protected === true && ${validSha("$json.commit.sha")}`,
    "Inspect latest failure?",
  );
  gate(
    13,
    0,
    "Inspect latest failure?",
    `${snapshot}.total_count > 0 && ${latest}.event === 'workflow_dispatch' &&
    ${latest}.head_branch === 'main' && ${latest}.head_repository.full_name === 'alchemmist/monori' &&
    ${latest}.display_title === 'Release ' + ${latest}.head_sha && ${latest}.head_sha === ${sha} &&
    ${latest}.conclusion === 'failure' && ${latest}.run_attempt < 3`,
    "Read all attempts",
    "Find SHA history",
  );
  api(
    14,
    -1,
    "Read all attempts",
    `actions/runs/{{ ${latest}.id }}/jobs?filter=all&per_page=100`,
    "Collect job pages",
    {
      pagination: {
        paginationMode: "updateAParameterInEachRequest",
        parameters: {
          parameters: [
            { type: "qs", name: "page", value: expr("$pageCount + 1") },
          ],
        },
        paginationCompleteWhen: "other",
        completeExpression: expr(
          "($pageCount + 1) * 100 >= $response.body.total_count",
        ),
        limitPagesFetched: true,
        maxRequests: 10,
      },
    },
  );
  aggregate(15, -1, "Collect job pages", "Complete job list?");
  const jobs = "$json.pages.flatMap(p => p.jobs)";
  gate(
    16,
    -1,
    "Complete job list?",
    `$json.pages.every(p => p.total_count === $json.pages[0].total_count && Array.isArray(p.jobs)) &&
    ${jobs}.length === $json.pages[0].total_count && ${jobs}.length > 0 &&
    ${jobs}.every(j => j.run_id === ${latest}.id && j.status === 'completed' && ${positive("j.id")} &&
    ${positive("j.run_attempt")} && j.run_attempt <= ${latest}.run_attempt) &&
    ${jobs}.map(j => j.id).every((id,i,ids) => ids.indexOf(id) === i)`,
    "No deployment started?",
  );
  gate(
    17,
    -1,
    "No deployment started?",
    `${jobs}.every(j => !j.name.startsWith('dev / ') && !j.name.startsWith('downstream / ') &&
    (!['dev','downstream','production-maintenance'].includes(j.name) || j.conclusion === 'skipped'))`,
    "Only publish failed?",
  );
  const publications = `${jobs}.filter(j => j.name === 'publish')`;
  gate(
    18,
    -1,
    "Only publish failed?",
    `[1,2].slice(0,${latest}.run_attempt).every(a => ${publications}.filter(j => j.run_attempt === a).length === 1) &&
    ${jobs}.every(j => j.name === 'publish' ? j.conclusion === 'failure' : ['success','skipped'].includes(j.conclusion)) &&
    ['Admission: admitted','qg-verified','candidate'].every(name => ${jobs}.some(j => j.run_attempt === 1 && j.name === name && j.conclusion === 'success'))`,
    "Transient registry failure?",
  );
  gate(
    19,
    -1,
    "Transient registry failure?",
    `${publications}.every(j => j.steps.some(s => s.name === 'Transient registry failure' && s.conclusion === 'failure'))`,
    "Retry intent",
  );
  const publish = `${publications}.find(j => j.run_attempt === ${latest}.run_attempt)`;
  set(
    20,
    -1,
    "Retry intent",
    `{sha:${latest}.head_sha,run:${latest}.id,attempt:${latest}.run_attempt,job:${publish}.id}`,
    "Proposed action",
  );
  api(
    18,
    1,
    "Find SHA history",
    `${runs}&head_sha={{ ${sha} }}`,
    "Never attempted?",
  );
  gate(
    19,
    1,
    "Never attempted?",
    `${page} && $json.total_count <= 100 && $json.workflow_runs.every(r => r.head_sha === ${sha}) &&
    $json.workflow_runs.concat(${snapshot}.workflow_runs.filter(r => r.head_sha === ${sha})).every(r =>
    r.status === 'completed' && r.conclusion === 'failure' && r.event === 'workflow_dispatch' && r.head_branch === 'main' &&
    /^Release [0-9a-f]{40}$/.test(r.display_title) && r.display_title !== 'Release ' + ${sha})`,
    "Dispatch intent",
  );
  set(
    20,
    1,
    "Dispatch intent",
    `{sha:${sha},run:0,attempt:0,job:0}`,
    "Proposed action",
  );
  step(21, 0, "Proposed action", "noOp", 1, {}, ["Recheck main"]);
  api(22, 0, "Recheck main", "branches/main", "Main unchanged?");
  gate(
    23,
    0,
    "Main unchanged?",
    `$json.name === 'main' && $json.protected === true && $json.commit.sha === ${sha}`,
    "Recheck releases",
  );
  const intent = first("Proposed action");
  api(24, 0, "Recheck releases", runs, "Snapshot unchanged?");
  const identity = (runs) =>
    `JSON.stringify(${runs}.workflow_runs.map(r => [r.id,r.status,r.run_attempt,r.conclusion]))`;
  gate(
    25,
    0,
    "Snapshot unchanged?",
    `$json.total_count === ${snapshot}.total_count && ${identity("$json")} === ${identity(snapshot)}`,
    "Reserve once",
  );
  db(
    26,
    0,
    "Reserve once",
    reserve,
    `${previous}.generation,${intent}.sha,${snapshot}.workflow_runs[0]?.run_number ?? 0,${intent}.run,${intent}.attempt,${intent}.job`,
    "Won reservation?",
  );
  gate(27, 0, "Won reservation?", "$json.acquired === true", "Retry publish?");
  gate(
    28,
    0,
    "Retry publish?",
    `${intent}.attempt > 0`,
    "Rerun publish and dependents",
    "Dispatch protected main",
  );
  api(
    29,
    -1,
    "Rerun publish and dependents",
    `actions/jobs/{{ ${intent}.job }}/rerun`,
    null,
    { post: true },
  );
  api(29, 1, "Dispatch protected main", `${workflow}/dispatches`, null, {
    post: true,
    body: `{ref:'main',inputs:{operation:'release',bump:'patch',main_sha:${intent}.sha}}`,
  });
  return {
    name: "Monori Release Clock",
    nodes,
    connections,
    settings: {
      executionOrder: "v1",
      executionTimeout: 240,
      saveDataSuccessExecution: "none",
      saveDataErrorExecution: "none",
      saveExecutionProgress: false,
      saveManualExecutions: false,
    },
  };
}
module.exports = { clock };
if (require.main === module) {
  const input = require("node:fs").readFileSync(0, "utf8");
  process.stdout.write(JSON.stringify(clock(JSON.parse(input))));
}
