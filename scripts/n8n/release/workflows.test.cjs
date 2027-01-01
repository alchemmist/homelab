const test = require("node:test");
const assert = require("node:assert/strict");
const { prepare, build } = require("./workflows.cjs");
const config = { incidentOnly: true, control: {}, station: {}, bot: {id: "test"}, chat: 1 };
const input = {
  phase: "fix",
  run: 52156580618,
  started: "2026-12-27T19:02:16Z",
};
test("prepare retains release identity for AMQP", () => {
  assert.equal(prepare(input, config).message.alert.fingerprint, `monori-release-${input.run}`);
  assert.throws(() => prepare({ ...input, run: "not a number" }));
});
test("guarded voice branch", () => {
  const [child] = build(config);
  assert.equal(child.connections.Prepare.main[0].length, 3);
  const run = (i, data) =>
    Function(
      "$input",
      "$",
      child.nodes[i].parameters.jsCode,
    )({ first: () => ({ json: data }), all: () => [{ json: data }] }, () => ({
      first: () => ({ json: data }),
    }));
  assert.equal(run(1, { idle: true }).length, 0);
  assert.equal(run(1, input)[0].json.run, input.run);
  for (const phase of ["fix", "review", "link"])
    assert.equal(run(2, { phase }).length, Number(phase === "fix"));
  assert.equal(run(4, { announce: false }).length, 0);
  for (const [code, request] of [
    [2, 3],
    [7, 6],
  ]) {
    const item = run(code, input)[0].json;
    assert.deepEqual(item.command, { run: input.run, phase: "fix" });
    assert.equal(
      child.nodes[request].parameters.jsonBody,
      "={{ JSON.stringify($json.command) }}",
    );
  }
});
test("blocked runs skip voice and session launch", () => {
  const data = { ...input, phase: "blocked", reason: "path_rejected" };
  assert.throws(() => prepare({ ...data, reason: "untrusted" }, config));
  const child = build(config)[0];
  for (const i of [2, 7])
    assert.deepEqual(
      Function(
        "$",
        child.nodes[i].parameters.jsCode,
      )(() => ({ first: () => ({ json: data }) })),
      [],
    );
});
test("release publisher is a paused leaf, never the bot API", () => {
  const child = build(config)[0];
  const publisher = child.nodes.at(-1);
  assert.equal(publisher.disabled, true);
  assert.equal(publisher.parameters.url, "http://bot-alerts.automation.svc:8080/monori");
  assert.equal(child.connections[publisher.name], undefined);
  assert.doesNotMatch(JSON.stringify(child), /bot\.socrat/);
});
