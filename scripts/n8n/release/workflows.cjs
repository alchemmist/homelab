const fs = require("node:fs");
const path = require("node:path");
const { randomUUID } = require("node:crypto");
const template = (name) =>
  JSON.parse(
    fs.readFileSync(
      path.join(__dirname, "../../../docs/n8n", name + ".json"),
      "utf8",
    ),
  );

function prepare(input, config) {
  const { phase, run, started, pr } = input;
  const reasons = {
    infrastructure:
      "Deployment or infrastructure requires operator intervention",
    path_rejected: "Publisher rejected a repair path",
    publisher: "Publisher could not publish the repair",
    exhausted: "Retry budget exhausted without a completed stage",
  };
  const blocked = phase === "blocked";
  const valid = (n) => Number.isSafeInteger(n) && n > 0;
  if (
    !valid(run) ||
    !["fix", "review", "link", "blocked"].includes(phase) ||
    (blocked && !Object.hasOwn(reasons, input.reason)) ||
    (blocked
      ? pr !== undefined && !valid(pr)
      : phase === "fix"
        ? pr !== undefined
        : !valid(pr)) ||
    !Number.isFinite(Date.parse(started))
  ) {
    throw new Error("Invalid release event");
  }
  const repo = "https://github.com/alchemmist/monori";
  const url = `${repo}/actions/runs/${run}`;
  const link = pr ? `${repo}/pull/${pr}` : "";
  const reason = blocked ? `${reasons[input.reason]} — ${repo}/issues/852` : "";
  const alert = {
    status: "firing",
    fingerprint: `monori-release-${run}`,
    startsAt: new Date(started).toISOString(),
    generatorURL: url,
    labels: {
      alertname: `MonoriReleaseFailed-${run}`,
      component: "release",
      namespace: "monori",
      severity: "critical",
    },
    annotations: {
      summary: ["🔴 Monori release failed", reason, url, link]
        .filter(Boolean)
        .join("\n"),
      description: [reason, url, link].filter(Boolean).join("\n"),
    },
  };
  return { phase, run, message: { chat_id: config.chat, alert } };
}

function build(config) {
  for (const key of ["control", "station", "bot", "chat", "child"]) {
    if (!config[key]) throw new Error(`Missing ${key}`);
  }
  const credential = (key, type = "httpHeaderAuth") => ({
    [type]: config[key],
  });
  const make = (name, type, typeVersion, parameters, extra = {}) => ({
    id: randomUUID(),
    name,
    type: "n8n-nodes-base." + type,
    typeVersion,
    parameters,
    ...extra,
  });
  const post = (name, url, jsonBody, key) =>
    make(
      name,
      "httpRequest",
      4.2,
      {
        ...template("workflow-failure-alerts").nodes.at(-1).parameters,
        url,
        jsonBody,
      },
      { credentials: credential(key), retryOnFail: false },
    );
  function workflow(name, nodes, edges) {
    const connections = {};
    for (const [from, to] of edges)
      connections[nodes[from].name] = {
        main: [[{ node: nodes[to].name, type: "main", index: 0 }]],
      };
    nodes.forEach((node, i) => (node.position = [i * 240, 0]));
    return {
      name,
      nodes,
      connections,
      settings: {
        executionOrder: "v1",
        saveDataSuccessExecution: "none",
        saveDataErrorExecution: "none",
      },
    };
  }
  const control = (name, route) => {
    const node = post(
      name,
      "http://release-bridge.openhands.svc.cluster.local:8091/" + route,
      ["clock", "incident", "health"].includes(route)
        ? "{}"
        : "={{ JSON.stringify($json.command) }}",
      "control",
    );
    node.parameters.options.timeout = 90000;
    if (route === "clock")
      Object.assign(node, { retryOnFail: true, maxTries: 5, waitBetweenTries: 5000 });
    return node;
  };
  const tick = workflow(
    "Monori release clock",
    [
      make("Every five minutes", "scheduleTrigger", 1.2, {
        rule: { interval: [{ field: "minutes", minutesInterval: 5 }] },
      }),
      control("Check release", "clock"),
      make("Validate clock response", "code", 2, {
        jsCode:
          "const data=$input.first().json; if(data.idle!==true && !/^[0-9a-f]{40}$/.test(data.requested)) throw new Error('Invalid clock response');return [{json:data}];",
      }),
      control("Check terminal failures", "incident"),
      make("Handle incident", "executeWorkflow", 1, {
        source: "database",
        workflowId: config.child,
        options: { waitForSubWorkflow: true },
      }),
    ],
    [
      [0, 1],
      [1, 2],
      [2, 3],
      [3, 4],
    ],
  );
  const voice = template("calendar-voice-reminder").nodes.find(
    (n) => n.type === "CUSTOM.yandexStation",
  );
  voice.credentials = credential("station", "yandexStationApi");
  voice.parameters.text = "Monori release failed. Please check Telegram.";
  voice.onError = "continueRegularOutput";
  voice.alwaysOutputData = true;
  const bot = post(
    "Notify or update",
    "https://bot.socrat.alchemmist.xyz/api/v1/messages",
    "={{ JSON.stringify($json.message) }}",
    "bot",
  );
  // Telegram keeps its own durable retry queue; its outage must not suppress speech or repair.
  bot.alwaysOutputData = true;
  bot.onError = "continueRegularOutput";
  bot.parameters.options.timeout = 45000;
  const child = workflow(
    "Monori release incident",
    [
      make("Receive", "executeWorkflowTrigger", 1, {}),
      make("Prepare", "code", 2, {
        jsCode: `if ($input.first().json.idle===true) return [];return [{json:(${prepare.toString()})($input.first().json,${JSON.stringify({ chat: config.chat })})}];`,
      }),
      bot,
      make("First failure only", "code", 2, {
        jsCode: `const {run,phase}=$('Prepare').first().json;return phase==='fix' ? [{json:{command:{run,phase}}}] : [];`,
      }),
      control("Reserve voice", "voice"),
      make("Announce once", "code", 2, {
        jsCode:
          "return $input.all().filter(item => item.json.announce===true);",
      }),
      voice,
      control("Launch or confirm OpenHands", "accept"),
    ],
    [
      [0, 1],
      [1, 2],
      [2, 3],
      [3, 4],
      [4, 5],
      [5, 6],
    ],
  );
  child.nodes.push({
    ...make("Bind session command", "code", 2, {
      jsCode: `const {run,phase}=$('Prepare').first().json;return phase==='blocked' ? [] : [{json:{command:{run,phase}}}];`,
    }),
    position: [720, 180],
  });
  child.nodes[3].position = [720, -180];
  child.nodes[7].position = [960, 180];
  child.connections["Notify or update"].main[0].push({
    node: "Bind session command",
    type: "main",
    index: 0,
  });
  child.connections["Bind session command"] = {
    main: [[{ node: "Launch or confirm OpenHands", type: "main", index: 0 }]],
  };
  child.nodes.push(
    {
      ...make("Check integration every 30 minutes", "scheduleTrigger", 1.2, {
        rule: { interval: [{ field: "minutes", minutesInterval: 30 }] },
      }),
      position: [0, 420],
    },
    {
      ...control("Verify Canvas profile and journal", "health"),
      position: [240, 420],
    },
  );
  child.connections["Check integration every 30 minutes"] = {
    main: [
      [{ node: "Verify Canvas profile and journal", type: "main", index: 0 }],
    ],
  };
  child.nodes.push({
    ...make("Health only when idle", "code", 2, {
      jsCode: "return $input.all().filter(item=>item.json.idle===true);",
    }),
    position: [0, 240],
  });
  child.connections.Receive.main[0].push({
    node: "Health only when idle",
    type: "main",
    index: 0,
  });
  child.connections["Health only when idle"] = {
    main: [
      [{ node: "Verify Canvas profile and journal", type: "main", index: 0 }],
    ],
  };
  child.settings.saveDataSuccessExecution = "all";
  child.settings.saveDataErrorExecution = "all";
  tick.settings.saveDataErrorExecution = "all";
  tick.settings.saveDataSuccessExecution = "all";
  return [tick, child];
}

module.exports = { prepare, build };
if (require.main === module)
  process.stdout.write(
    JSON.stringify(build(JSON.parse(fs.readFileSync(0, "utf8")))),
  );
