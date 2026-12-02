import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import { webcrypto } from "node:crypto";

const source = readFileSync(new URL("../app/ui/app.js", import.meta.url), "utf8");
const instrumentation = source.slice(source.indexOf('  const API ='), source.indexOf('  const MAX_INTRODUCTION_CHARS'));

function setup(failDiagnostics = false, failRequest = false, requestStatus = 200) {
  const calls = [], events = {}, clicks = {};
  const response = new Response('{"ok":true}', { status: requestStatus, headers: { "X-Request-Id": "E-1129-AABBCCDD" } });
  const window = {
    fetch: async (input, options = {}) => {
      calls.push({ input, options });
      if (String(input).endsWith("/diagnostics/events")) {
        if (failDiagnostics) throw new Error("offline");
        return new Response(null, { status: 204 });
      }
      if (failRequest) throw new TypeError("private message must not be logged");
      return response;
    },
    addEventListener: (name, callback) => { events[name] = callback; },
  };
  const context = vm.createContext({ window, document: { addEventListener: (name, callback) => { clicks[name] = callback; } },
    location: { href: "http://localhost/ui/", origin: "http://localhost" }, crypto: webcrypto, URL, Headers, Request,
    performance });
  vm.runInContext(instrumentation, context);
  return { window, calls, events, clicks, response, context };
}

test("diagnostics preserve fetch response and connect click to request without body or URL", async () => {
  const env = setup();
  vm.runInContext('diagnosticPage = "settings"', env.context);
  env.clicks.click({ target: { closest: () => ({ dataset: { act: "save-settings" } }) } });
  const result = await env.window.fetch("/api/v1/settings?token=private", { method: "POST", body: "PRIVATE BODY" });
  assert.equal(result, env.response);
  assert.equal(result.status, 200);
  const request = env.calls.find((call) => String(call.input).includes("/settings?"));
  assert.equal(request.options.body, "PRIVATE BODY");
  const diagnostics = env.calls.filter((call) => String(call.input).endsWith("/events")).map((call) => JSON.parse(call.options.body));
  assert.equal(diagnostics.length, 1);
  assert.equal(diagnostics[0].action, "save-settings");
  assert.equal(diagnostics[0].page, "settings");
  assert.equal(request.options.headers.get("X-Operation-Id"), diagnostics[0].operation_id);
  assert.ok(!JSON.stringify(diagnostics).includes("private"));
  assert.ok(!JSON.stringify(diagnostics).includes("PRIVATE BODY"));
});

test("HTTP 403 and 500 responses each emit one bounded failure event and remain returned", async () => {
  for (const status of [403, 500]) {
    const env = setup(false, false, status);
    const result = await env.window.fetch("/api/v1/meta?token=private");
    assert.equal(result, env.response);
    const request = env.calls.find((call) => String(call.input).includes("/meta?"));
    const events = env.calls.filter((call) => String(call.input).endsWith("/events"));
    assert.equal(events.length, 1);
    const event = JSON.parse(events[0].options.body);
    assert.equal(event.action, "request-failed");
    assert.equal(event.status, status);
    assert.equal(event.request_id, "E-1129-AABBCCDD");
    assert.ok(event.elapsed_ms >= 0);
    assert.equal(event.operation_id, request.options.headers.get("X-Operation-Id"));
    assert.ok(!JSON.stringify(event).includes("private"));
  }
});

test("early diagnostics do not need S and failed uploads do not break successful product requests", async () => {
  const env = setup(true);
  const fallback = [];
  env.window.chrome = { webview: { postMessage: (entry) => fallback.push(entry) } };
  env.clicks.click({ target: { closest: () => ({ dataset: { act: "open-library" } }) } });
  assert.equal(await env.window.fetch("/api/v1/meta"), env.response);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(fallback.length, 1);
  assert.equal(fallback[0].action, "diagnostic_event");
  assert.equal(env.calls.filter((call) => String(call.input).endsWith("/events")).length, 1);
});

test("network failures remain visible to callers and error messages are not recorded", async () => {
  const env = setup(false, true);
  await assert.rejects(env.window.fetch("/api/v1/settings"), TypeError);
  const networkEvents = env.calls.filter((call) => String(call.input).endsWith("/events"));
  assert.equal(networkEvents.length, 1);
  const networkEvent = JSON.parse(networkEvents[0].options.body);
  assert.equal(networkEvent.action, "request-failed");
  assert.equal(networkEvent.status, 0);
  assert.equal(networkEvent.request_id, "-");
  env.events.error({ error: new Error("PRIVATE TEXT"), lineno: 12 });
  env.events.unhandledrejection({ reason: new Error("SECRET") });
  const events = env.calls.filter((call) => String(call.input).endsWith("/events"));
  assert.equal(events.length, 3);
  const diagnosticBodies = events.map((call) => call.options.body).join("\n");
  assert.match(diagnosticBodies, /request-failed/);
  assert.match(diagnosticBodies, /"line":12/);
  assert.doesNotMatch(diagnosticBodies, /PRIVATE|SECRET|private message/);
});
