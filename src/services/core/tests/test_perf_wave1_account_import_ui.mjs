import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const source = await readFile(new URL("../app/ui/app.js", import.meta.url), "utf8");
const start = source.indexOf("  function accountImportCandidateKey(");
const end = source.indexOf("\n  function renderAccountImport()", start);
assert.ok(start >= 0 && end > start, "candidate identity and render signature must remain explicit");
const context = {};
vm.createContext(context);
vm.runInContext(
  `${source.slice(start, end)}\nglobalThis.candidateApi = { accountImportCandidateKey, accountImportCandidateSignature, lockAccountImportCandidateRow };`,
  context,
);

test("A01 scan signature detects same-count status changes and skips unchanged frames", () => {
  const state = {
    source: "favorite",
    step: "scanning",
    onlyNew: false,
    contentType: "",
    selected: new Set(["video-1"]),
    candidates: [
      { candidate_id: "video-1", title: "One", duplicate_status: "new", selectable: true },
      { candidate_id: "video-2", title: "Two", duplicate_status: "new", selectable: true },
    ],
  };
  const initial = context.candidateApi.accountImportCandidateSignature(state);
  const unchanged = context.candidateApi.accountImportCandidateSignature({
    ...state,
    candidates: state.candidates.map((candidate) => ({ ...candidate })),
    selected: new Set(state.selected),
  });
  assert.equal(unchanged, initial);

  state.candidates[1] = { ...state.candidates[1], duplicate_status: "processing", selectable: false };
  const sameCountStatusChange = context.candidateApi.accountImportCandidateSignature(state);
  assert.notEqual(sameCountStatusChange, initial);

  state.selected.delete("video-1");
  assert.notEqual(context.candidateApi.accountImportCandidateSignature(state), sameCountStatusChange);

  state.onlyNew = true;
  assert.notEqual(context.candidateApi.accountImportCandidateSignature(state), sameCountStatusChange);
});

test("successful Bilibili imports immediately lock and update their candidate row", () => {
  for (const [status, label] of [["processing", "导入中"], ["existing", "已存在"]]) {
    const classes = new Set();
    const checkbox = { checked: true, disabled: false };
    const meta = { textContent: "未导入" };
    const row = {
      classList: { add: (name) => classes.add(name) },
      querySelector: (selector) => selector.includes("checkbox") ? checkbox : meta,
    };
    const item = { candidate_id: `candidate-${status}`, selectable: true, duplicate_status: status };
    const state = {
      source: "favorite",
      selected: new Set([item.candidate_id]),
      candidateNodeById: new Map([[item.candidate_id, row]]),
    };

    context.candidateApi.lockAccountImportCandidateRow(state, item);

    assert.equal(item.selectable, false);
    assert.equal(state.selected.has(item.candidate_id), false);
    assert.equal(classes.has("is-disabled"), true);
    assert.equal(checkbox.checked, false);
    assert.equal(checkbox.disabled, true);
    assert.equal(meta.textContent, label);
  }
});
