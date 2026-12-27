const test = require("node:test");
const assert = require("node:assert/strict");
const { prepare, build } = require("./workflows.cjs");
const config = {
  workspace: "/isolated",
  chat: 1,
  profile: "muse-turbo",
  github: {},
  ingress: {},
  bot: {},
  station: {},
  canvas: {},
};
const input = {
  phase: "fix",
  run: 52156580618,
  started: "2026-12-27T19:02:16Z",
};
test("one Telegram identity and distinct repeatable conversations", () => {
  const first = prepare(input, config);
  const review = prepare({ ...input, phase: "review", pr: 91 }, config);
  assert.equal(
    first.message.alert.fingerprint,
    review.message.alert.fingerprint,
  );
  assert.match(first.message.alert.annotations.summary, /🔴/);
  assert.match(review.message.alert.annotations.description, /pull\/91/);
  assert.notEqual(
    first.conversation.conversation_id,
    review.conversation.conversation_id,
  );
  assert.deepEqual(prepare(input, config), first);
  assert.throws(() => prepare({ ...input, run: "not a number" }, config));
});
test("five minute clock and guarded voice and agent branches", () => {
  const [clock, child] = build(config);
  assert.equal(clock.nodes[0].parameters.rule.interval[0].minutesInterval, 5);
  assert.equal(child.connections.Acknowledge.main[0].length, 2);
  for (const node of child.nodes.filter((n) => n.type.endsWith(".code"))) {
    const execute = Function("$json", "$", node.parameters.jsCode);
    for (const phase of ["fix", "review", "link"]) {
      const body = phase === "fix" ? input : { ...input, phase, pr: 91 };
      const result = execute({ body }, () => ({
        first: () => ({ json: { phase } }),
      }));
      if (node.name === "First failure only")
        assert.equal(result.length, Number(phase === "fix"));
      if (node.name === "New session")
        assert.equal(result.length, Number(phase !== "link"));
    }
  }
});
