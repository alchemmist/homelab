const test = require("node:test");
const assert = require("node:assert/strict");
const { prepare, build } = require("./workflows.cjs");
const config = { control: {}, station: {}, bot: {id: "test"}, chat: 1 };
const input = {
  phase: "fix",
  run: 52156580618,
  started: "2026-12-27T19:02:16Z",
};
test("prepare retains release identity for AMQP", () => {
  assert.equal(prepare(input, config).message.alert.fingerprint, `monori-release-${input.run}`);
  assert.throws(() => prepare({ ...input, run: "not a number" }));
});
test("clock and guarded voice branch", () => {
  const [clock, child] = build(config);
  assert.equal(clock.nodes[0].parameters.rule.interval[0].minutesInterval, 5);
  assert.equal(clock.nodes.length, 3);
  assert.equal(clock.connections["Validate clock response"], undefined);
  assert.doesNotMatch(JSON.stringify(clock), /incident|executeWorkflow/i);
  assert.equal(build({ clockOnly: true, control: {} }).length, 1);
  assert.equal(clock.nodes[1].maxTries, 5);
  assert.equal(clock.nodes[1].retryOnFail, true);
  assert.match(clock.nodes[1].parameters.url, /\/clock$/);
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
  const child = build(config)[1];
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
  const child = build(config)[1];
  const publisher = child.nodes.at(-1);
  assert.equal(publisher.disabled, true);
  assert.equal(publisher.parameters.url, "http://bot-alerts.automation.svc:8080/monori");
  assert.equal(child.connections[publisher.name], undefined);
  assert.doesNotMatch(JSON.stringify(child), /bot\.socrat/);
});
