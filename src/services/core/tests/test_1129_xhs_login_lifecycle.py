"""Execute the shell's C# routing/closing code with a controlled WebView boundary.

No browser/account is needed: real dispatch and lifecycle methods are compiled,
while session results and slow responses are supplied by the boundary double.
"""
import re
import shutil
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT.parent / "desktop-shell/Program.cs"
DESKTOP_SOURCE = ROOT.parent / "desktop-shell/ZhihuLoginForm.cs"
HOST_SOURCE = ROOT.parent / "desktop-shell/ProductHost.cs"


def dotnet_executable():
    preferred = Path(r"C:\Program Files\dotnet\dotnet.exe")
    if preferred.exists():
        return str(preferred)
    return shutil.which("dotnet")


def section(source, start, end):
    return source.split(start, 1)[1].split(end, 1)[0]


def test_login_window_routes_and_close_paths(tmp_path):
    source = SOURCE.read_text(encoding="utf-8")
    route = 'if (action == "set_window_mode" || action == "open_browser")' + section(
        source, 'if (action == "set_window_mode" || action == "open_browser")',
        "                    SendProductMessage(requestId, result);",
    ) + "SendProductMessage(requestId, result);"
    close = "private async void OnXhsLoginUserRequestedClose" + section(
        source, "private async void OnXhsLoginUserRequestedClose", "private void SendProductMessage(",
    )
    child_close = "private void OnFormClosing" + section(
        source, "private void OnFormClosing", "private XhsSessionResult Result(",
    )
    session_check = "public async Task<XhsSessionResult> CheckSessionAsync" + section(
        source, "public async Task<XhsSessionResult> CheckSessionAsync", "public async Task<XhsSessionResult> ScanFavoritesAsync",
    )
    wiring = section(source, "private async Task<XhsLoginForm> EnsureXhsLoginFormAsync", "await _xhsLoginForm.InitializeAsync")
    closed_subscription = "\n".join(re.findall(r"_xhsLoginForm\.FormClosed \+= [^;]+;", wiring))
    zhihu_wiring = section(source, "private async Task<ZhihuLoginForm> EnsureZhihuLoginFormAsync", "await _zhihuLoginForm.InitializeAsync")
    zhihu_closed_subscription = "\n".join(re.findall(r"_zhihuLoginForm\.FormClosed \+= [^;]+;", zhihu_wiring))
    zhihu_close = "private async void OnZhihuLoginUserRequestedClose" + section(
        source, "private async void OnZhihuLoginUserRequestedClose", "private void SendZhihuMessage(",
    )
    zhihu_source = DESKTOP_SOURCE.read_text(encoding="utf-8")
    recheck = "private async void OnRecheckClicked" + section(
        zhihu_source, "private async void OnRecheckClicked", "public async Task<ZhihuOperationResult> ScanFavoritesAsync",
    )
    runner = HARNESS.replace("/*ROUTE*/", route).replace("/*CLOSE*/", close).replace("/*CHILD_CLOSE*/", child_close)
    runner = runner.replace("/*SESSION_CHECK*/", session_check).replace("/*CLOSED_SUBSCRIPTION*/", closed_subscription)
    runner = runner.replace("/*ZHIHU_CLOSE*/", zhihu_close).replace("/*ZHIHU_CLOSED_SUBSCRIPTION*/", zhihu_closed_subscription)
    runner = runner.replace("/*RECHECK_HANDLER*/", recheck)
    (tmp_path / "Program.cs").write_text(runner, encoding="utf-8")
    (tmp_path / "Lifecycle.csproj").write_text(
        '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><OutputType>Exe</OutputType>'
        '<TargetFramework>net10.0</TargetFramework><ImplicitUsings>enable</ImplicitUsings>'
        '</PropertyGroup></Project>', encoding="utf-8",
    )
    executable = dotnet_executable()
    assert executable, "C# lifecycle checks require a .NET SDK"
    result = subprocess.run(
        [executable, "run", "--project", str(tmp_path / "Lifecycle.csproj"), "--verbosity", "quiet"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS 26 lifecycle scenarios" in result.stdout


def test_product_host_meta_entrypoint_port_and_cancellation_contract(tmp_path):
    source = HOST_SOURCE.read_text(encoding="utf-8")
    assert "int backendPid = proc.Id;" in source
    assert "proc.Exited += (_, _) => RecordBackendExit(proc, backendPid);" in source
    helpers = "private static bool HasRequiredMetaContract" + section(
        source, "private static bool HasRequiredMetaContract", "public static string ExportDiagnosticsToDesktop",
    )
    harness = PRODUCT_HOST_HARNESS.replace("/*HOST_HELPERS*/", helpers)
    (tmp_path / "Program.cs").write_text(harness, encoding="utf-8")
    (tmp_path / "ProductHostChecks.csproj").write_text(
        '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><OutputType>Exe</OutputType>'
        '<TargetFramework>net10.0</TargetFramework><ImplicitUsings>enable</ImplicitUsings>'
        '</PropertyGroup></Project>', encoding="utf-8",
    )
    executable = dotnet_executable()
    assert executable, "C# lifecycle checks require a .NET SDK"
    result = subprocess.run(
        [executable, "run", "--project", str(tmp_path / "ProductHostChecks.csproj"), "--verbosity", "quiet"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS ProductHost probe contracts" in result.stdout


HARNESS = r'''
using System.Text.Json;

enum CloseReason { None, UserClosing, FormOwnerClosing }
class XhsSessionResult {
    public string Status, Message, BrowserProfile;
    public bool SessionInvalidated;
    public List<object> Candidates = null, Albums = null;
    public XhsSessionResult(string status, string message, string browserProfile = null, bool sessionInvalidated = false) {
        Status = status; Message = message; BrowserProfile = browserProfile; SessionInvalidated = sessionInvalidated;
    }
}
class FormClosingEventArgs : EventArgs { public bool Cancel; public CloseReason CloseReason = CloseReason.UserClosing; }
class FormClosedEventArgs : EventArgs { }
class XhsShellActionRequest { public string Action, RequestId, TaskId, RunId; }
static class Trace { public static void LogAlways(string value) {} }

class XhsLoginForm {
    public bool IsDisposed, Visible, _shuttingDown, HasConfirmedSession;
    public string BrowserProfile = "profile";
    public string _activeTaskId, _taskPhase = "browsing", _activeTaskRunId;
    public int Scans, Reads, Checks, Cancels;
    public bool PreservedPage, Retracted;
    public string Status = "CONNECTED";
    public bool CheckThrows;
    public TaskCompletionSource<XhsSessionResult> SlowCheck;
    public TaskCompletionSource Closed = new();
    public event EventHandler UserRequestedClose, FormClosed;
    public event Action<XhsShellActionRequest> ShellActionRequested;
    public void SetWindowMode(string mode) { Retracted = mode == "retracted"; }
    public Task WaitForIdleBeforeCloseAsync(int timeoutMilliseconds = 2000) => Task.CompletedTask;
    public Task<XhsSessionResult> CheckSessionAsync(bool preserveCurrentPage = false) {
        Checks++; PreservedPage = preserveCurrentPage;
        if (CheckThrows) throw new InvalidOperationException("session failed");
        return SlowCheck?.Task ?? Task.FromResult(new XhsSessionResult(Status, "session"));
    }
    public Task<XhsSessionResult> CheckSessionCurrentAsync() => CheckSessionAsync(preserveCurrentPage: true);
    public Task<XhsSessionResult> ScanFavoritesAsync(string id, string task, string scope, string album) {
        Scans++; return Task.FromResult(new XhsSessionResult("CONNECTED", "scanned"));
    }
    public Task<XhsSessionResult> ReadNoteLinkAsync(string op, string request, string url, bool current, bool verifyRecovery = false) {
        Reads++; return Task.FromResult(new XhsSessionResult("CONNECTED", "read"));
    }
    public Task<XhsSessionResult> ReadNoteAsync(string op, string request, string url, string scope, string album) => ReadNoteLinkAsync(op, request, url, false, false);
    public Task<XhsSessionResult> ClearCookiesAndVerifyAsync() => Task.FromResult(new XhsSessionResult("NOT_CONNECTED", "cleared"));
    public void CancelFavoritesScan(string id) { Cancels++; }
    public void CloseForShutdown() { _shuttingDown = true; IsDisposed = true; FormClosed?.Invoke(this, EventArgs.Empty); Closed.TrySetResult(); }
    public void UserClose() { var args = new FormClosingEventArgs(); OnFormClosing(this, args); if (!args.Cancel) CloseForShutdown(); }
    public FormClosingEventArgs SimulateClose(CloseReason reason) { var args = new FormClosingEventArgs { CloseReason = reason }; OnFormClosing(this, args); return args; }
    /*CHILD_CLOSE*/
}

class ZhihuOperationResult {
    public string Status, Message;
    public string BrowserProfile;
    public bool SessionInvalidated;
}
class ZhihuLoginForm {
    public bool IsDisposed;
    public int Checks;
    public bool CheckThrows;
    public TaskCompletionSource<ZhihuOperationResult> SlowCheck;
    public TaskCompletionSource Closed = new();
    public event EventHandler UserRequestedClose;
    public event EventHandler<FormClosedEventArgs> FormClosed;
    public Task<ZhihuOperationResult> CheckSessionAsync() {
        Checks++;
        if (CheckThrows) throw new InvalidOperationException("session failed");
        return SlowCheck?.Task ?? Task.FromResult(new ZhihuOperationResult {Status="CONNECTED", Message="session"});
    }
    public void UserClose() => UserRequestedClose?.Invoke(this, EventArgs.Empty);
    public void CloseForShutdown() {
        if (IsDisposed) return;
        IsDisposed = true;
        FormClosed?.Invoke(this, new FormClosedEventArgs());
        Closed.TrySetResult();
    }
}

class Shell {
    public XhsLoginForm _xhsLoginForm = new();
    public string _pendingLoginRequestId = "login", _pendingZhihuLoginRequestId;
    public bool _closingProduct, _closingXhsLogin;
    public ZhihuLoginForm _zhihuLoginForm, _closingZhihuLoginForm;
    readonly Dictionary<string, bool> _xhsLoginScanCancellations = new();
    public List<(string Id, XhsSessionResult Result)> Messages = new();
    public List<(string Id, ZhihuOperationResult Result)> ZhihuMessages = new();
    public Shell() {
        _xhsLoginForm.UserRequestedClose += OnXhsLoginUserRequestedClose;
        /*CLOSED_SUBSCRIPTION*/
    }
    Task<XhsLoginForm> EnsureXhsLoginFormAsync(bool openHome = true) => Task.FromResult(_xhsLoginForm);
    void ShowXhsWindow(XhsLoginForm login, string mode = "full") { login.Visible = true; }
    void SendProductMessage(string id, XhsSessionResult result) { Messages.Add((id, result)); }
    void SendZhihuMessage(string id, ZhihuOperationResult result) { if (!_closingProduct) ZhihuMessages.Add((id, result)); }
    public void AttachZhihu(ZhihuLoginForm login) {
        _zhihuLoginForm = login;
        login.UserRequestedClose += OnZhihuLoginUserRequestedClose;
        /*ZHIHU_CLOSED_SUBSCRIPTION*/
    }
    public async Task Dispatch(string action, bool current = false) {
        string requestId = "operation", scanRequestId = "operation", taskId = "task", scanScope = "notes", albumId = null, xhsOperationId = "op";
        using var doc = JsonDocument.Parse(JsonSerializer.Serialize(new {url = "https://www.xiaohongshu.com/explore/note", currentPage = current}));
        var message = doc.RootElement;
        /*ROUTE*/
    }
    /*CLOSE*/
    /*ZHIHU_CLOSE*/
}

class ProbeButton { public bool Enabled = true; }
class ProbeLabel { public string Text = "before"; }
class RecheckProbe {
    public bool _closeRequested, _shuttingDown, _recheckInProgress, IsDisposed, Disposing;
    public ProbeButton _recheck = new();
    public ProbeLabel _status = new();
    public int Checks, ConfirmedEvents;
    public bool CheckThrows;
    public TaskCompletionSource<ZhihuOperationResult> SlowCheck;
    public event Action<RecheckProbe, ZhihuOperationResult> SessionConfirmed;
    public RecheckProbe() { SessionConfirmed += (_, _) => ConfirmedEvents++; }
    public Task<ZhihuOperationResult> CheckSessionAsync() {
        Checks++;
        if (CheckThrows) throw new InvalidOperationException("session failed");
        return SlowCheck?.Task ?? Task.FromResult(new ZhihuOperationResult {Message="checked"});
    }
    public void Click() => OnRecheckClicked(this, EventArgs.Empty);
    public void Close() => _closeRequested = true;
    /*RECHECK_HANDLER*/
}

class UserMeEvidence { public bool IsAnonymous, HasUserId = true; public string UserId = "user"; }
class Browser { public string Source = "https://www.xiaohongshu.com/explore/note"; }
class SessionProbe {
    readonly System.Threading.SemaphoreSlim _checkGate = new(1, 1);
    public Browser _core = new();
    TaskCompletionSource<UserMeEvidence> _userMeWaiter;
    bool _riskControlled;
    const string ExploreUrl = "https://www.xiaohongshu.com/explore";
    public bool RestoreFails, Anonymous;
    public List<string> Navigations = new();
    Task InitializeAsync(bool openHome = true) => Task.CompletedTask;
    static TaskCompletionSource<T> NewWaiter<T>() => new();
    Task<bool> NavigateAndWaitAsync(string url, bool pollLoginWall) {
        _core.Source = url; Navigations.Add(url);
        if (url == ExploreUrl) _userMeWaiter.TrySetResult(new() {IsAnonymous = Anonymous});
        return Task.FromResult(url == ExploreUrl || !RestoreFails);
    }
    Task<bool> IsLoginWallAsync() => Task.FromResult(false);
    Task<UserMeEvidence> WaitForResponseOrLoginWallAsync(Task<UserMeEvidence> response, Func<UserMeEvidence> anonymous) => response;
    Task<XhsSessionResult> RiskOrUnavailableAsync(string message) => Task.FromResult(Result("REAUTH_REQUIRED", message));
    XhsSessionResult Result(string status, string message, bool sessionInvalidated = false) => new(status, message) {SessionInvalidated = sessionInvalidated};
    /*SESSION_CHECK*/
}

class Program {
    static void Require(bool condition, string message) { if (!condition) throw new Exception(message); }
    static async Task Main() {
        var cases = new (string, Func<Task>)[] {
            ("logged-in scan completes pending login", async () => {
                var s = new Shell(); await s.Dispatch("scan_favorites");
                Require(s._xhsLoginForm.Scans == 1, "scan blocked by pending login");
                Require(s._pendingLoginRequestId == null && s.Messages.Count(m => m.Id == "login") == 1, "login not completed exactly once");
            }),
            ("current note survives login check", async () => {
                var s = new Shell(); await s.Dispatch("read_note_link", true);
                Require(s._xhsLoginForm.Reads == 1 && s._xhsLoginForm.PreservedPage, "current note not preserved");
            }),
            ("unconfirmed login keeps browser open", async () => {
                var s = new Shell(); s._xhsLoginForm.Status = "NOT_CONNECTED"; await s.Dispatch("scan_favorites");
                Require(s._xhsLoginForm.Scans == 0 && s._pendingLoginRequestId == "login" && s._xhsLoginForm.Visible, "anonymous session proceeded or browser closed");
            }),
            ("cancel bypasses login gates", async () => {
                var s = new Shell(); s._pendingZhihuLoginRequestId = "zhihu"; await s.Dispatch("cancel_favorites");
                Require(s._xhsLoginForm.Cancels == 1 && s._xhsLoginForm.Checks == 0, "cancel blocked by login gate");
            }),
            ("task close clears pending login", async () => {
                var s = new Shell(); var w = s._xhsLoginForm; w._activeTaskId = "task"; w._taskPhase = "scanning";
                w.UserClose(); await Task.Yield();
                Require(s._pendingLoginRequestId == null && s.Messages.Count(m => m.Id == "login") == 1 && w.IsDisposed, "task close leaked login");
            }),
            ("destruction completes pending wait", () => {
                var s = new Shell(); s._xhsLoginForm.CloseForShutdown();
                Require(s._pendingLoginRequestId == null && s.Messages.Count(m => m.Id == "login") == 1, "disposed window leaked login");
                return Task.CompletedTask;
            }),
            ("Zhihu blocker is named correctly", async () => {
                var s = new Shell(); s._pendingZhihuLoginRequestId = "zhihu"; await s.Dispatch("scan_favorites");
                Require(s.Messages.Last().Result.Message.Contains("知乎"), "wrong platform named");
            }),
            ("repeated login retains original request", async () => {
                var s = new Shell(); await s.Dispatch("open_login");
                Require(s._pendingLoginRequestId == "login" && s._xhsLoginForm.Visible, "login request replaced or browser not focused");
            }),
            ("close during slow check cannot start scan", async () => {
                var s = new Shell(); var w = s._xhsLoginForm; w.SlowCheck = new();
                var scan = s.Dispatch("scan_favorites"); w.UserClose(); w.SlowCheck.SetResult(new("CONNECTED", "ok"));
                await scan; await w.Closed.Task;
                Require(w.Scans == 0 && s.Messages.Count(m => m.Id == "login") == 1 && s._pendingLoginRequestId == null, "late check revived closed window or double replied");
            }),
            ("check-session completes login without duplicate checks", async () => {
                var s = new Shell(); var w = s._xhsLoginForm; await s.Dispatch("check_session");
                Require(w.Checks == 1 && s._pendingLoginRequestId == null && s.Messages.Count == 2, "session check duplicated or login stranded");
            }),
            ("failed check still closes and releases login", async () => {
                var s = new Shell(); var w = s._xhsLoginForm; w.CheckThrows = true; w.UserClose(); await w.Closed.Task;
                Require(s._pendingLoginRequestId == null && s.Messages.Count(m => m.Id == "login") == 1, "failed check stranded login");
            }),
            ("verification cannot start import", async () => {
                var s = new Shell(); s._xhsLoginForm.Status = "RISK_CONTROLLED"; await s.Dispatch("read_note_link", true);
                Require(s._xhsLoginForm.Reads == 0 && s._xhsLoginForm.Visible && s._pendingLoginRequestId == "login", "verification bypassed");
            }),
            ("real session check restores note", async () => {
                var s = new SessionProbe(); var result = await s.CheckSessionAsync(true);
                Require(result.Status == "CONNECTED" && s._core.Source.EndsWith("/note") && s.Navigations.Count == 2, "note lost after real account check");
            }),
            ("failed note restoration is not successful login", async () => {
                var s = new SessionProbe {RestoreFails = true}; var result = await s.CheckSessionAsync(true);
                Require(result.Status == "REAUTH_REQUIRED", "failed restoration treated as success");
            }),
            ("anonymous account never restores as connected", async () => {
                var s = new SessionProbe {Anonymous = true}; var result = await s.CheckSessionAsync(true);
                Require(result.Status == "NOT_CONNECTED" && result.SessionInvalidated && s.Navigations.Count == 1, "anonymous account accepted");
            }),
            ("ordinary account check avoids restoring old page", async () => {
                var s = new SessionProbe(); var result = await s.CheckSessionAsync();
                Require(result.Status == "CONNECTED" && s.Navigations.Count == 1, "ordinary account check changed behavior");
            }),
            ("cancel during login check cannot restart scan", async () => {
                var s = new Shell(); var w = s._xhsLoginForm; w.SlowCheck = new();
                var scan = s.Dispatch("scan_favorites"); await s.Dispatch("cancel_favorites");
                w.SlowCheck.SetResult(new("CONNECTED", "ok")); await scan;
                Require(w.Scans == 0, "cancelled login check started a scan");
            }),
            ("Zhihu FormClosed fallback completes pending request", () => {
                var s = new Shell(); var w = new ZhihuLoginForm(); s.AttachZhihu(w); s._pendingZhihuLoginRequestId = "zhihu";
                w.CloseForShutdown();
                Require(s._pendingZhihuLoginRequestId == null && s.ZhihuMessages.Count == 1 && s.ZhihuMessages[0].Id == "zhihu", "FormClosed stranded Zhihu request");
                return Task.CompletedTask;
            }),
            ("Zhihu close reentry replies once", async () => {
                var s = new Shell(); var w = new ZhihuLoginForm {SlowCheck = new()}; s.AttachZhihu(w); s._pendingZhihuLoginRequestId = "zhihu";
                w.UserClose(); w.UserClose();
                Require(w.Checks == 1, "reentrant close started another session check");
                w.SlowCheck.SetResult(new ZhihuOperationResult {Status="CONNECTED", Message="ok"});
                await w.Closed.Task;
                Require(s._pendingZhihuLoginRequestId == null && s.ZhihuMessages.Count == 1, "Zhihu close replied more than once");
            }),
            ("old Zhihu form cannot clear new pending request", async () => {
                var s = new Shell(); var old = new ZhihuLoginForm {SlowCheck = new()}; s.AttachZhihu(old); s._pendingZhihuLoginRequestId = "old";
                old.UserClose();
                var current = new ZhihuLoginForm(); s.AttachZhihu(current); s._pendingZhihuLoginRequestId = "new";
                old.SlowCheck.SetResult(new ZhihuOperationResult {Status="CONNECTED", Message="late"});
                await old.Closed.Task;
                Require(s._zhihuLoginForm == current && s._pendingZhihuLoginRequestId == "new" && s.ZhihuMessages.Count == 0, "old Zhihu form cleared or replied to new request");
            }),
            ("Zhihu recheck is mutually exclusive and recovers errors", async () => {
                var r = new RecheckProbe {SlowCheck = new()}; r.Click(); r.Click();
                Require(r.Checks == 1 && !r._recheck.Enabled, "recheck accepted concurrent click");
                r.SlowCheck.SetResult(new ZhihuOperationResult {Message="checked"}); await Task.Delay(20);
                Require(r._status.Text == "checked" && r._recheck.Enabled, "recheck did not restore its state");
                var failing = new RecheckProbe {CheckThrows = true}; failing.Click(); await Task.Delay(20);
                Require(failing._status.Text == "知乎登录状态检查失败，请重试" && failing._recheck.Enabled, "recheck exception escaped or left button disabled");
            }),
            ("Zhihu recheck does not update after close", async () => {
                var r = new RecheckProbe {SlowCheck = new()}; r.Click(); r.Close();
                r.SlowCheck.SetResult(new ZhihuOperationResult {Message="late"}); await Task.Delay(20);
                Require(r._status.Text == "before" && !r._recheck.Enabled, "recheck updated closed window");
            }),
            ("owner closing does not cancel XHS child close", () => {
                var w = new XhsLoginForm();
                var args = w.SimulateClose(CloseReason.FormOwnerClosing);
                Require(!args.Cancel, "FormOwnerClosing was cancelled by XhsLoginForm");
                return Task.CompletedTask;
            }),
            ("open_login immediately completes when session already confirmed", async () => {
                var s = new Shell(); s._pendingLoginRequestId = null; s._xhsLoginForm.HasConfirmedSession = true;
                await s.Dispatch("open_login");
                Require(s._pendingLoginRequestId == null && s.Messages.Count == 1 && s.Messages[0].Result.Status == "CONNECTED", "confirmed session did not auto-complete open_login");
            }),
            ("user close during unconfirmed login cancels immediately", async () => {
                var s = new Shell(); var w = s._xhsLoginForm; w.HasConfirmedSession = false;
                w.UserClose(); await w.Closed.Task;
                Require(w.Retracted && s._pendingLoginRequestId == null && s.Messages.Count == 1 && s.Messages[0].Result.Status == "NOT_CONNECTED", "unconfirmed login close did not cancel immediately");
            }),
            ("Zhihu recheck CONNECTED fires SessionConfirmed", async () => {
                var r = new RecheckProbe {SlowCheck = new()}; r.Click();
                r.SlowCheck.SetResult(new ZhihuOperationResult {Status="CONNECTED", Message="ok"}); await Task.Delay(20);
                Require(r.ConfirmedEvents == 1, "Zhihu recheck CONNECTED did not fire SessionConfirmed");
            }),
        };
        int failed = 0;
        foreach (var (name, run) in cases) {
            try { await run(); Console.WriteLine("PASS " + name); }
            catch (Exception e) { failed++; Console.WriteLine("FAIL " + name + ": " + e.Message); }
        }
        if (failed > 0) Environment.Exit(1);
        Console.WriteLine($"PASS {cases.Length} lifecycle scenarios");
    }
}
'''


PRODUCT_HOST_HARNESS = r'''
using System.Diagnostics;
using System.Net;
using System.Net.Http;
using System.Net.Sockets;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;

class ProductHostProbe {
    static readonly List<string> Diagnostics = new();
    static void WriteDiagnostic(string filename, string message) => Diagnostics.Add(message);
    /*HOST_HELPERS*/
    static void Require(bool condition, string message) { if (!condition) throw new Exception(message); }
    static async Task Main() {
        const string valid = "{\"version\":\"1\",\"api_contract_version\":\"1\",\"changelog\":[{\"version\":\"1\",\"notes\":\"ok\"}],\"known_issues\":[]}";
        Require(HasRequiredMetaContract(valid), "valid meta contract rejected");
        Require(!HasRequiredMetaContract("{}"), "unrelated HTTP 200 meta accepted");
        Require(!HasRequiredMetaContract("{\"version\":\"1\",\"api_contract_version\":\"1\",\"changelog\":[],\"known_issues\":[1]}"), "invalid known_issues accepted");

        var content = new TrackingContent(valid);
        using (var client = new HttpClient(new StubHandler((_, _) => Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK) {Content = content})))) {
            Require(await IsCompatibleBackendAsync(client, "http://local/api/v1/meta", CancellationToken.None), "valid fake meta probe rejected");
        }
        Require(content.Disposed, "meta HTTP response content not disposed");
        using (var client = new HttpClient(new StubHandler((_, _) => Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK) {Content = new StringContent("{}")})))) {
            Require(!await IsCompatibleBackendAsync(client, "http://local/api/v1/meta", CancellationToken.None), "incompatible fake meta probe accepted");
        }
        using (var client = new HttpClient(new StubHandler((_, _) => Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK) {Content = new StringContent(valid)})))) {
            using var cancelled = new CancellationTokenSource(); cancelled.Cancel();
            bool propagated = false;
            try { await IsCompatibleBackendAsync(client, "http://local/api/v1/meta", cancelled.Token); }
            catch (OperationCanceledException) { propagated = true; }
            Require(propagated, "caller cancellation swallowed by meta probe");
        }

        string root = Path.Combine(Path.GetTempPath(), "host-entry-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(Path.Combine(root, "app", "api"));
        try {
            Require(!HasBackendEntrypoint(root), "missing backend entrypoint accepted");
            File.WriteAllText(Path.Combine(root, "app", "api", "main.py"), "# fake entrypoint");
            Require(HasBackendEntrypoint(root), "formal backend entrypoint rejected");
        } finally { Directory.Delete(root, true); }

        var listeners = new List<TcpListener>();
        try {
            for (int port = 8765; port <= 8775; port++) {
                var listener = new TcpListener(IPAddress.Loopback, port);
                try { listener.Start(); listeners.Add(listener); }
                catch (SocketException) { listener.Stop(); }
            }
            Require(FindAvailableBackendPort() == 0, "exhausted backend port range fell back to an occupied port");
        } finally { foreach (var listener in listeners) listener.Stop(); }
        var job = new ChildProcessJob();
        StopOwnedBackendProcess(null, job);
        Require(job.Disposed, "owned process job was not released during cleanup");

        using var child = Process.Start(new ProcessStartInfo("powershell.exe", "-NoProfile -Command Start-Sleep -Seconds 30") {UseShellExecute=false, CreateNoWindow=true});
        int childPid = child.Id;
        StopOwnedBackendProcess(child, new ChildProcessJob());
        RecordBackendExit(child, childPid);
        Require(Diagnostics.Any(message => message.Contains("pid=" + childPid)), "late exit callback failed after process cleanup");
        Console.WriteLine("PASS ProductHost probe contracts");
    }
}

sealed class TrackingContent(string text) : StringContent(text) {
    public bool Disposed;
    protected override void Dispose(bool disposing) { Disposed = true; base.Dispose(disposing); }
}
sealed class StubHandler(Func<HttpRequestMessage, CancellationToken, Task<HttpResponseMessage>> send) : HttpMessageHandler {
    protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken) => send(request, cancellationToken);
}
sealed class ChildProcessJob : IDisposable {
    public bool Disposed;
    public void Dispose() => Disposed = true;
}
'''
