from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SHELL = (ROOT.parent / "desktop-shell" / "Program.cs").read_text(encoding="utf-8")
UI = (ROOT / "app/ui/app.js").read_text(encoding="utf-8")
HTML = (ROOT / "app/ui/index.html").read_text(encoding="utf-8")


def _section(source: str, start: str, end: str) -> str:
    return source.split(start, 1)[1].split(end, 1)[0]


def test_shell_scan_pause_is_bound_to_the_active_task_and_run():
    assert "PauseFavoritesScan(string taskId, string runId)" in SHELL
    assert "_favoriteScanPauseRequested" in SHELL
    assert '"PAUSED"' in SHELL


def test_shell_routes_task_sync_and_window_modes():
    assert 'action == "sync_import_status"' in SHELL
    assert 'action == "set_window_mode"' in SHELL
    assert 'action == "open_browser"' in SHELL
    assert '"xhs-task-state"' in SHELL


def test_frontend_scan_resume_merges_candidates_by_note_id():
    assert "function mergeXhsCandidates" in UI
    assert "resumeXhsScan" in UI
    assert 'data-act="account-import-task-toggle"' in UI + HTML


def test_frontend_imports_current_note_without_filling_intake():
    assert 'message.action !== "import_current_note"' in UI
    assert 'startXhsLinkImport([message.url], { currentPage: true, settings })' in UI
    assert 'await batch.completionPromise' in UI
    assert 'await requestImportSettings({ showVision: message.media_type === "video" })' in UI
    assert '"read_note_link"' in UI and '"read_note_link"' in SHELL
    assert '"xhs-shell-action-result"' in UI
    assert 'data-intake-tab="link"' in HTML


def test_desktop_shell_has_companion_mode_and_task_locking():
    assert "ShowWithoutActivation" in SHELL
    assert "SyncTaskState" in SHELL
    assert "_view.Enabled" in SHELL


def test_desktop_shell_styles_support_note_copy_and_fill_actions():
    assert "SourceChanged" in SHELL
    assert "NavigationCompleted" in SHELL
    assert "导入当前笔记" in SHELL
    assert "已识别当前笔记" in SHELL


def test_product_chrome_buttons_keep_full_vertical_click_area_and_edge_resize():
    button = _section(SHELL, "private sealed class ProductChromeButton : Button", "protected override void OnPaint")
    layout = _section(SHELL, "private void UpdateProductChromeLayout()", "private void BeginProductWindowDrag")
    assert "public Func<Point, bool> ResizeHitTest;" in button
    assert "message.Msg == WmNcHitTest" in button
    assert "ResizeHitTest(ScreenPointFromMessage(message))" in button
    assert "button.ResizeHitTest = IsProductResizeBorder;" in SHELL
    assert "_productMinimizeButton.SetBounds(0, 0, buttonWidth, buttonPanelHeight);" in layout
    assert "_productMaximizeButton.SetBounds(buttonWidth, 0, buttonWidth, buttonPanelHeight);" in layout
    assert "_productCloseButton.SetBounds(buttonWidth * 2, 0, buttonWidth, buttonPanelHeight);" in layout


def test_xhs_toolbar_fits_actions_and_has_only_one_task_status_line():
    constructor = _section(SHELL, "public XhsLoginForm(", "private static void ConfigureXhsToolbarButton")
    toolbar = _section(SHELL, "var header = new Panel", "_view.Dock = DockStyle.Fill;")
    task_context = _section(SHELL, "private void UpdateTaskContextBar(string status)", "private async Task<XhsSessionResult> RiskOrUnavailableAsync")
    unconfirmed = _section(SHELL, 'case "session_unconfirmed":', 'case "partial":')
    assert constructor.index("AutoScaleDimensions = new SizeF(96F, 96F)") < constructor.index("AutoScaleMode = AutoScaleMode.Dpi")
    assert "_windowStatus.Text = message" in unconfirmed
    assert '_windowHint.Text = "";' in unconfirmed
    assert "Height = 60" in toolbar
    assert "Height = 52" in toolbar
    assert "Height = 44" in toolbar
    assert "_taskProgressStatus" not in SHELL
    assert "_taskProgressStatus.Text" not in task_context


def test_favorite_modal_elapsed_updates_without_repainting_the_modal():
    modal_renderer = _section(UI, "function renderAccountImport(", "function closeAccountImport(")
    progress_renderer = _section(UI, "function renderAccountImportProgress()", "async function importXhsCandidate")
    assert "elapsed.dataset.xhsElapsed" in modal_renderer
    assert 'data-xhs-elapsed' in progress_renderer
    assert 'elapsedNode.textContent = elapsedLabel(modalTask.startedAt)' in progress_renderer
    assert 'setInterval(() => renderAccountImportProgress(), 1000)' in UI


def test_xhs_shell_and_favorite_entry_save_actual_session_results():
    shell_open = _section(UI, 'case "open-xhs-browser":', 'case "account-import-select-visible":')
    account_import = _section(UI, "async function startAccountImport(source)", "function renderAccountImportProgress()")
    scan = _section(UI, "async function startXhsScan(state", "function startXhsAlbumScan(state")
    platform_pane = _section(UI, "function platformPane()", "function asrPane()")
    shell_route = _section(SHELL, 'if (action == "open_browser")', 'if (action != "open_login"')
    shell_message_handler = _section(UI, "async function handleXhsShellMessage(event)", "function pollAccountScan(state")
    assert 'await saveXhsScanSession(result, { phase: "checking_login" })' in shell_open
    assert "await startXhsScan(state)" in account_import
    assert 'conn.status !== "CONNECTED"' not in account_import
    assert '"暂无法确认"' in platform_pane
    assert '"登录已失效"' in platform_pane
    assert "await taskWindow.CheckSessionAsync()" in shell_route
    assert "await finishXhsScanAuthResult(state, task, result)" in scan
    assert 'message.action === "session_checked"' in shell_message_handler


def test_xhs_window_close_cancels_active_task_instead_of_hiding_or_compacting():
    close_handler = _section(SHELL, "private void OnFormClosing(object sender, FormClosingEventArgs args)", "private XhsSessionResult Result(")
    shell_message_handler = _section(UI, "async function handleXhsShellMessage(event)", "function syncXhsTaskStatus(")
    modal = _section(UI, "function renderAccountImport(", "function closeAccountImport(")
    assert 'Action = "cancel_task"' in close_handler
    assert "CancelFavoritesScan(_activeTaskRunId)" in close_handler
    assert "Hide()" not in close_handler
    assert 'message.action === "cancel_task"' in shell_message_handler
    assert "batch.cancelRequested = true" in shell_message_handler
    assert "batch.state.xhsScanTask.cancelled = true" in shell_message_handler
    assert 'taskPhase === "cancelled" ? "已取消"' in modal


def test_cancelled_xhs_responses_cannot_restore_or_continue_the_task():
    progress = _section(UI, "function collectXhsProgress(state, result)", "async function startXhsScan")
    scan = _section(UI, "async function startXhsScan(state", "async function startXhsAlbumScan")
    import_loop = _section(UI, "async function continueAccountImport(batch", "function jobTitle(job)")
    assert "state.xhsScanTask?.cancelled" in progress
    assert "if (task.cancelled) return;" in scan
    assert "if (batch.cancelRequested)" in import_loop
    assert "!batch.cancelRequested && !keepImportBatch && scanTask" in import_loop


def test_login_check_keeps_webview_clickable_and_reauthenticated_scan_restarts_fresh():
    lock_marker = "private static bool IsWebViewLocked(string phase)"
    lock_logic = SHELL.split(lock_marker, 1)[-1].split("private XhsTaskState CurrentTaskState()", 1)[0]
    result_handler = _section(SHELL, "private XhsSessionResult Result(", "private async void CopyCurrentLink")
    scan_auth = _section(SHELL, "public async Task<XhsSessionResult> ScanFavoritesAsync(", "private async Task<XhsSessionResult> ScanFavoriteDirectoryAsync(")
    status_result = _section(UI, "function platformPane()", "function asrPane()")
    retry = _section(UI, "async function checkXhsTaskSession", "async function handleXhsShellMessage")
    task_state = _section(UI, "function applyXhsTaskState(message)", "function syncXhsTaskStatus(batch, phase")
    assert lock_marker in SHELL
    assert 'phase == "checking_login"' not in lock_logic
    assert 'status == "NOT_CONNECTED"' in result_handler
    assert "_view.Enabled = true;" in result_handler
    assert "await IsLoginWallAsync()" in scan_auth
    assert "userWaiter = _userMeWaiter;" in SHELL
    assert '? "session_unconfirmed"' in retry
    assert 'conn.status === "NOT_CONNECTED"' in status_result
    assert '"未连接"' in status_result
    assert "batch.state.xhsScanTask.startedAt = batch.startedAt" in retry
    assert "return resumeXhsScan(batch.state)" in retry
    assert '["needs_login", "session_unconfirmed"].includes(previousPhase)' in task_state
    assert "void resumeXhsScan(batch.state)" in task_state
    assert '"session_checked"' in SHELL


def test_anonymous_pagination_result_unlocks_the_shell_webview():
    finish = _section(SHELL, "private async Task<XhsSessionResult> FinishFavoriteScan(", "private const string NoteDetailScript")
    assert 'reason == "login_required"' in finish
    assert "Result(status, message, sessionInvalidated: true);" in finish


def test_favorite_directory_stops_reading_when_login_wall_appears():
    directory = _section(SHELL, "private async Task<XhsSessionResult> ScanFavoriteDirectoryAsync(", "private async Task<AlbumDirectoryEvidence> ReadFavoriteAlbumsAsync(")
    reader = _section(SHELL, "private async Task<AlbumDirectoryEvidence> ReadFavoriteAlbumsAsync(", "private async Task<XhsSessionResult> ScanFavoriteAlbumAsync(")
    assert "await IsLoginWallAsync()" in directory
    assert directory.index("await IsLoginWallAsync()") < directory.index("await ReadFavoriteAlbumsAsync(requestId)")
    assert "directory.IsLoginRequired" in directory
    assert "IsLoginRequired = true" in reader


def test_album_scan_stops_page_reads_when_login_wall_appears():
    album = _section(SHELL, "private async Task<XhsSessionResult> ScanFavoriteAlbumAsync(", "private async Task<bool> ClickFavoriteAlbumLinkAsync(")
    assert "await IsLoginWallAsync()" in album
    assert "new FavoriteEvidence { IsAnonymous = true }" in album


def test_locked_favorite_response_waits_probe_login_wall_before_timeout():
    helper_marker = "private async Task<T> WaitForResponseOrLoginWallAsync<T>("
    assert helper_marker in SHELL
    helper = _section(SHELL, helper_marker, "private Task<FavoriteEvidence> WaitForFavoriteResponseOrLoginWallAsync(")
    scan = _section(SHELL, "public async Task<XhsSessionResult> ScanFavoritesAsync(", "private async Task<XhsSessionResult> ScanFavoriteDirectoryAsync(")
    album = _section(SHELL, "private async Task<XhsSessionResult> ScanFavoriteAlbumAsync(", "private async Task<bool> ClickFavoriteAlbumLinkAsync(")
    assert "await IsLoginWallAsync()" in helper
    assert "Task.Delay(250)" in helper
    assert "firstWaiter.Task, requestId)" in scan
    assert "nextWaiter.Task, requestId, 5000)" in scan
    assert "waiter.Task, requestId)" in album
    assert "nextWaiter.Task, requestId)" in album
    assert scan.count("WaitForFavoriteResponseOrLoginWallAsync(") == 2
    assert album.count("WaitForFavoriteResponseOrLoginWallAsync(") == 2


def test_unconfirmed_favorite_page_checks_login_wall_before_leaving_scan_loop():
    scan_loop = _section(SHELL, "int idleLimit = 3", "return await FinishFavoriteScan(requestId, page, \"收藏\");")
    assert scan_loop.index("bool loginWall = await IsLoginWallAsync();") < scan_loop.index("!page.IsAuthenticatedBusinessResponse")


def test_album_link_wait_stops_polling_when_login_wall_appears():
    click = _section(SHELL, "private async Task<bool> ClickFavoriteAlbumLinkAsync(", "private static bool TryResolveFavoriteAlbum(")
    assert click.count("await IsLoginWallAsync()") >= 2


def test_account_responses_poll_login_wall_and_return_anonymous_state():
    helper_marker = "private async Task<T> WaitForResponseOrLoginWallAsync<T>("
    assert helper_marker in SHELL
    helper = _section(SHELL, helper_marker, "private Task<FavoriteEvidence> WaitForFavoriteResponseOrLoginWallAsync(")
    check = _section(SHELL, "public async Task<XhsSessionResult> CheckSessionAsync(", "public async Task<XhsSessionResult> ScanFavoritesAsync(")
    scan = _section(SHELL, "public async Task<XhsSessionResult> ScanFavoritesAsync(", "private async Task<XhsSessionResult> ScanFavoriteDirectoryAsync(")
    assert "await IsLoginWallAsync()" in helper
    assert "return loginWallResult();" in helper
    assert "WaitForResponseOrLoginWallAsync(" in check
    assert "_userMeWaiter.Task" in check
    assert "WaitForResponseOrLoginWallAsync(" in scan
    assert "_userMeWaiter.Task" in scan


def test_connection_check_confirms_account_without_loading_favorites():
    check = _section(SHELL, "public async Task<XhsSessionResult> CheckSessionAsync(", "public async Task<XhsSessionResult> ScanFavoritesAsync(")
    scan = _section(SHELL, "public async Task<XhsSessionResult> ScanFavoritesAsync(", "private async Task<XhsSessionResult> ScanFavoriteDirectoryAsync(")
    assert check.index("if (user.IsAnonymous)") < check.index('return Result("CONNECTED"')
    assert check.index("if (!user.HasUserId") < check.index('return Result("CONNECTED"')
    assert "_favoriteWaiter" not in check
    assert "tab=fav" not in check
    assert "IsAuthenticatedBusinessResponse" in scan


def test_connection_check_reads_account_response_when_navigation_does_not_complete():
    check = _section(SHELL, "public async Task<XhsSessionResult> CheckSessionAsync(", "public async Task<XhsSessionResult> ScanFavoritesAsync(")
    before_account_response, after_account_response = check.split("UserMeEvidence user = await", 1)
    assert "if (!loaded)" not in before_account_response
    assert "RiskOrUnavailableAsync" not in before_account_response
    assert "if (user == null)" in after_account_response
    assert "RiskOrUnavailableAsync(loaded" in after_account_response


def test_locked_navigation_waits_probe_login_wall_and_callers_classify_it():
    navigation = _section(SHELL, "private async Task<bool> NavigateAndWaitAsync(", "private async Task<T> WaitForResponseOrLoginWallAsync<T>(")
    check = _section(SHELL, "public async Task<XhsSessionResult> CheckSessionAsync(", "public async Task<XhsSessionResult> ScanFavoritesAsync(")
    scan = _section(SHELL, "public async Task<XhsSessionResult> ScanFavoritesAsync(", "private async Task<XhsSessionResult> ScanFavoriteDirectoryAsync(")
    directory = _section(SHELL, "private async Task<XhsSessionResult> ScanFavoriteDirectoryAsync(", "private async Task<AlbumDirectoryEvidence> ReadFavoriteAlbumsAsync(")
    album = _section(SHELL, "private async Task<XhsSessionResult> ScanFavoriteAlbumAsync(", "private async Task<bool> ClickFavoriteAlbumLinkAsync(")
    assert "pollLoginWall" in navigation
    assert "await IsLoginWallAsync()" in navigation
    assert "NavigateAndWaitAsync(ExploreUrl, pollLoginWall: true)" in check
    assert scan.count("pollLoginWall: true") >= 2
    assert "pollLoginWall: true" in directory
    assert "pollLoginWall: true" in album
    assert check.count('Result("NOT_CONNECTED"') >= 2
    assert scan.count('Result("NOT_CONNECTED"') >= 2
    assert 'Result("NOT_CONNECTED"' in directory


def test_favorite_dom_reads_stop_before_merging_after_login_wall():
    reader = _section(SHELL, "private async Task<List<XhsFavoriteCandidate>> ReadFavoriteNotesFromDomAsync(", "private void MergeFavoriteCandidates(")
    scan = _section(SHELL, "public async Task<XhsSessionResult> ScanFavoritesAsync(", "private async Task<XhsSessionResult> ScanFavoriteDirectoryAsync(")
    scan_loop = _section(SHELL, "while (page.HasMore && !_favoriteScanCancelled", "return await FinishFavoriteScan(requestId, page, \"收藏\");")
    assert "await IsLoginWallAsync()" in reader
    assert scan.index("List<XhsFavoriteCandidate> domFirst = await ReadFavoriteNotesFromDomAsync") < scan.index("if (await IsLoginWallAsync())", scan.index("List<XhsFavoriteCandidate> domFirst = await ReadFavoriteNotesFromDomAsync"))
    assert scan_loop.count("await IsLoginWallAsync()") >= 2
