const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const { test } = require("node:test");
const { build } = require("./workflows.cjs");

const [child, parent] = build();
const get = (workflow, name) =>
  workflow.nodes.find((node) => node.name === name);
const targets = (workflow, name) =>
  workflow.connections[name]?.main.map((group) =>
    group.map((edge) => edge.node),
  ) ?? [];

test("deterministic, inactive imports bind the failure handler and no payload history", () => {
  const json = execFileSync(process.execPath, [
    require.resolve("./workflows.cjs"),
  ]);
  assert.deepEqual(JSON.parse(json), [child, parent]);
  for (const flow of [child, parent]) {
    assert.equal(flow.active, false);
    assert.equal(flow.settings.callerPolicy, "workflowsFromSameOwner");
    assert.equal(flow.settings.errorWorkflow, "iZn7biFh6321a1w8");
    assert.equal(flow.settings.saveDataSuccessExecution, "none");
    assert.equal(flow.settings.saveDataErrorExecution, "none");
    assert.equal(flow.settings.saveExecutionProgress, false);
    assert.equal(flow.settings.saveManualExecutions, false);
    const names = new Set(flow.nodes.map(({ name }) => name));
    assert.equal(names.size, flow.nodes.length);
    for (const name of Object.keys(flow.connections)) {
      assert.ok(names.has(name));
      for (const target of targets(flow, name).flat())
        assert.ok(names.has(target));
    }
  }
});

test("only the shared child calls the existing private master then preview RPCs", () => {
  assert.equal(child.nodes.length, 3);
  assert.equal(child.nodes[0].type, "n8n-nodes-base.executeWorkflowTrigger");
  assert.deepEqual(targets(child, "Photo"), [["Lossless master"]]);
  assert.deepEqual(targets(child, "Lossless master"), [["Display preview"]]);
  assert.deepEqual(targets(child, "Display preview"), []);
  for (const [index, path] of ["master", "preview"].entries()) {
    const { parameters, credentials } = child.nodes[index + 1];
    assert.equal(credentials, undefined);
    assert.equal(
      parameters.url,
      `http://wishlist-image-optimizer.wishlist.svc.cluster.local:8081/${path}`,
    );
    assert.equal(parameters.method, "POST");
    assert.equal(parameters.contentType, "binaryData");
    assert.equal(parameters.inputDataFieldName, "data");
    assert.equal(parameters.options.response.response.responseFormat, "file");
    assert.equal(parameters.options.redirect.redirect.followRedirects, false);
  }
  assert.doesNotMatch(
    JSON.stringify(child),
    /boardgames|publisher|rustfs|credential/i,
  );
});

test("the authenticated synchronous trigger never selects the execution ID or a target URL", () => {
  const trigger = get(parent, "Hourly trigger");
  assert.equal(trigger.parameters.path, "boardgames-covers");
  assert.equal(trigger.parameters.authentication, "headerAuth");
  assert.equal(trigger.credentials.httpHeaderAuth.id, "boardgamesTrigger");
  assert.equal(trigger.parameters.httpMethod, "POST");
  assert.equal(trigger.parameters.responseMode, "lastNode");
  assert.equal(trigger.parameters.responseData, "firstEntryJson");
  assert.deepEqual(targets(parent, trigger.name), [["Acquire run"]]);
  assert.match(
    get(parent, "Acquire run").parameters.jsonBody,
    /String\(\$execution.id\)/,
  );
  for (const step of parent.nodes.filter(({ type }) =>
    type.endsWith(".httpRequest"),
  )) {
    assert.equal(step.credentials.httpHeaderAuth.id, "boardgamesPublisher");
    assert.equal(
      step.parameters.options.redirect.redirect.followRedirects,
      false,
    );
    assert.ok(
      step.parameters.url.includes(
        "http://boardgames-api.boardgames.svc.cluster.local:8080/internal/covers/",
      ),
    );
    if (step.name !== "Acquire run")
      assert.ok(step.parameters.url.includes("$execution.id"));
  }
  assert.doesNotMatch(
    JSON.stringify(parent),
    /\$json\.(headers|body|query)|\$env|s3:|AWS_/,
  );
});

test("busy returns without work, empty still commits, sequential uploads join once", () => {
  assert.deepEqual(targets(parent, "Acquire run"), [["Run acquired"]]);
  assert.deepEqual(targets(parent, "Run acquired"), [
    ["Missing covers"],
    ["Already running"],
  ]);
  assert.deepEqual(targets(parent, "Already running"), []);
  assert.deepEqual(targets(parent, "Missing covers"), [
    ["Cover IDs"],
    ["Commit manifest"],
  ]);
  assert.deepEqual(targets(parent, "Cover IDs"), [["One cover"]]);
  assert.equal(get(parent, "One cover").parameters.batchSize, 1);
  assert.deepEqual(targets(parent, "One cover"), [
    ["Commit manifest"],
    ["Source"],
  ]);
  assert.equal(
    get(parent, "Source").parameters.options.response.response.responseFormat,
    "file",
  );
  const call = get(parent, "Prepare preview").parameters;
  assert.equal(call.workflowId, child.id);
  assert.equal(call.options.waitForSubWorkflow, true);
  assert.equal(
    get(parent, "Store preview").parameters.contentType,
    "binaryData",
  );
  assert.equal(get(parent, "Commit manifest").executeOnce, true);
  for (const [step, success] of [
    ["Source", "Prepare preview"],
    ["Prepare preview", "Store preview"],
    ["Store preview", "One cover"],
    ["Commit manifest", "Complete"],
  ]) {
    assert.equal(get(parent, step).onError, "continueErrorOutput");
    assert.deepEqual(targets(parent, step), [[success], ["Release run"]]);
  }
  assert.deepEqual(targets(parent, "Release run"), [["Failed"]]);
  assert.equal(get(parent, "Failed").type, "n8n-nodes-base.stopAndError");
});
