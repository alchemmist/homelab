const test = require("node:test");
const assert = require("node:assert/strict");
const { prepare, build } = require("./workflows.cjs");
const config = { transport: "amqp", chat: 1, control: {}, bot: {}, station: {} };
const input = {
  phase: "fix",
  run: 52156580618,
  started: "2026-12-27T19:02:16Z",
};
test("PR updates the same red Telegram alert, separate runs have separate keys", () => {
  const alert = prepare(input, config).message.alert;
  const review = prepare({ ...input, phase: "review", pr: 91 }, config).message
    .alert;
  assert.equal(alert.fingerprint, review.fingerprint);
  assert.deepEqual(alert.labels, review.labels);
  assert.notEqual(
    alert.labels.alertname,
    prepare({ ...input, run: 13 }, config).message.alert.labels.alertname,
  );
  assert.match(alert.annotations.summary, /🔴/);
  assert.match(review.annotations.summary, /pull\/91/);
  assert.throws(() => prepare({ ...input, run: "not a number" }, config));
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
  assert.equal(child.connections["Notify or update"].main[0].length, 2);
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
    assert.equal(run(3, { phase }).length, Number(phase === "fix"));
  assert.equal(run(5, { announce: false }).length, 0);
  for (const [code, request] of [
    [3, 4],
    [8, 7],
  ]) {
    const item = run(code, input)[0].json;
    assert.deepEqual(item.command, { run: input.run, phase: "fix" });
    assert.equal(
      child.nodes[request].parameters.jsonBody,
      "={{ JSON.stringify($json.command) }}",
    );
  }
});
test("blocked alerts update the original card without voice or session launch", () => {
  const data = { ...input, phase: "blocked", reason: "path_rejected" };
  const alert = prepare(data, config).message.alert;
  assert.equal(
    alert.fingerprint,
    prepare(input, config).message.alert.fingerprint,
  );
  assert.match(alert.annotations.summary, /Publisher rejected a repair path/);
  assert.throws(() => prepare({ ...data, reason: "untrusted" }, config));
  const child = build(config)[1];
  for (const i of [3, 8])
    assert.deepEqual(
      Function(
        "$",
        child.nodes[i].parameters.jsCode,
      )(() => ({ first: () => ({ json: data }) })),
      [],
    );
});
test("incident routing is exclusive and has no implicit transport", () => {
  const url = transport => build({ ...config, transport })[1].nodes[2].parameters.url;
  assert.equal(url("amqp"), "http://bot-alerts.automation.svc:8080/monori");
  assert.match(url("http"), /^https:\/\/bot\./);
  assert.throws(() => url(undefined));
});
