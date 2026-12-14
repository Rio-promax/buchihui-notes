from pathlib import Path


def _section(source: str, start: str, end: str) -> str:
    return source.split(start, 1)[1].split(end, 1)[0]


def test_bilibili_confirm_uses_frozen_settings_and_per_item_idempotency_key() -> None:
    root = Path(__file__).resolve().parents[1]
    script = (root / "app" / "ui" / "app.js").read_text(encoding="utf-8")
    submit = _section(
        script,
        "async function submitAccountImport()",
        "async function reconcileBilibiliUnknown(",
    )
    loop = _section(
        submit,
        "const runBilibiliBatch = async (batch) => {",
        "if (canResume) return runBilibiliBatch(currentBatch);",
    )

    assert "await requestImportSettings(" in submit
    assert "settings: Object.freeze({ ...settings })" in submit
    assert "item.submissionItemId ||= xhsOperationId()" in loop
    assert "submission_item_id: item.submissionItemId" in loop
    assert "...batch.settings" in loop
    assert "candidate_ids: candidateIds" not in submit


def test_current_note_shell_ack_waits_for_import_result_and_page_invalidation() -> None:
    root = Path(__file__).resolve().parents[1]
    script = (root / "app" / "ui" / "app.js").read_text(encoding="utf-8")
    shell = _section(
        script,
        "async function handleXhsShellMessage(event)",
        "function pollAccountScan(state",
    )

    assert "pendingCurrentNoteRequestId" in shell
    assert 'await requestImportSettings({ showVision: message.media_type === "video" })' in shell
    assert "startXhsLinkImport([message.url], { currentPage: true, settings })" in shell
    assert "await batch.completionPromise" in shell
    assert '["queued", "existing"].includes(batch.items[0]?.status)' in shell
    assert 'message.action === "invalidate_import_current_note"' in shell
    assert "finishImportSettings(false)" in shell


def test_desktop_shell_reports_note_media_type_and_invalidates_stale_import() -> None:
    root = Path(__file__).resolve().parents[3]
    shell = (root / "services" / "desktop-shell" / "Program.cs").read_text(encoding="utf-8")
    detail = _section(shell, "internal sealed class XhsNoteDetail", "internal sealed class XhsFavoriteCandidate")
    serializer = _section(shell, "note = result.Note == null ? null : new", "if (action == \"sync_import_status\")")
    reader = _section(shell, "private async Task<(\n            XhsNoteDetail Note,", "private const string FavoriteNoteDomScript")
    page_update = _section(shell, "private void UpdateCurrentPageActions()", "private static bool IsSupportedNoteUrl")

    assert "public string MediaType { get; set; }" in detail
    assert "media_type = result.Note.MediaType" in serializer
    assert 'MediaType = videoValuePresent ? "video" : imagesValuePresent ? "image" : "article"' in reader
    assert 'Action = "invalidate_import_current_note"' in page_update
    assert "_pendingShellActions.Remove" in page_update
