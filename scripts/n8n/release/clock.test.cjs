const { test } = require("node:test");
const assert = require("node:assert/strict");
const { clock } = require("./clock.cjs");

const config = {
  github: { id: "gh-ref", name: "GitHub" },
  table: "clockTable",
};
const flow = clock(config);
const nodes = new Map(flow.nodes.map((n) => [n.name, n]));
const base = "https://api.github.com/repos/alchemmist/monori/";
const workflow = "actions/workflows/github-release.yml";
const release = (sha) => ({
  path: `${workflow}/dispatches`,
  body: {
    ref: "main",
    inputs: { main_sha: sha, bump: "patch" },
  },
});
const A = "a".repeat(40),
  B = "b".repeat(40),
  C = "c".repeat(40);
function run(head_sha = A, extra = {}) {
  return {
    id: 120,
    run_number: 10,
    run_attempt: 1,
    event: "workflow_dispatch",
    display_title: `Release ${head_sha}`,
    head_branch: "main",
    head_repository: { full_name: "alchemmist/monori" },
    head_sha,
    status: "completed",
    conclusion: "success",
    ...extra,
  };
}
function job(id, name, options = {}) {
  return {
    id,
    run_id: 120,
    name,
    status: "completed",
    run_attempt: 1,
    conclusion: "success",
    steps: [],
    ...options,
  };
}
function failure(extra = {}) {
  return {
    runs: [run(A, { conclusion: "failure" })],
    jobs: [
      job(1, "Admission: admitted"),
      job(2, "qg-verified"),
      job(3, "candidate"),
      job(4, "publish", {
        conclusion: "failure",
        steps: [{ name: "Transient registry failure", conclusion: "failure" }],
      }),
      job(5, "dev", { conclusion: "skipped" }),
    ],
    ...extra,
  };
}
function tick(state = {}) {
  const { runs = [], jobs = [], sha = A } = state;
  const history = state.history ?? runs.filter((r) => r.head_sha === sha);
  const claims = (state.claims ??= []);
  const posts = (state.posts ??= []);
  const visited = [],
    results = new Map();
  const $ = (name) => ({ first: () => ({ json: results.get(name)[0] }) });
  function evaluate(text, json, page = 0, response = {}) {
    const evaluateJS = (code) =>
      Function(
        "$",
        "$json",
        "$pageCount",
        "$response",
        `return (${code})`,
      )($, json, page, response);
    if (text.startsWith("={{")) return evaluateJS(text.slice(3, -2));
    return text
      .replace(/^=/, "")
      .replace(/{{(.*?)}}/g, (_, code) => evaluateJS(code));
  }
  function request(node, item) {
    const p = node.parameters;
    const url = evaluate(p.url, item);
    assert.ok(url.startsWith(base));
    const path = url.slice(base.length);
    if (p.method === "POST") {
      posts.push({
        path,
        body: p.sendBody ? evaluate(p.jsonBody, item) : undefined,
      });
      if (state.error === node.name) throw Error("response lost");
      return [{}];
    }
    if (state.error === node.name) throw Error("read failed");
    if (path === "branches/main")
      return [
        {
          name: "main",
          protected: true,
          commit: { sha },
          ...state.branch,
          ...(node.name === "Recheck main" ? state.changed : {}),
        },
      ];
    if (path === "actions/workflows/hotfix.yml/runs?branch=main&per_page=100") {
      const hotfixes = state.hotfixes ?? [];
      return [{ total_count: hotfixes.length, workflow_runs: hotfixes }];
    }
    if (path === `${workflow}/runs?per_page=100&head_sha=${sha}`)
      return [
        { total_count: history.length, workflow_runs: history.slice(0, 100) },
      ];
    if (path === `${workflow}/runs?per_page=100`) {
      const page =
        node.name === "Recheck releases" ? (state.last ?? runs) : runs;
      return [
        {
          total_count: page.length,
          workflow_runs: page.slice(0, 100),
          ...state.page,
        },
      ];
    }
    if (path.startsWith(`${workflow}/runs?per_page=1&status=`)) {
      const status = new URL(url).searchParams.get("status");
      const active = runs.filter((r) => r.status === status);
      return [
        { total_count: active.length, workflow_runs: active.slice(0, 1) },
      ];
    }
    assert.equal(
      path,
      `actions/runs/${runs[0].id}/jobs?filter=all&per_page=100`,
    );
    const pagination = p.options.pagination.pagination;
    const pages = [];
    for (let i = 0; i < pagination.maxRequests; i++) {
      assert.equal(
        evaluate(pagination.parameters.parameters[0].value, item, i),
        i + 1,
      );
      const body = {
        total_count: state.count ?? jobs.length,
        jobs: jobs.slice(i * 100, (i + 1) * 100),
      };
      pages.push(body);
      if (evaluate(pagination.completeExpression, item, i, { body })) break;
    }
    return pages;
  }
  let name = flow.nodes[0].name,
    items = [{}];
  while (name) {
    assert.ok(!visited.includes(name));
    visited.push(name);
    const node = nodes.get(name),
      p = node.parameters;
    let output = 0;
    const value = (text) => evaluate(text, items[0]);
    switch (node.type.split(".").at(-1)) {
      case "if": {
        const result = value(p.conditions.conditions[0].leftValue);
        assert.equal(typeof result, "boolean");
        output = result ? 0 : 1;
        break;
      }
      case "dataTable": {
        assert.equal(p.dataTableId.value, config.table);
        assert.equal(p.filters.conditions[0].keyValue, 1);
        const current = () => claims[0] ?? { generation: 0 };
        if (p.operation === "get") items = [current()];
        else {
          assert.equal(p.operation, "update");
          assert.equal(p.matchType, "allConditions");
          const filter = p.filters.conditions[1];
          assert.equal(filter.keyName, "generation");
          assert.equal(filter.condition, "eq");
          state.beforeReserve?.();
          if (current().generation !== value(filter.keyValue))
            return { posts, visited, claims };
          claims[0] = Object.fromEntries(
            Object.entries(p.columns.value).map(([k, v]) => [k, value(v)]),
          );
          items = [claims[0]];
        }
        if (state.error === name) throw Error("table unavailable");
        break;
      }
      case "httpRequest":
        items = items.flatMap((item) => request(node, item));
        break;
      case "aggregate":
        items = [{ [p.destinationFieldName]: items }];
        break;
      case "splitOut":
        items = items[0][p.fieldToSplitOut].map((v) => ({
          [p.fieldToSplitOut]: v,
        }));
        break;
      case "set":
        items = [value(p.jsonOutput)];
        break;
      case "noOp":
      case "scheduleTrigger":
        break;
      default:
        assert.fail(node.name);
    }
    results.set(name, items);
    name = flow.connections[name]?.main[output]?.[0]?.node;
  }
  return { posts, visited, claims };
}

test("five-minute graph uses only reviewed native nodes, fixed repository, references and no implicit retries", () => {
  assert.equal(flow.name, "Monori Release Clock");
  assert.equal(flow.nodes[0].parameters.rule.interval[0].minutesInterval, 5);
  assert.equal(flow.nodes.length, nodes.size);
  assert.doesNotMatch(
    JSON.stringify(flow),
    /incident|bridge|openhands|issues|repository_dispatch|\$env|jsCode|staticData/i,
  );
  assert.throws(() => clock({ control: {} }));
  assert.throws(() =>
    clock({ ...config, github: { ...config.github, value: "secret" } }),
  );
  for (const node of flow.nodes) {
    assert.match(
      node.type,
      /^n8n-nodes-base\.(scheduleTrigger|if|httpRequest|set|aggregate|splitOut|noOp|dataTable)$/,
    );
    if (node.type.endsWith("httpRequest")) {
      assert.deepEqual(node.credentials, { httpHeaderAuth: config.github });
      assert.equal(node.retryOnFail, false);
      assert.equal(
        node.parameters.options.redirect.redirect.followRedirects,
        false,
      );
      assert.ok(node.parameters.url.replace(/^=/, "").startsWith(base));
    }
    if (node.type.endsWith("dataTable"))
      assert.equal(node.credentials, undefined);
    for (const edge of flow.connections[node.name]?.main.flat() ?? [])
      assert.ok(nodes.has(edge.node));
  }
});
test("active or unknown Release anywhere blocks before main, including older pages", () => {
  for (const status of [
    "requested",
    "waiting",
    "pending",
    "queued",
    "in_progress",
    "unknown",
  ]) {
    const active = run(B, { status });
    for (const runs of [
      [active],
      [run(), active],
      ...(status === "unknown" ? [] : [[...Array(100).fill(run()), active]]),
    ]) {
      const { posts, visited } = tick({ runs, sha: C });
      assert.deepEqual(posts, []);
      assert.ok(!visited.includes("Read main"));
    }
  }
});
test("coalesce pushes and dispatch only never-attempted protected main", () => {
  assert.deepEqual(tick().posts, [release(A)]);
  const state = { sha: B, runs: [run(A, { status: "in_progress" })] };
  tick(state);
  state.sha = C;
  tick(state);
  state.runs = [run()];
  tick(state);
  tick(state);
  assert.deepEqual(state.posts, [release(C)]);
  for (const branch of [
    { protected: false },
    { name: "dev" },
    { commit: { sha: "X".repeat(40) } },
  ])
    assert.deepEqual(tick({ branch }).posts, []);
  for (const conclusion of [
    "success",
    "failure",
    "cancelled",
    "timed_out",
    "skipped",
  ])
    assert.deepEqual(tick({ runs: [run(A, { conclusion })] }).posts, []);
  assert.deepEqual(
    tick({ runs: [...Array(100).fill(run(B)), run()] }).posts,
    [],
  );
  assert.deepEqual(tick({ last: [run(B, { status: "queued" })] }).posts, []);
  assert.deepEqual(tick({ page: { total_count: 1 } }).posts, []);
});
test("legacy repository dispatches block duplicate releases but cannot confirm a direct claim", () => {
  const legacy = run(A, { event: "repository_dispatch" });
  assert.deepEqual(tick({ runs: [legacy] }).posts, []);
  const state = { sha: A, runs: [] };
  tick(state);
  state.sha = B;
  state.runs = [legacy];
  tick(state);
  assert.deepEqual(state.posts, [release(A)]);
  state.runs = [run(A)];
  tick(state);
  assert.deepEqual(state.posts, [release(A), release(B)]);
});
test("an unresolved generation fences every SHA through timeout, stale reads and restart", () => {
  const state = { error: "Dispatch protected main" };
  assert.throws(() => tick(state), /response lost/);
  state.error = null;
  const restored = structuredClone(state);
  tick(restored);
  restored.sha = B;
  tick(restored);
  restored.runs = [run(C)];
  tick(restored);
  assert.deepEqual(restored.posts, [release(A)]);
  restored.runs = [
    run(B, { display_title: `Release ${A}`, conclusion: "failure" }),
  ];
  tick(restored);
  assert.deepEqual(restored.posts, [release(A), release(B)]);
});
test("overlapping ticks for identical or different SHA win exactly one generation", () => {
  for (const sha of [A, B]) {
    const state = { claims: [], posts: [] };
    tick({ ...state, beforeReserve: () => tick({ ...state, sha }) });
    assert.deepEqual(state.posts, [release(sha)]);
    assert.equal(state.claims.length, 1);
  }
});
test("only two reruns of transient publish and its dependents, before a new SHA", () => {
  const state = failure();
  state.jobs.unshift(
    ...Array.from({ length: 100 }, (_, i) => job(i + 10, "test")),
  );
  const retry = (id) => ({ path: `actions/jobs/${id}/rerun`, body: undefined });
  tick(state);
  tick(state);
  assert.deepEqual(state.posts, [retry(4)]);
  state.runs[0].run_attempt = 2;
  state.jobs.push({ ...state.jobs[103], id: 400, run_attempt: 2 });
  tick(state);
  tick(state);
  assert.deepEqual(state.posts, [retry(4), retry(400)]);
  state.runs[0].run_attempt = 3;
  tick(state);
  assert.deepEqual(state.posts, [retry(4), retry(400)]);
  state.sha = B;
  tick(state);
  assert.deepEqual(state.posts, [retry(4), retry(400), release(B)]);
});
test("cancelled, stale, mixed, unverified, non-transient or partial failures cannot retry", () => {
  for (const change of [
    (s) => (s.runs[0].conclusion = "cancelled"),
    (s) => (s.runs[0].head_branch = "feature"),
    (s) => (s.runs[0].run_attempt = 3),
    (s) => (s.jobs[3].run_attempt = 2),
    (s) => (s.jobs[4].conclusion = "success"),
    (s) => (s.jobs[4].name = "downstream / migration"),
    (s) => (s.jobs[3].run_id = 8),
    (s) => (s.jobs[3].steps = []),
    (s) => (s.jobs[3].steps[0].conclusion = "skipped"),
    (s) => (s.jobs[3].conclusion = "timed_out"),
    (s) => (s.jobs[2].conclusion = "skipped"),
    (s) => (s.jobs[0].conclusion = "cancelled"),
    (s) => (s.jobs[3].name = "deployment"),
    (s) => (s.jobs[3].name = "migration"),
    (s) => (s.jobs[3].name = "test"),
    (s) => s.jobs.push(job(6, "deployment", { conclusion: "failure" })),
    (s) => (s.count = 120),
    (s) => s.jobs.push(s.jobs[2]),
    (s) =>
      s.jobs.push(
        ...Array.from({ length: 100 }, (_, i) =>
          job(i + 10, "migration", {
            conclusion: i === 99 ? "failure" : "success",
          }),
        ),
      ),
  ]) {
    const state = failure();
    change(state);
    assert.deepEqual(tick(state).posts, [], String(change));
  }
});
test("read errors and ambiguous writes never replay automatically", () => {
  for (const error of [
    "Read last claim",
    "List Release runs",
    "Read main",
    "Find SHA history",
    "Recheck releases",
    "Reserve once",
    "Read all attempts",
  ]) {
    const state =
      error === "Read all attempts" ? failure({ error }) : { error };
    assert.throws(() => tick(state));
    assert.deepEqual(state.posts, []);
  }
  const state = failure({ error: "Rerun publish and dependents" });
  assert.throws(() => tick(state), /response lost/);
  state.error = null;
  state.sha = C;
  tick(state);
  assert.equal(state.posts.length, 1);
});

test("hold if main changed mid-tick or SHA history contradicts the run list", () => {
  assert.deepEqual(tick({ changed: { commit: { sha: B } } }).posts, []);
  assert.deepEqual(tick({ runs: [run()], history: [] }).posts, []);
  assert.deepEqual(
    tick({ sha: B, runs: [run(B, { display_title: `Release ${A}` })] }).posts,
    [],
  );
  assert.deepEqual(
    tick({
      sha: B,
      runs: [run(B, { display_title: `Release ${A}`, conclusion: "failure" })],
    }).posts,
    [release(B)],
  );
});

test("new protected main supersedes a transient publish; both attempts need positive evidence", () => {
  assert.deepEqual(tick(failure({ sha: B })).posts, [release(B)]);
  assert.deepEqual(
    tick(failure({ changed: { commit: { sha: B } } })).posts,
    [],
  );
  const state = failure();
  state.runs[0].run_attempt = 2;
  state.jobs.push({ ...state.jobs[3], run_attempt: 2, id: 99 });
  state.jobs[3].steps = [];
  assert.deepEqual(tick(state).posts, []);
  state.jobs.splice(3, 1);
  assert.deepEqual(tick(state).posts, []);
});

test("an unresolved claim is never cleared by age or a different main", () => {
  const state = { error: "Dispatch protected main" };
  assert.throws(() => tick(state), /response lost/);
  state.error = null;
  state.sha = B;
  tick(state);
  assert.deepEqual(state.posts, [release(A)]);
  assert.equal(state.claims[0].sha, A);
});

test("a hotfix delays rather than consumes the next release", () => {
  const state = { hotfixes: [{ status: "waiting" }] };
  assert.deepEqual(tick(state).posts, []);
  assert.deepEqual(state.claims, []);
  state.hotfixes[0].status = "completed";
  assert.deepEqual(tick(state).posts, [release(A)]);
});
