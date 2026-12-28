const optimizer =
  "http://wishlist-image-optimizer.wishlist.svc.cluster.local:8081";
const publisher =
  "http://boardgames-api.boardgames.svc.cluster.local:8080/internal/covers";
const childId = "SharedPhotoWebp1";
const publisherAuth = {
  id: "boardgamesPublisher",
  name: "Boardgames publisher",
};
const triggerAuth = { id: "boardgamesTrigger", name: "Boardgames trigger" };
const binaryBody = {
  sendBody: true,
  contentType: "binaryData",
  inputDataFieldName: "data",
};

function node(name, type, typeVersion, parameters, extra = {}) {
  return {
    name,
    type: `n8n-nodes-base.${type}`,
    typeVersion,
    parameters,
    ...extra,
  };
}

function request(name, url, method, responseFormat, body = {}, auth = false) {
  const parameters = {
    method,
    url,
    ...body,
    options: {
      timeout: 180000,
      redirect: { redirect: { followRedirects: false } },
      response: { response: { responseFormat } },
    },
  };
  if (auth) {
    parameters.authentication = "genericCredentialType";
    parameters.genericAuthType = "httpHeaderAuth";
  }
  return node(
    name,
    "httpRequest",
    4.2,
    parameters,
    auth ? { credentials: { httpHeaderAuth: publisherAuth } } : {},
  );
}

function branch(name, expression) {
  return node(name, "if", 2.2, {
    conditions: {
      options: { caseSensitive: true, typeValidation: "strict", version: 2 },
      conditions: [
        {
          id: name,
          leftValue: expression,
          rightValue: "",
          operator: { type: "boolean", operation: "true", singleValue: true },
        },
      ],
      combinator: "and",
    },
    options: {},
  });
}

function workflow(id, name, steps, executionTimeout) {
  const nodes = [];
  const connections = {};
  for (const [step, x, y, ...targets] of steps) {
    nodes.push({
      ...step,
      id: `${id}-${nodes.length}`,
      position: [x * 240, y * 180],
    });
    if (targets.length) {
      connections[step.name] = {
        main: targets.map((target) => [
          { node: target, type: "main", index: 0 },
        ]),
      };
    }
  }
  return {
    id,
    name,
    active: false,
    nodes,
    connections,
    settings: {
      executionOrder: "v1",
      executionTimeout,
      callerPolicy: "workflowsFromSameOwner",
      saveDataSuccessExecution: "none",
      saveDataErrorExecution: "none",
      saveExecutionProgress: false,
      saveManualExecutions: false,
      errorWorkflow: "iZn7biFh6321a1w8",
    },
  };
}

function photo() {
  const transform = (name, path) =>
    request(name, optimizer + path, "POST", "file", binaryBody);
  return workflow(
    childId,
    "Shared photo WebP preview",
    [
      [node("Photo", "executeWorkflowTrigger", 1, {}), 0, 0, "Lossless master"],
      [transform("Lossless master", "/master"), 1, 0, "Display preview"],
      [transform("Display preview", "/preview"), 2, 0],
    ],
    390,
  );
}

function boardgames() {
  const webhook = node(
    "Hourly trigger",
    "webhook",
    2,
    {
      httpMethod: "POST",
      path: "boardgames-covers",
      authentication: "headerAuth",
      responseMode: "lastNode",
      responseData: "firstEntryJson",
      options: {},
    },
    {
      credentials: { httpHeaderAuth: triggerAuth },
      webhookId: "fb643fdd-b822-441e-a3bb-32b6f5497c3a",
    },
  );
  const begin = request(
    "Acquire run",
    `${publisher}/begin`,
    "POST",
    "json",
    {
      sendBody: true,
      contentType: "json",
      specifyBody: "json",
      jsonBody: "={{ { run: String($execution.id) } }}",
    },
    true,
  );
  const active = branch("Run acquired", "={{ $json.status === 'active' }}");
  const pending = branch("Missing covers", "={{ $json.items.length > 0 }}");
  const split = node("Cover IDs", "splitOut", 1, {
    fieldToSplitOut: "items",
    include: "noOtherFields",
    options: {},
  });
  const loop = node("One cover", "splitInBatches", 3, {
    batchSize: 1,
    options: {},
  });
  const itemUrl = (path) =>
    `={{ '${publisher}/${path}/' + $execution.id + '/' + $json.id }}`;
  const source = request("Source", itemUrl("source"), "GET", "file", {}, true);
  const preview = node("Prepare preview", "executeWorkflow", 1, {
    source: "database",
    workflowId: childId,
    options: { waitForSubWorkflow: true },
  });
  const store = request(
    "Store preview",
    itemUrl("cover"),
    "POST",
    "json",
    binaryBody,
    true,
  );
  const end = (name, path) => ({
    ...request(
      name,
      `={{ '${publisher}/${path}/' + $execution.id }}`,
      "POST",
      "json",
      {},
      true,
    ),
    executeOnce: true,
  });
  const finish = end("Commit manifest", "finish");
  for (const step of [source, preview, store, finish])
    step.onError = "continueErrorOutput";
  return workflow(
    "BoardgameCovers1",
    "Boardgames covers",
    [
      [webhook, 0, 0, begin.name],
      [begin, 1, 0, active.name],
      [active, 2, 0, pending.name, "Already running"],
      [node("Already running", "noOp", 1, {}), 3, 1],
      [pending, 3, 0, split.name, finish.name],
      [split, 4, -1, loop.name],
      [loop, 5, -1, finish.name, source.name],
      [source, 6, 0, preview.name, "Release run"],
      [preview, 7, 0, store.name, "Release run"],
      [store, 8, 0, loop.name, "Release run"],
      [finish, 6, -2, "Complete", "Release run"],
      [node("Complete", "noOp", 1, {}), 7, -2],
      [end("Release run", "abort"), 7, 2, "Failed"],
      [
        node("Failed", "stopAndError", 1, {
          errorMessage: "Boardgames cover publication failed",
        }),
        8,
        2,
      ],
    ],
    1680,
  );
}

function build() {
  return [photo(), boardgames()];
}

if (require.main === module)
  process.stdout.write(JSON.stringify(build(), null, 2) + "\n");
module.exports = { build };
