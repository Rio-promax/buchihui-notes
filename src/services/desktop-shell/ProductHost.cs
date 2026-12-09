using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;

namespace LoginShell
{
    internal static class ProductHost
    {
        private static readonly object LogLock = new();

        private static string RedactDiagnostic(string message)
        {
            string safe = Regex.Replace(message ?? "", @"(?i)(Bearer\s+\S+|sk-[A-Za-z0-9_-]{8,})", "[REDACTED]");
            safe = Regex.Replace(safe, @"(?i)(authorization|cookie|sessdata|web_session|api[_-]?key|token|password|secret|payload|body|prompt|title|url)\s*[""']?\s*[:=].*", "$1=[REDACTED]");
            safe = Regex.Replace(safe, @"(?i)C:\\Users\\[^\\\r\n]+", @"C:\Users\<user>");
            return safe;
        }

        internal static void WriteDiagnostic(string filename, string message)
        {
            try
            {
                lock (LogLock)
                {
                    string path = Path.Combine(GetProductLogDirectory(), filename);
                    Directory.CreateDirectory(Path.GetDirectoryName(path));
                    if (File.Exists(path) && new FileInfo(path).Length >= 1024 * 1024)
                        File.Move(path, path + ".1", overwrite: true);
                    File.AppendAllText(path, $"{DateTimeOffset.UtcNow:O} {RedactDiagnostic(message)}{Environment.NewLine}");
                }
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }

        internal static void RecordShellEnvironment(Control window, string browserVersion, bool proxyConfigured)
        {
            try
            {
                var assembly = typeof(ProductHost).Assembly;
                var screen = Screen.FromControl(window).Bounds;
                Directory.CreateDirectory(GetProductLogDirectory());
                File.WriteAllText(Path.Combine(GetProductLogDirectory(), "shell-environment.json"), JsonSerializer.Serialize(new
                {
                    recorded_at = DateTimeOffset.UtcNow,
                    shell_version = assembly.GetName().Version?.ToString(),
                    build_id = assembly.ManifestModule.ModuleVersionId.ToString(),
                    webview2_version = browserVersion,
                    dotnet_version = RuntimeInformation.FrameworkDescription,
                    os_architecture = RuntimeInformation.OSArchitecture.ToString(),
                    process_architecture = RuntimeInformation.ProcessArchitecture.ToString(),
                    os_version = Environment.OSVersion.VersionString,
                    dpi = window.DeviceDpi, screen_width = screen.Width, screen_height = screen.Height,
                    gpu_disabled = true,
                    proxy_configured = proxyConfigured,
                }));
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
        [DllImport("user32.dll")]
        [return: MarshalAs(UnmanagedType.Bool)]
        private static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

        [DllImport("user32.dll")]
        [return: MarshalAs(UnmanagedType.Bool)]
        private static extern bool SetForegroundWindow(IntPtr hWnd);

        public static string GetProductDataDirectory()
        {
            string val = Environment.GetEnvironmentVariable("PRODUCT_DATA_DIR");
            if (!string.IsNullOrEmpty(val))
            {
                try
                {
                    return Path.GetFullPath(val);
                }
                catch
                {
                    return val;
                }
            }
            return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "MultisourceKB");
        }

        public static string GetProductLogDirectory()
        {
            string val = Environment.GetEnvironmentVariable("PRODUCT_LOG_DIR");
            if (!string.IsNullOrEmpty(val))
            {
                try
                {
                    return Path.GetFullPath(val);
                }
                catch
                {
                    return val;
                }
            }
            return Path.Combine(GetProductDataDirectory(), "logs");
        }

        public static string GetWebView2ProfileDirectory()
        {
            return Path.Combine(GetProductDataDirectory(), "webview2-profile");
        }

        public static bool TryAcquireSingleInstanceMutex(out Mutex mutex)
        {
            mutex = new Mutex(true, @"Local\MultisourceKB_SingleInstance_Mutex", out bool createdNew);
            if (!createdNew)
            {
                try
                {
                    string currentProcName = Process.GetCurrentProcess().ProcessName;
                    int currentPid = Process.GetCurrentProcess().Id;
                    foreach (Process p in Process.GetProcessesByName(currentProcName))
                    {
                        if (p.Id != currentPid && p.MainWindowHandle != IntPtr.Zero)
                        {
                            ShowWindow(p.MainWindowHandle, 9); // SW_RESTORE
                            SetForegroundWindow(p.MainWindowHandle);
                            break;
                        }
                    }
                }
                catch
                {
                    // Ignore foreground activation errors
                }
            }
            return createdNew;
        }

        public static bool CheckWebView2RuntimeOrAlert()
        {
            try
            {
                string version = CoreWebView2Environment.GetAvailableBrowserVersionString(null);
                if (string.IsNullOrEmpty(version))
                {
                    MessageBox.Show(
                        "未检测到 Microsoft Edge WebView2 运行时，请先安装 WebView2 Evergreen Runtime 后再启动。",
                        "运行环境缺失",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Error);
                    return false;
                }
                return true;
            }
            catch
            {
                MessageBox.Show(
                    "未检测到 Microsoft Edge WebView2 运行时，请先安装 WebView2 Evergreen Runtime 后再启动。",
                    "运行环境缺失",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error);
                return false;
            }
        }

        internal sealed class ChildProcessJob : IDisposable
        {
            private IntPtr _handle;
            private bool _disposed;

            [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
            private static extern IntPtr CreateJobObjectW(IntPtr lpJobAttributes, string lpName);

            [DllImport("kernel32.dll", SetLastError = true)]
            private static extern bool SetInformationJobObject(IntPtr hJob, int JobObjectInformationClass, IntPtr lpJobObjectInfo, uint cbJobObjectInfoLength);

            [DllImport("kernel32.dll", SetLastError = true)]
            private static extern bool AssignProcessToJobObject(IntPtr hJob, IntPtr hProcess);

            [DllImport("kernel32.dll", SetLastError = true)]
            private static extern bool CloseHandle(IntPtr hObject);

            [StructLayout(LayoutKind.Sequential)]
            private struct JOBOBJECT_BASIC_LIMIT_INFORMATION
            {
                public long PerProcessUserTimeLimit;
                public long PerJobUserTimeLimit;
                public uint LimitFlags;
                public UIntPtr MinimumWorkingSetSize;
                public UIntPtr MaximumWorkingSetSize;
                public uint ActiveProcessLimit;
                public UIntPtr Affinity;
                public uint PriorityClass;
                public uint SchedulingClass;
            }

            [StructLayout(LayoutKind.Sequential)]
            private struct IO_COUNTERS
            {
                public ulong ReadOperationCount;
                public ulong WriteOperationCount;
                public ulong OtherOperationCount;
                public ulong ReadTransferCount;
                public ulong WriteTransferCount;
                public ulong OtherTransferCount;
            }

            [StructLayout(LayoutKind.Sequential)]
            private struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION
            {
                public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation;
                public IO_COUNTERS IoInfo;
                public UIntPtr ProcessMemoryLimit;
                public UIntPtr JobMemoryLimit;
                public UIntPtr PeakProcessMemorySize;
                public UIntPtr PeakJobMemorySize;
            }

            public ChildProcessJob()
            {
                _handle = CreateJobObjectW(IntPtr.Zero, null);
                if (_handle == IntPtr.Zero)
                {
                    throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
                }

                JOBOBJECT_EXTENDED_LIMIT_INFORMATION info = new JOBOBJECT_EXTENDED_LIMIT_INFORMATION();
                info.BasicLimitInformation.LimitFlags = 0x2000; // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE

                int length = Marshal.SizeOf(typeof(JOBOBJECT_EXTENDED_LIMIT_INFORMATION));
                IntPtr ptr = Marshal.AllocHGlobal(length);
                try
                {
                    Marshal.StructureToPtr(info, ptr, false);
                    if (!SetInformationJobObject(_handle, 9, ptr, (uint)length)) // JobObjectExtendedLimitInformation = 9
                    {
                        throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
                    }
                }
                finally
                {
                    Marshal.FreeHGlobal(ptr);
                }
            }

            public void AddProcess(Process process)
            {
                if (_disposed || process == null || process.HasExited) return;
                try
                {
                    AssignProcessToJobObject(_handle, process.Handle);
                }
                catch
                {
                    // Ignore if process already exited or access denied
                }
            }

            public void Dispose()
            {
                if (!_disposed)
                {
                    _disposed = true;
                    if (_handle != IntPtr.Zero)
                    {
                        CloseHandle(_handle);
                        _handle = IntPtr.Zero;
                    }
                }
            }
        }

        public static async Task<(bool Ok, string ResolvedUrl, string ErrorMessage, Process BackendProcess, ChildProcessJob Job)> EnsureBackendServiceAsync(string requestedUrl, CancellationToken ct = default)
        {
            var startupWatch = Stopwatch.StartNew();
            WriteDiagnostic("startup.log", "stage=backend_probe outcome=started");
            if (string.IsNullOrWhiteSpace(requestedUrl))
            {
                requestedUrl = "http://127.0.0.1:8765/";
            }
            string baseUri = requestedUrl.TrimEnd('/');
            string metaUrl = baseUri + "/api/v1/meta";

            using (var client = new HttpClient { Timeout = TimeSpan.FromSeconds(1.5) })
            {
                if (await IsCompatibleBackendAsync(client, metaUrl, ct).ConfigureAwait(false))
                {
                    WriteDiagnostic("startup.log", $"stage=backend_probe outcome=reused elapsed_ms={startupWatch.ElapsedMilliseconds}");
                    return (true, baseUri, null, null, null);
                }
            }

            string baseDir = AppContext.BaseDirectory;
            string pythonPath = null;
            string coreDir = null;
            bool packaged = false;

            DirectoryInfo dir = new DirectoryInfo(baseDir);
            while (dir != null)
            {
                string candidateRuntime = Path.Combine(dir.FullName, "runtime", "python", "python.exe");
                if (File.Exists(candidateRuntime))
                {
                    pythonPath = candidateRuntime;
                    packaged = true;
                    // Look for coreDir relative to baseDir or parent
                    string candidateCore = Path.Combine(dir.FullName, "app", "services", "core");
                    if (Directory.Exists(candidateCore))
                    {
                        coreDir = candidateCore;
                    }
                    else
                    {
                        string devCore = Path.Combine(dir.FullName, "src", "services", "core");
                        coreDir = Directory.Exists(devCore) ? devCore : Path.Combine(baseDir, "app", "services", "core");
                    }
                    break;
                }
                dir = dir.Parent;
            }

            if (pythonPath == null)
            {
                // Check dev environment .venv
                dir = new DirectoryInfo(baseDir);
                while (dir != null)
                {
                    string candidateVenv = Path.Combine(dir.FullName, ".venv", "Scripts", "python.exe");
                    string candidateCore = Path.Combine(dir.FullName, "src", "services", "core");
                    if (File.Exists(candidateVenv) && Directory.Exists(candidateCore))
                    {
                        pythonPath = candidateVenv;
                        coreDir = candidateCore;
                        packaged = false;
                        break;
                    }
                    dir = dir.Parent;
                }
            }

            if (pythonPath == null || coreDir == null)
            {
                WriteDiagnostic("startup.log", "stage=runtime_lookup outcome=missing");
                return (false, null, "未找到内置 Python 运行环境", null, null);
            }

            if (!HasBackendEntrypoint(coreDir))
            {
                WriteDiagnostic("startup.log", "stage=runtime_lookup outcome=entrypoint_missing");
                return (false, null, "未找到后端正式入口 app/api/main.py", null, null);
            }

            // Find free port between 8765 and 8775
            int selectedPort = FindAvailableBackendPort();
            if (selectedPort == 0)
            {
                WriteDiagnostic("startup.log", "stage=port_lookup outcome=exhausted");
                return (false, null, "本机端口 8765-8775 均被占用，无法启动后端服务", null, null);
            }

            string dataDir = GetProductDataDirectory();
            string logDir = GetProductLogDirectory();
            Directory.CreateDirectory(dataDir);
            Directory.CreateDirectory(logDir);

            string ffmpegDir = null;
            dir = new DirectoryInfo(baseDir);
            while (dir != null)
            {
                string candidateFfmpeg = Path.Combine(dir.FullName, "runtime", "bin");
                if (Directory.Exists(candidateFfmpeg))
                {
                    ffmpegDir = candidateFfmpeg;
                    break;
                }
                dir = dir.Parent;
            }

            var psi = new ProcessStartInfo
            {
                FileName = pythonPath,
                Arguments = $"-S -m uvicorn --factory app.api.main:create_local_app --app-dir \"{coreDir}\" --host 127.0.0.1 --port {selectedPort}",
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
            };

            string sitePackages = packaged
                ? Path.Combine(Path.GetDirectoryName(pythonPath), "Lib", "site-packages")
                : Path.Combine(Path.GetDirectoryName(pythonPath), "..", "Lib", "site-packages");
            psi.Environment["PYTHONPATH"] = sitePackages + ";" + coreDir;
            psi.Environment["PRODUCT_DATA_DIR"] = dataDir;
            psi.Environment["PRODUCT_LOG_DIR"] = logDir;
            if (!string.IsNullOrEmpty(ffmpegDir))
            {
                psi.Environment["PRODUCT_FFMPEG_DIR"] = ffmpegDir;
            }
            if (packaged)
            {
                psi.Environment["PRODUCT_PACKAGED"] = "1";
            }

            ChildProcessJob job = null;
            Process proc = null;
            try
            {
                job = new ChildProcessJob();
                proc = new Process { StartInfo = psi };
                proc.OutputDataReceived += (_, args) => { if (args.Data != null) WriteDiagnostic("startup-output.log", "stdout " + args.Data); };
                proc.ErrorDataReceived += (_, args) => { if (args.Data != null) WriteDiagnostic("startup-output.log", "stderr " + args.Data); };
                if (!proc.Start()) throw new InvalidOperationException("Python 后端进程未能启动");
                int backendPid = proc.Id;
                proc.Exited += (_, _) => RecordBackendExit(proc, backendPid);
                proc.EnableRaisingEvents = true;
                job.AddProcess(proc);
                proc.BeginOutputReadLine();
                proc.BeginErrorReadLine();
                WriteDiagnostic("startup.log", $"stage=backend_spawn pid={proc.Id} port={selectedPort} packaged={packaged}");
            }
            catch (Exception ex)
            {
                WriteDiagnostic("startup.log", "stage=backend_spawn outcome=failed error_type=" + ex.GetType().Name);
                StopOwnedBackendProcess(proc, job);
                return (false, null, "启动后端 Python 进程异常: " + ex.Message, null, null);
            }

            string resolvedUrl = $"http://127.0.0.1:{selectedPort}/";
            string targetMetaUrl = resolvedUrl.TrimEnd('/') + "/api/v1/meta";

            DateTime deadline = DateTime.UtcNow.AddSeconds(60);
            using (var client = new HttpClient { Timeout = TimeSpan.FromSeconds(1) })
            {
                try
                {
                    while (DateTime.UtcNow < deadline)
                    {
                        if (proc.HasExited)
                        {
                            int exitCode = proc.ExitCode;
                            StopOwnedBackendProcess(proc, job);
                            return (false, null, $"后端进程提前退出，退出码: {exitCode}", null, null);
                        }

                        if (await IsCompatibleBackendAsync(client, targetMetaUrl, ct).ConfigureAwait(false))
                        {
                            WriteDiagnostic("startup.log", $"stage=backend_ready outcome=ok elapsed_ms={startupWatch.ElapsedMilliseconds}");
                            return (true, resolvedUrl, null, proc, job);
                        }

                        await Task.Delay(300, ct).ConfigureAwait(false);
                    }
                }
                catch (OperationCanceledException) when (ct.IsCancellationRequested)
                {
                    StopOwnedBackendProcess(proc, job);
                    WriteDiagnostic("startup.log", "stage=backend_ready outcome=cancelled");
                    throw;
                }
                catch (Exception ex)
                {
                    StopOwnedBackendProcess(proc, job);
                    WriteDiagnostic("startup.log", "stage=backend_ready outcome=failed error_type=" + ex.GetType().Name);
                    return (false, null, "等待后端服务就绪失败: " + ex.Message, null, null);
                }
            }

            StopOwnedBackendProcess(proc, job);
            WriteDiagnostic("startup.log", $"stage=backend_ready outcome=timeout elapsed_ms={startupWatch.ElapsedMilliseconds}");
            return (false, null, "等待后端服务就绪超时 (60s)", null, null);
        }

        private static bool HasRequiredMetaContract(string json)
        {
            try
            {
                using (JsonDocument document = JsonDocument.Parse(json))
                {
                    JsonElement root = document.RootElement;
                    if (root.ValueKind != JsonValueKind.Object
                        || !root.TryGetProperty("version", out JsonElement version)
                        || version.ValueKind != JsonValueKind.String
                        || !root.TryGetProperty("api_contract_version", out JsonElement contractVersion)
                        || contractVersion.ValueKind != JsonValueKind.String
                        || !root.TryGetProperty("changelog", out JsonElement changelog)
                        || changelog.ValueKind != JsonValueKind.Array
                        || !root.TryGetProperty("known_issues", out JsonElement knownIssues)
                        || knownIssues.ValueKind != JsonValueKind.Array)
                    {
                        return false;
                    }

                    foreach (JsonElement item in changelog.EnumerateArray())
                    {
                        if (item.ValueKind != JsonValueKind.Object
                            || item.EnumerateObject().Any(property => property.Value.ValueKind != JsonValueKind.String))
                        {
                            return false;
                        }
                    }
                    return knownIssues.EnumerateArray().All(item => item.ValueKind == JsonValueKind.String);
                }
            }
            catch
            {
                return false;
            }
        }

        private static async Task<bool> IsCompatibleBackendAsync(HttpClient client, string metaUrl, CancellationToken ct)
        {
            try
            {
                ct.ThrowIfCancellationRequested();
                using (HttpResponseMessage response = await client.GetAsync(metaUrl, ct).ConfigureAwait(false))
                {
                    if (!response.IsSuccessStatusCode) return false;
                    string json = await response.Content.ReadAsStringAsync(ct).ConfigureAwait(false);
                    return HasRequiredMetaContract(json);
                }
            }
            catch (OperationCanceledException) when (ct.IsCancellationRequested)
            {
                throw;
            }
            catch
            {
                return false;
            }
        }

        private static bool HasBackendEntrypoint(string coreDir)
        {
            return !string.IsNullOrWhiteSpace(coreDir)
                && File.Exists(Path.Combine(coreDir, "app", "api", "main.py"));
        }

        private static int FindAvailableBackendPort()
        {
            for (int port = 8765; port <= 8775; port++)
            {
                try
                {
                    using (var listener = new TcpListener(IPAddress.Loopback, port))
                    {
                        listener.Start();
                        return port;
                    }
                }
                catch (SocketException)
                {
                    // Try the next supported backend port.
                }
            }
            return 0;
        }

        private static void StopOwnedBackendProcess(Process process, ChildProcessJob job)
        {
            try
            {
                if (process != null && !process.HasExited) process.Kill();
            }
            catch { }
            try { job?.Dispose(); }
            catch { }
            try
            {
                if (process != null && !process.HasExited) process.WaitForExit(2000);
            }
            catch { }
            try { process?.Dispose(); }
            catch { }
        }

        private static void RecordBackendExit(Process process, int processId)
        {
            string exitCode = "unknown";
            try { exitCode = process.ExitCode.ToString(); }
            catch { }
            WriteDiagnostic("startup.log", $"stage=backend_exit pid={processId} exit_code={exitCode}");
        }

        public static string ExportDiagnosticsToDesktop()
        {
            try
            {
                string logDir = GetProductLogDirectory();
                string tempDir = Path.Combine(Path.GetTempPath(), "MultisourceKB_Diag_" + Guid.NewGuid().ToString("N").Substring(0, 8));
                Directory.CreateDirectory(tempDir);

                if (Directory.Exists(logDir))
                {
                    foreach (string name in new[] { "startup.log", "startup.log.1", "startup-output.log", "startup-output.log.1", "desktop-shell.log", "desktop-shell.log.1", "shell.log", "shell.log.1", "backend.log", "backend.log.1", "shell-environment.json" })
                    {
                        string file = Path.Combine(logDir, name);
                        if (!File.Exists(file)) continue;
                        try
                        {
                            if ((File.GetAttributes(file) & FileAttributes.ReparsePoint) != 0) continue;
                            using var stream = new FileStream(file, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
                            stream.Seek(Math.Max(0, stream.Length - 1024 * 1024), SeekOrigin.Begin);
                            using var reader = new StreamReader(stream);
                            File.WriteAllText(Path.Combine(tempDir, name), RedactDiagnostic(reader.ReadToEnd()));
                        }
                        catch
                        {
                        }
                    }
                }

                File.WriteAllText(Path.Combine(tempDir, "manifest.json"), JsonSerializer.Serialize(new
                {
                    exported_at = DateTimeOffset.UtcNow,
                    mode = "shell_logs_only",
                    reason = "backend_reports_not_collected",
                    max_bytes_per_file = 1024 * 1024,
                    files = Directory.GetFiles(tempDir).Select(path => Path.GetFileName(path)).ToArray(),
                    missing = new[] { "jobs.json", "environment.json", "settings.json", "usage_report.json" },
                }));

                string desktopPath = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
                string zipName = $"diagnostic-info-{DateTime.Now:yyyyMMdd-HHmm}.zip";
                string zipPath = Path.Combine(desktopPath, zipName);

                if (File.Exists(zipPath))
                {
                    File.Delete(zipPath);
                }

                ZipFile.CreateFromDirectory(tempDir, zipPath);
                try
                {
                    Directory.Delete(tempDir, true);
                }
                catch
                {
                }
                return zipPath;
            }
            catch (Exception ex)
            {
                MessageBox.Show("导出诊断包失败: " + ex.Message, "错误", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return null;
            }
        }

        public static string BuildStartupLoadingHtml()
        {
            return @"<!DOCTYPE html>
<html>
<head>
<meta charset=""utf-8"">
<style>
  body {
    background-color: #FAF6EE;
    color: #2C2A29;
    font-family: -apple-system, BlinkMacSystemFont, ""Segoe UI"", Roboto, Helvetica, Arial, sans-serif;
    display: flex;
    flex-direction: column;
    justify-content: center;
    align-items: center;
    height: 100vh;
    margin: 0;
  }
  .spinner {
    width: 48px;
    height: 48px;
    border: 4px solid #E6E0D4;
    border-top: 4px solid #4A4542;
    border-radius: 50%;
    animation: spin 1s linear infinite;
    margin-bottom: 20px;
  }
  @keyframes spin {
    0% { transform: rotate(0deg); }
    100% { transform: rotate(360deg); }
  }
  h2 {
    font-weight: 500;
    font-size: 18px;
    margin: 0;
  }
</style>
</head>
<body>
  <div class=""spinner""></div>
  <h2>正在启动不吃灰收藏服务...</h2>
</body>
</html>";
        }

        public static string BuildStartupErrorHtml(string reason)
        {
            string safeReason = WebUtility.HtmlEncode(reason ?? "未知错误");
            return $@"<!DOCTYPE html>
<html>
<head>
<meta charset=""utf-8"">
<style>
  body {{
    background-color: #FAF6EE;
    color: #2C2A29;
    font-family: -apple-system, BlinkMacSystemFont, ""Segoe UI"", Roboto, Helvetica, Arial, sans-serif;
    display: flex;
    flex-direction: column;
    justify-content: center;
    align-items: center;
    height: 100vh;
    margin: 0;
    padding: 20px;
    box-sizing: border-box;
    text-align: center;
  }}
  .card {{
    background: #FFFFFF;
    border: 1px solid #E6E0D4;
    border-radius: 8px;
    padding: 32px;
    max-width: 480px;
    width: 100%;
    box-shadow: 0 4px 12px rgba(0,0,0,0.05);
  }}
  h2 {{
    color: #D9534F;
    font-size: 20px;
    margin-top: 0;
  }}
  p {{
    font-size: 14px;
    color: #555555;
    word-break: break-all;
    line-height: 1.5;
  }}
  button {{
    background-color: #4A4542;
    color: #FFFFFF;
    border: none;
    border-radius: 4px;
    padding: 10px 20px;
    font-size: 14px;
    cursor: pointer;
    margin-top: 16px;
  }}
  button:hover {{
    background-color: #332F2D;
  }}
</style>
</head>
<body>
  <div class=""card"">
    <h2>启动失败</h2>
    <p>{safeReason}</p>
    <button onclick=""exportDiag()"">导出诊断包</button>
  </div>
  <script>
    function exportDiag() {{
      window.chrome.webview.postMessage({{ platform: ""system"", action: ""export_diagnostics"", requestId: ""diag-1"" }});
    }}
  </script>
</body>
</html>";
        }

        public static string PickDirectoryDialog(IWin32Window owner)
        {
            using (var dialog = new FolderBrowserDialog())
            {
                if (dialog.ShowDialog(owner) == DialogResult.OK && !string.IsNullOrWhiteSpace(dialog.SelectedPath))
                {
                    return dialog.SelectedPath;
                }
            }
            return null;
        }
    }
}
