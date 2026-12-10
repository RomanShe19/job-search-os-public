"use strict";

const assert = require("node:assert/strict");
const path = require("node:path");

const bridgePath = path.resolve(
  __dirname,
  "..",
  "..",
  "hh_retrieval",
  "browser_extension",
  "phase15_native",
  "application_state_bridge.js"
);
const {
  appStateDecision,
  appStateSelectedDecision,
  appStateChooserUnchanged,
} = require(bridgePath);

const target = "resume_target";
const wrong = "resume_wrong";
const targetControl = { id: "target-control" };
const neighborControl = { id: "neighbor-control" };

function candidate(control, ownIds, extra = {}) {
  return {
    control,
    ownIds,
    connected: true,
    visible: true,
    ...extra,
  };
}

{
  const result = appStateDecision([candidate(targetControl, [target])], target);
  assert.equal(result.state, "exact");
  assert.equal(result.control, targetControl);
}

{
  const result = appStateDecision(
    [candidate(neighborControl, [wrong], { title: "Delivery Manager" })],
    target
  );
  assert.equal(result.state, "missing");
}

{
  const result = appStateDecision(
    [
      candidate(neighborControl, [wrong]),
      candidate(targetControl, [target]),
    ],
    target
  );
  assert.equal(result.state, "exact");
  assert.equal(result.control, targetControl);
  assert.notEqual(result.control, neighborControl);
}

{
  const result = appStateDecision(
    [
      candidate({ id: "target-a" }, [target]),
      candidate({ id: "target-b" }, [target]),
    ],
    target
  );
  assert.equal(result.state, "ambiguous");
}

{
  const shared = { id: "shared" };
  const result = appStateDecision(
    [candidate(shared, [target]), candidate(shared, [wrong])],
    target
  );
  assert.equal(result.state, "shared");
}

{
  assert.equal(appStateDecision([], target).state, "missing");
  assert.equal(
    appStateDecision(
      [candidate(targetControl, [target], { connected: false })],
      target
    ).state,
    "missing"
  );
  assert.equal(
    appStateDecision(
      [candidate(targetControl, [target], { visible: false })],
      target
    ).state,
    "missing"
  );
}

{
  assert.equal(appStateSelectedDecision([target], target).state, "exact");
  assert.equal(appStateSelectedDecision([wrong], target).state, "wrong");
  assert.equal(appStateSelectedDecision([], target).state, "not_exact");
  assert.equal(
    appStateSelectedDecision([target, wrong], target).state,
    "not_exact"
  );
}

{
  const before = "sha256:" + "1".repeat(64);
  const after = "sha256:" + "2".repeat(64);
  assert.equal(appStateChooserUnchanged(before, before), true);
  assert.equal(appStateChooserUnchanged(before, after), false);
  assert.equal(appStateChooserUnchanged("", ""), false);
}

console.log("application_state_bridge contract PASS");
