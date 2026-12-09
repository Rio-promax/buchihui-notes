import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const source = await readFile(new URL("../app/ui/app.js", import.meta.url), "utf8");
function harness() {
  const ctx = { API: "/api/v1", jobEvents: new Map(), jobActionsInFlight: new Map(), esc: String, jobState: (job) => ({ key: job.state }) };
  vm.createContext(ctx);
  const constants = source.slice(source.indexOf('  const JOB_STAGE_ORDER ='), source.indexOf('  /* R1/R3/R10：'));
  const stages = source.slice(source.indexOf('  function jobStagesHtml(job)'), source.indexOf('  /* 11-18 R2：排队位次'));
  vm.runInContext(`${constants}\n${stages}\nglobalThis.humanize = humanizeFailure; globalThis.stages = jobStagesHtml;`, ctx);
  return ctx;
}

test("backend stage and cause override generic summary and HTTP text", () => {
  const ctx = harness();
  const failure = ctx.humanize({ error_message: "总结生成失败：HTTP 403", checkpoint: "summarizing",
    failure_stage: "transcription", failure_type: "access_denied", failure_reason: "语音识别服务拒绝了本次访问",
    failure_suggestion: "请检查语音识别密钥", error_ref: "E-1129-12345678" });
  assert.equal(failure.stageKey, "transcription");
  assert.match(failure.text, /语音识别服务拒绝/);
  assert.doesNotMatch(failure.text, /更换模型|诊断包|12345678/);
});

test("legacy HTTP 403 uses actual checkpoint instead of assuming summary", () => {
  const ctx = harness();
  assert.equal(ctx.humanize({ error_message: "HTTP 403", checkpoint: "transcribing" }).stageKey, "transcription");
  assert.match(ctx.humanize({ error_message: "总结生成失败：未配置总结模型 API Key" }).reason, /密钥/);
});

test("legacy source private-address failures show an actionable Chinese reason", () => {
  const ctx = harness();
  const failure = ctx.humanize({ error_message: "不允许访问本地或内网地址" });
  assert.equal(failure.stageKey, "source");
  assert.equal(failure.reason, "来源地址解析到了本地或内网地址，已出于安全原因拦截");
  assert.equal(failure.suggestion, "请检查网络代理或虚拟网卡分流规则，关闭域名劫持或更换直连网络后重试");
});

test("unknown structured failures do not guess causes from raw strings", () => {
  const ctx = harness();
  const failure = ctx.humanize({ failure_stage: "source", failure_type: "unknown",
    failure_reason: "暂时无法确定失败原因", failure_suggestion: "请查看诊断详情", error_message: "HTTP 403 chunk" });
  assert.equal(failure.reason, "暂时无法确定失败原因");
  assert.equal(failure.stageKey, "source");
});

test("subtitle fast path stays skipped in both failed and completed jobs", () => {
  const ctx = harness();
  ctx.jobEvents.set("j", ["source", "transcription", "chunking", "summary"].map(stage => ({ stage, progress: 70 })));
  for (const state of ["failed", "completed"]) {
    const html = ctx.stages({ id: "j", state, archive_path: state === "completed" ? "/archive" : null,
      asr_skipped: true, asr_skipped_reason: "subtitle_hit", failure_stage: state === "failed" ? "summary" : null,
      stage_results: { source: "completed", transcription: "skipped", chunking: "completed" } });
    assert.match(html, /is-skipped[^>]*[^]*转写 · 无需执行/);
    assert.doesNotMatch(html, /job-stage__label is-done[^>]*>转写/);
  }
});

test("preflight failure never paints processing stages as completed", () => {
  const ctx = harness();
  ctx.jobEvents.set("j", [{ stage: "queue", state: "failed" }]);
  const html = ctx.stages({ id: "j", state: "failed", failure_stage: "queue", stage_results: {}, asr_skipped: true, error_ref: "E-1129-12345678" });
  assert.doesNotMatch(html, /is-done|is-active|is-skipped/);
  assert.match(html, /错误编号 E-1129-12345678/);
  assert.match(html, /\/jobs\/j\/diagnostics\/export/);
});

test("a later event cannot prove an earlier stage completed", () => {
  const ctx = harness();
  ctx.jobEvents.set("j", [{ stage: "transcription", checkpoint: "transcribing" }, { stage: "summary", checkpoint: "summarizing" }]);
  const html = ctx.stages({ id: "j", state: "failed" });
  assert.doesNotMatch(html, /job-stage__label is-done[^>]*>转写/);
});
