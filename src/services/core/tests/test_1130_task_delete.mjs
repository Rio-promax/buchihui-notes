import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const source = await readFile(new URL("../app/ui/app.js", import.meta.url), "utf8");

test("single task deletion refreshes after cancellation even if DELETE fails", async () => {
  const requests = [];
  const notices = [];
  let refreshes = 0;
  const selectedJobs = new Set(["other"]);
  const context = {
    S: { jobs: [{ id: "task", state: "paused" }], selectedJobs },
    jobsBatchBusy: false,
    jobActionsInFlight: new Map(),
    jobState: (job) => ({ key: job.state }),
    post: async (path) => requests.push(path),
    del: async (path) => {
      requests.push(path);
      throw new Error("DELETE failed");
    },
    syncJobsAfterMutation: async () => {
      refreshes += 1;
      return false;
    },
    $: () => ({}),
    $$: () => [],
    toast: (message) => notices.push(message),
    renderJobsToolbar: () => {},
    renderJobs: () => {},
  };
  const deleteStart = source.indexOf("  async function deleteJobWithState(");
  const deleteEnd = source.indexOf("  async function checkDuplicateJobs(", deleteStart);
  const actionStart = source.indexOf("  async function jobAction(");
  const actionEnd = source.indexOf("  async function loadJobStages(", actionStart);
  vm.createContext(context);
  vm.runInContext(source.slice(deleteStart, deleteEnd) + source.slice(actionStart, actionEnd), context);

  await context.jobAction("delete", "task");

  assert.deepEqual(requests, ["/jobs/task/cancel", "/jobs/task"]);
  assert.deepEqual([...selectedJobs], ["other"]);
  assert.equal(refreshes, 2);
  assert.match(notices.at(-1), /失败 1 项.*列表刷新失败/);
  assert.equal(context.jobsBatchBusy, false);
});
