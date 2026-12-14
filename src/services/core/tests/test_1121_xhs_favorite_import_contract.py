"""11-21 小红书收藏导入链路的源码接线契约。

真实 WebView 登录页与逐条导入仍需人工验收；这里防止候选链接、正文校验、
失败分层与重试状态在后续改动中退回旧行为。
"""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SHELL = (ROOT.parent / "desktop-shell" / "Program.cs").read_text(encoding="utf-8")
JS = (ROOT / "app" / "ui" / "app.js").read_text(encoding="utf-8")


def _section(source: str, start: str, end: str) -> str:
    return source.split(start, 1)[1].split(end, 1)[0]


def test_favorite_page_keeps_original_token_source_and_dom_url_wins():
    """响应不得伪造 pc_collect；同 ID 的 DOM href 覆盖响应候选。"""
    assert "xsec_source=pc_collect" not in SHELL
    parser = _section(
        SHELL,
        "private static FavoriteEvidence ParseFavoritePage(",
        "private static FavoriteEvidence ParseBoardFavoritePage(",
    )
    assert 'FirstString(note, "xsec_source", "xsecSource")' in parser
    assert "FirstString(source, \"xsec_source\", \"xsecSource\")" in parser
    assert "MergeFavoriteCandidatesLocked(evidence.Candidates);" in SHELL
    merge = _section(
        SHELL,
        "private void MergeFavoriteCandidatesLocked(",
        "private async Task<string> ProbeFavoritePageAsync(",
    )
    assert "candidate.HasOriginalDomUrl" in merge
    assert "_favoriteScanCandidates[existingIndex] = candidate;" in merge
    assert "HasOriginalDomUrl = hasOriginalDomUrl" in SHELL


def test_note_read_waits_for_nonempty_body_matching_requested_id():
    """壳只在正文非空且笔记 ID 与所请求链接一致时返回成功。"""
    parser = _section(
        SHELL,
        "private async Task<(\n            XhsNoteDetail Note,",
        "private const string FavoriteNoteDomScript =",
    )
    assert 'return (null, "body_empty", titleValuePresent, false,' in parser
    assert "string.Equals(id, noteId, StringComparison.Ordinal)" in parser
    assert "if (string.IsNullOrWhiteSpace(id)) id = noteId;" not in parser
    script = _section(
        SHELL,
        "private const string NoteDetailScript =",
        "public async Task<XhsSessionResult> ReadNoteAsync(",
    )
    assert "targetId" in script and "entryId" in script
    assert "entryId !== targetId" in script
    assert "matchedId || targetId" not in script
    read = _section(
        SHELL,
        "public async Task<XhsSessionResult> ReadNoteAsync(",
        "private async Task<(\n            XhsNoteDetail Note,",
    )
    assert "attempt < 10" in read
    assert "ReadNoteFromPageAsync(noteId, url, trace)" in read


def test_note_read_uses_the_scanned_favorite_scope_and_native_card():
    submit = _section(JS, "async function importXhsCandidate(", "/* ------------------------- 图二：任务")
    assert 'scope: state.activeAlbumId ? "album" : "notes"' in submit
    assert "albumId: state.activeAlbumId || null" in submit

    assert (
        "xhsOperationId, requestId, noteUrl, noteScope, noteAlbumId" in SHELL
    )
    read = _section(
        SHELL,
        "public async Task<XhsSessionResult> ReadNoteAsync(",
        "private async Task<(\n            XhsNoteDetail Note,",
    )
    assert "_favoriteScanScope" in read
    assert "_favoriteScanAlbumId" in read
    assert "_favoriteScanIds.Contains(noteId)" in read
    assert "OpenFavoriteNoteAsync(noteId" in read
    assert "RestoreFavoriteListAsync(" in read
    assert "NavigateAndWaitAsync(url)" not in read


def test_note_read_restores_the_favorite_list_after_opening_detail():
    assert "CaptureFavoriteListStateScript" in SHELL
    assert "RestoreFavoriteListStateScript" in SHELL
    assert "private async Task<bool> RestoreFavoriteListAsync(" in SHELL
    assert "_favoriteScanCollectionUrl" in SHELL
    assert "CoreWebView2.GoBack" in SHELL or "_core.GoBack()" in SHELL


def test_native_card_read_restores_the_pre_search_list_position_if_card_is_missing():
    read = _section(
        SHELL,
        "public async Task<XhsSessionResult> ReadNoteAsync(",
        "private async Task<bool> EnsureFavoriteCollectionAsync(",
    )
    assert "string originalListState = null;" in read
    assert "originalListState = await CaptureFavoriteListStateAsync();" in read
    assert read.index("originalListState = await CaptureFavoriteListStateAsync()") < read.index("OpenFavoriteNoteAsync(noteId")
    assert "if (string.IsNullOrWhiteSpace(listState))" in read
    assert "RestoreFavoriteListAsync(scope, collectionUrl, originalListState)" in read
    assert "_favoriteReadCandidateIndex = -1;" in read
    restore_at = read.index("bool restored = await RestoreFavoriteListAsync(scope, collectionUrl, listState);")
    note_at = read.index("if (note == null)", restore_at)
    restore_result = read[restore_at:note_at]
    assert "Trace.LogAlways(trace + \" event=restore ok=\" + restored);" in restore_result
    assert "_favoriteReadCandidateIndex = -1;" in restore_result
    assert 'return new XhsSessionResult("REAUTH_REQUIRED", "笔记读取后未能恢复原收藏列表")' not in restore_result


def test_note_body_is_read_only_from_a_visible_detail_card():
    parser = _section(
        SHELL,
        "private async Task<(\n            XhsNoteDetail Note,",
        "private const string FavoriteNoteDomScript =",
    )
    assert "ExecuteScriptAsync(FavoriteNoteDetailVisibleScript)" in parser
    assert "if (!detailVisible)" in parser
    assert 'return (null, "detail_not_observed", null, null, null, null);' in parser
    assert parser.index("FavoriteNoteDetailVisibleScript") < parser.index("ExecuteScriptAsync(script)")


def test_empty_body_note_returns_media_only_after_matching_target_identity():
    parser = _section(
        SHELL,
        "private async Task<(\n            XhsNoteDetail Note,",
        "private const string FavoriteNoteDomScript =",
    )
    media_gate = "if (!bodyPresent && !imagesValuePresent && !videoValuePresent)"
    assert parser.index("if (!idMatches)") < parser.index(media_gate)
    assert 'return (null, "body_empty"' in parser
    assert parser.index(media_gate) < parser.index("return (new XhsNoteDetail")
    assert "Text = text," in parser


def test_album_collection_can_be_reopened_without_a_scan_request():
    helper = _section(
        SHELL,
        "private async Task<bool> ClickFavoriteAlbumLinkAsync(",
        "private static bool TryResolveFavoriteAlbum(",
    )
    assert helper.count("requestId == null || !FavoriteScanCancelled(requestId)") == 2


def test_detail_close_sends_only_one_bubbling_escape_event():
    close = _section(
        SHELL,
        "private const string CloseFavoriteNoteDetailScript =",
        "public async Task<XhsSessionResult> ReadNoteAsync(",
    )
    assert "document.dispatchEvent(new KeyboardEvent('keydown'" in close
    assert "window.dispatchEvent" not in close


def test_note_read_diagnostics_report_route_identity_and_body_status_only():
    probe = _section(
        SHELL,
        "private const string FavoriteNoteDetailVisibleScript =",
        "private const string CloseFavoriteNoteDetailScript =",
    )
    assert "routeType" in probe
    assert "titleVisible" in probe and "bodyVisible" in probe
    assert "location.href" not in probe

    parser = _section(
        SHELL,
        "private async Task<(\n            XhsNoteDetail Note,",
        "private const string FavoriteNoteDomScript =",
    )
    assert "route=" in parser and "id_match=" in parser and "body_present=" in parser
    assert "Trace.XhsId(id)" not in parser
    read = _section(
        SHELL,
        "public async Task<XhsSessionResult> ReadNoteAsync(",
        "private async Task<bool> EnsureFavoriteCollectionAsync(",
    )
    assert "event=restore" in read
    assert "Trace.XhsId(noteId)" not in read and "Trace.XhsId(albumId)" not in read


def test_read_failures_expose_only_confirmed_short_label_observations():
    link = _section(
        SHELL,
        "public async Task<XhsSessionResult> ReadNoteLinkAsync(",
        "public async Task<XhsSessionResult> ReadNoteAsync(",
    )
    read = _section(
        SHELL,
        "public async Task<XhsSessionResult> ReadNoteAsync(",
        "private async Task<bool> EnsureFavoriteCollectionAsync(",
    )
    parser_name = SHELL.index(
        "ReadNoteFromPageAsync(", SHELL.index("private async Task<XhsSessionResult> FavoriteReadInterventionAsync(")
    )
    parser_start = SHELL.rfind("private async Task<", 0, parser_name)
    parser_end = SHELL.index("private const string FavoriteNoteDomScript =", parser_start)
    parser = SHELL[parser_start:parser_end]
    opener_name = SHELL.index(
        "OpenFavoriteNoteAsync(", SHELL.index("private async Task<bool> EnsureFavoriteCollectionAsync(")
    )
    opener_start = SHELL.rfind("private async Task<", 0, opener_name)
    opener_end = SHELL.index("private async Task<string> CaptureFavoriteListStateAsync(", opener_name)
    opener = SHELL[opener_start:opener_end]

    assert 'observation = "scope_invalid";' in read
    assert 'observation = useCardNotFound ? "card_not_found"' in read
    assert ': "note_open_failed";' in read
    assert "cardSearch.CardFound == false" in read
    assert "confirmedCardNotFound && listRestored" in read
    assert 'return (null, "identity_mismatch"' in parser
    assert 'return (null, "body_empty"' in parser
    assert 'if (!bodyPresent && !imagesValuePresent && !videoValuePresent)' in parser
    assert "return (null, false)" in opener
    assert "targetHttpStatus" in link
    assert "statusCode == 403 || statusCode == 404" in link
    assert "&& noteLink" in link
    assert "TryGetXhsNoteRoute(failedTarget" in link


def test_body_empty_observation_is_preserved_for_link_and_deep_favorite_reads():
    link = _section(
        SHELL,
        "public async Task<XhsSessionResult> ReadNoteLinkAsync(",
        "public async Task<XhsSessionResult> ReadNoteAsync(",
    )
    favorite = _section(
        SHELL,
        "public async Task<XhsSessionResult> ReadNoteAsync(",
        "private async Task<bool> EnsureFavoriteCollectionAsync(",
    )

    assert 'observation == "body_empty"' in link
    assert "已打开目标笔记，但未读到正文" in link
    assert "已打开目标笔记，但读取失败" in link
    assert 'detailObservation == "body_empty"' in favorite
    assert 'observation: bodyEmpty ? "body_empty" : "direct_link_unobserved"' in favorite
    assert "深处笔记未读到正文" in favorite


def test_media_only_xhs_detail_reports_actual_body_presence():
    parser = _section(
        SHELL,
        "private async Task<(\n            XhsNoteDetail Note,",
        "private const string FavoriteNoteDomScript",
    )
    media_success = parser.split("return (new XhsNoteDetail", 1)[1]

    assert '"body_verified", titleValuePresent, bodyPresent,' in media_success


def test_xhs_import_errors_are_separate_and_failed_items_remain_retryable():
    """壳读取与后端建单错误分别标记；失败项保留勾选，成功项可退出。"""
    renderer = _section(JS, "function renderAccountImport(", "function closeAccountImport()")
    assert "item.importError" in renderer
    assert "item.importError.stage" in renderer
    submit = _section(JS, "async function importXhsCandidate(", "/* ------------------------- 图二：任务")
    row_lock = _section(JS, "function lockAccountImportCandidateRow(", "function renderAccountImport(")
    assert "笔记读取失败" in submit
    assert "本地导入失败" in submit
    assert "lockAccountImportCandidateRow(state, sourceItem)" in submit
    assert "state.selected.delete(id)" in row_lock
    assert "if (batch.failures.length)" in submit
    assert "await post(\"/imports/bilibili/scans/confirm\"" in submit


def test_empty_favorite_page_does_not_close_the_scan_before_real_pages():
    """收藏页会先回预取空页：空页只作一轮宽限，后到的 has_more=true 必须推翻末页判定。"""
    scan = _section(
        SHELL,
        "public async Task<XhsSessionResult> ScanFavoritesAsync(",
        "private async Task<XhsSessionResult> FinishFavoriteScan(",
    )
    assert "firstPage.IsEmptyPage && !firstPage.HasMore" in scan
    assert "emptyPageGrace" in scan
    assert "_favoriteLastPage != null && !_favoriteLastPage.IsEmptyPage" in scan
    assert 'state=" + scrollState' in scan

    response = _section(
        SHELL,
        "private async void OnResponseReceived(",
        "private bool IsCurrentFavoritePage(",
    )
    assert "if (evidence.IsAuthenticatedBusinessResponse && evidence.HasMore)" in response
    assert "_favoriteLastPage = null;" in response

    parser = _section(
        SHELL,
        "private static FavoriteEvidence ParseFavoritePage(",
        "private static FavoriteEvidence ParseBoardFavoritePage(",
    )
    assert "IsEmptyPage = status == 200 && hasNotes && notes.GetArrayLength() == 0," in parser


def test_favorite_scan_renders_candidates_while_still_reading():
    """读取中就把已拿到的候选画出来，并且只追加新条目，避免整体重绘清掉滚动位置。"""
    renderer = _section(JS, "function renderAccountImport(", "function closeAccountImport()")
    assert 'state.step === "candidates" || (state.step === "scanning" && allCandidates.length)' in renderer
    assert 'body.querySelector(".account-import__list")' in renderer
    assert 'insertAdjacentHTML("beforeend"' in renderer
    assert 'data-candidate-id="${esc(id)}"' in renderer


def test_album_scan_observes_first_page_dom_before_waiting_for_api_response():
    album = _section(
        SHELL,
        "private async Task<XhsSessionResult> ScanFavoriteAlbumAsync(",
        "private async Task<bool> ClickFavoriteAlbumLinkAsync(",
    )
    dom_read = album.index("ReadFavoriteNotesFromDomAsync(requestId, false)")
    api_wait = album.index("WaitForFavoriteResponseOrLoginWallAsync(waiter.Task, requestId)")
    assert dom_read < api_wait
    assert "MergeFavoriteCandidates(domFirst)" in album


def test_incomplete_dom_url_does_not_replace_existing_direct_access_url():
    merge = _section(
        SHELL,
        "private void MergeFavoriteCandidatesLocked(",
        "private void ApplyObservedXsecSourceLocked(",
    )
    assert "candidateHasDirectLink" in merge
    assert "previousHasDirectLink" in merge
    assert "candidateHasDirectLink || !previousHasDirectLink" in merge


def test_fallback_reads_map_http_login_and_risk_status_for_notes_and_albums():
    intervention = _section(
        SHELL,
        "private async Task<XhsSessionResult> FavoriteReadInterventionAsync(",
        "private async Task<bool> EnsureFavoriteCollectionAsync(",
    )
    assert "httpStatus == 401 || httpStatus == 403" in intervention
    assert "httpStatus == 412 || httpStatus == 429" in intervention

    ensure = _section(
        SHELL,
        "private async Task<bool> EnsureFavoriteCollectionAsync(",
        "private bool IsExpectedFavoriteCollectionPage(",
    )
    assert "NavigateAndWaitAsync(collectionUrl, onHttpStatus: observeHttpStatus)" in ensure
    assert "ClickFavoriteAlbumLinkAsync(collectionUrl, album.AbsolutePath, null, observeHttpStatus)" in ensure

    click = _section(
        SHELL,
        "private async Task<bool> ClickFavoriteAlbumLinkAsync(",
        "private static bool TryResolveFavoriteAlbum(",
    )
    assert "Action<int> onHttpStatus" in click
    assert "onHttpStatus?.Invoke" in click

    read = _section(
        SHELL,
        "public async Task<XhsSessionResult> ReadNoteAsync(",
        "private async Task<(\n            XhsNoteDetail Note,",
    )
    assert "statusCode == 401 || statusCode == 403 && !targetRouteMatches" in read
    assert "collectionStatusCode" in read
    assert "httpStatus: collectionStatusCode" in read


def test_favorite_scan_reads_dom_only_when_the_page_api_did_not_return_candidates():
    scan = _section(
        SHELL,
        "public async Task<XhsSessionResult> ScanFavoritesAsync(",
        "private async Task<XhsSessionResult> FinishFavoriteScan(",
    )
    assert "if (nextPage == null || nextPage.IsEmptyPage)" in scan
    assert "ReadFavoriteNotesFromDomAsync(requestId, false)" in scan

def test_favorite_import_pauses_on_explicit_verification():
    read = _section(
        SHELL,
        "public async Task<XhsSessionResult> ReadNoteAsync(",
        "private async Task<bool> EnsureFavoriteCollectionAsync(",
    )
    assert 'if (observation == "phone_qr_prompt")' in SHELL
    assert 'new XhsSessionResult("PHONE_QR_PROMPT"' in SHELL
    assert "FavoriteReadInterventionAsync(detailObservation)" in read
    assert 'error.status = result.status' in JS
    submit = _section(JS, "async function submitAccountImport()", "function jobTitle(job)")
    assert '["VERIFY_REQUIRED", "RISK_CONTROLLED"].includes(error.status)' in submit
    assert 'batch.phase = "needs_verification"' in submit
    assert 'function checkXhsTaskSession' in JS
    verification = submit.split("if (needsVerification) {", 1)[1].split("batch.failures.push", 1)[0]
    assert "break;" in verification
    assert "batch.nextIndex += 1;" not in verification


def test_favorite_scan_keeps_dom_tokens_and_uses_progress_deltas():
    dom_script = _section(
        SHELL,
        "private const string FavoriteNoteDomScript =",
        "private const string FavoriteNoteDetailVisibleScript =",
    )
    assert "xsecSource" in dom_script and "xsec_source" in dom_script
    parser = _section(
        SHELL,
        "private static FavoriteEvidence ParseFavoritePage(",
        "private static FavoriteEvidence ParseBoardFavoritePage(",
    )
    assert 'FirstString(note, "xsec_token", "xsecToken")' in parser
    merge = _section(
        SHELL,
        "private void MergeFavoriteCandidatesLocked(",
        "private void ApplyObservedXsecSourceLocked(",
    )
    assert "candidate.HasOriginalDomUrl" in merge
    assert "_favoriteScanPendingDelta.Add(candidate)" in merge
    delta = _section(
        SHELL,
        "private IReadOnlyList<XhsFavoriteCandidate> TakeFavoriteScanProgressDelta()",
        "private static string BuildFavoriteNoteUrl(",
    )
    assert "_favoriteScanPendingDelta.Count < 30" in delta
    assert "now - _favoriteScanProgressLastSentAt < 800" in delta
