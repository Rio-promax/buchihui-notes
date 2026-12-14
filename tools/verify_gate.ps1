<#
.SYNOPSIS
    本地一键验证门禁与取证脚本（N1 历史证伪辅助 + N5 机器门禁 + 真实服务截图取证）。

.DESCRIPTION
    按项目实际工具链串联确定性检查（Tier 0），在进入独立审核或人工门 2 前提供可复核证据：
    - git diff --check（空白/冲突标记检查）
    - Python 语法编译检查（compileall）+ ruff（若本机已安装）
    - 前端 JS 语法检查（node --check app.js）
    - pytest 定向 / 状态机核心集 / 全量回归
    - Playwright E2E（隔离数据盘 + 真实本地 FastAPI 服务）
    - 可选自动截取 5 个主界面真实截图（落盘到 product/local/verify-evidence/）

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File product/tools/verify_gate.ps1 -Mode quick
    powershell -ExecutionPolicy Bypass -File product/tools/verify_gate.ps1 -Mode state-machine
    powershell -ExecutionPolicy Bypass -File product/tools/verify_gate.ps1 -Mode e2e -CaptureScreenshots
    powershell -ExecutionPolicy Bypass -File product/tools/verify_gate.ps1 -Mode quick -PytestTargets src/services/core/tests/test_job_reliability.py
    powershell -ExecutionPolicy Bypass -File product/tools/verify_gate.ps1 -Mode quick -HistoryCheckPaths product/src/services/core/app/workflows/queue.py
#>

[CmdletBinding()]
param(
    [ValidateSet("quick", "state-machine", "e2e", "full")]
    [string]$Mode = "quick",

    [string[]]$PytestTargets = @(),

    [switch]$SkipPytest,

    [switch]$CaptureScreenshots,

    [string[]]$HistoryCheckPaths = @(),

    [string]$DesktopShellExe = ""
)

$ErrorActionPreference = "Stop"

$ProductDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $ProductDir "..")).Path
$CoreDir = Join-Path $ProductDir "src\services\core"
$AppJsPath = Join-Path $CoreDir "app\ui\app.js"

$VenvPython = Join-Path $ProductDir ".venv\Scripts\python.exe"
$PythonExe = if (Test-Path $VenvPython) { $VenvPython } else { "python" }

$OpenApiContractTest = "src/services/core/tests/test_openapi_contract.py"

$StateMachineTests = @(
    "src/services/core/tests/test_job_reliability.py",
    "src/services/core/tests/test_1118c_job_state_four_tabs_contract.py",
    "src/services/core/tests/test_1118c_startup_hold.py",
    "src/services/core/tests/test_1130_queue_handoff.py",
    "src/services/core/tests/test_1112_switch_requeue_contract.py",
    "src/services/core/tests/test_1122_duplicate_task_triage_contract.py",
    "src/services/core/tests/test_1122_task_batch_feedback_contract.py",
    "src/services/core/tests/test_r4_hidden_jobs.py"
)

$Results = New-Object System.Collections.Generic.List[object]
$HasFailure = $false
$EvidenceDir = $null

function Invoke-GateStep {
    param(
        [string]$Name,
        [string]$WorkDir,
        [string]$FilePath,
        [string[]]$Arguments
    )

    Write-Host ""
    Write-Host "=== [STEP] $Name ===" -ForegroundColor Cyan
    Write-Host "CMD: $FilePath $($Arguments -join ' ')" -ForegroundColor DarkGray

    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    Push-Location $WorkDir
    try {
        & $FilePath @Arguments
        $code = $LASTEXITCODE
    }
    finally {
        Pop-Location
        $sw.Stop()
    }

    $elapsed = [math]::Round($sw.Elapsed.TotalSeconds, 2)
    if ($code -eq 0) {
        Write-Host "[PASS] $Name (${elapsed}s)" -ForegroundColor Green
        $Results.Add([PSCustomObject]@{ Step = $Name; Status = "PASS"; Seconds = $elapsed; ExitCode = 0 })
    }
    else {
        Write-Host "[FAIL] $Name (exit=$code, ${elapsed}s)" -ForegroundColor Red
        $Results.Add([PSCustomObject]@{ Step = $Name; Status = "FAIL"; Seconds = $elapsed; ExitCode = $code })
        $script:HasFailure = $true
    }
}

# 0. N1 辅助：目标文件最近 10 次提交历史证伪查询
if ($HistoryCheckPaths.Count -gt 0) {
    Write-Host ""
    Write-Host "=== [N1] 最近 10 次 Git 提交历史证伪参考 ===" -ForegroundColor Yellow
    Push-Location $RepoRoot
    try {
        foreach ($p in $HistoryCheckPaths) {
            Write-Host "-- $p --" -ForegroundColor Cyan
            & git log -n 10 --oneline -- $p
        }
    }
    finally {
        Pop-Location
    }
}

# 1. 基础静态门禁（所有模式必跑）
Invoke-GateStep -Name "Git Diff Check" -WorkDir $RepoRoot -FilePath "git" -Arguments @("diff", "--check")

Invoke-GateStep -Name "Python CompileAll" -WorkDir $ProductDir -FilePath $PythonExe -Arguments @(
    "-m", "compileall", "-q", "src/services/core/app"
)

$RuffCmd = Get-Command ruff -ErrorAction SilentlyContinue
if ($null -ne $RuffCmd) {
    Invoke-GateStep -Name "Ruff Lint" -WorkDir $ProductDir -FilePath $RuffCmd.Source -Arguments @(
        "check", "src/services/core/app"
    )
}
else {
    Write-Host "[SKIP] Ruff Lint (未在当前环境检测到 ruff)" -ForegroundColor DarkYellow
    $Results.Add([PSCustomObject]@{ Step = "Ruff Lint"; Status = "SKIP"; Seconds = 0; ExitCode = 0 })
}

$NodeCmd = Get-Command node -ErrorAction SilentlyContinue
if ($null -ne $NodeCmd -and (Test-Path $AppJsPath)) {
    Invoke-GateStep -Name "Frontend JS Syntax Check" -WorkDir $ProductDir -FilePath $NodeCmd.Source -Arguments @(
        "--check", $AppJsPath
    )
}
else {
    Write-Host "[SKIP] Frontend JS Syntax Check (缺少 node 或 app.js)" -ForegroundColor DarkYellow
    $Results.Add([PSCustomObject]@{ Step = "Frontend JS Syntax Check"; Status = "SKIP"; Seconds = 0; ExitCode = 0 })
}

# 2. Pytest 自动化测试（按模式分流；quick 与 state-machine 必跑 OpenAPI 契约测试）
if (-not $SkipPytest) {
    $hasOpenApiTest = Test-Path (Join-Path $ProductDir $OpenApiContractTest)
    switch ($Mode) {
        "quick" {
            if ($PytestTargets.Count -gt 0) {
                $targets = @()
                if ($hasOpenApiTest -and ($PytestTargets -notcontains $OpenApiContractTest)) {
                    $targets += $OpenApiContractTest
                }
                $targets += $PytestTargets
                $args = @("-m", "pytest", "-q") + $targets
                Invoke-GateStep -Name "Pytest (OpenAPI Contract + Targeted)" -WorkDir $ProductDir -FilePath $PythonExe -Arguments $args
            }
            else {
                $targets = @()
                if ($hasOpenApiTest) { $targets += $OpenApiContractTest }
                $targets += @($StateMachineTests | Where-Object { Test-Path (Join-Path $ProductDir $_) })
                if ($targets.Count -gt 0) {
                    $args = @("-m", "pytest", "-q") + $targets
                    Invoke-GateStep -Name "Pytest (OpenAPI Contract + Core State-Machine)" -WorkDir $ProductDir -FilePath $PythonExe -Arguments $args
                }
            }
        }
        "state-machine" {
            $targets = @()
            if ($hasOpenApiTest) { $targets += $OpenApiContractTest }
            $targets += @($StateMachineTests | Where-Object { Test-Path (Join-Path $ProductDir $_) })
            foreach ($t in $PytestTargets) {
                if ($targets -notcontains $t) { $targets += $t }
            }
            if ($targets.Count -gt 0) {
                $args = @("-m", "pytest", "-q") + $targets
                Invoke-GateStep -Name "Pytest (OpenAPI Contract + State-Machine Full Path)" -WorkDir $ProductDir -FilePath $PythonExe -Arguments $args
            }
        }
        "e2e" {
            $args = @("-m", "pytest", "-m", "e2e", "-q") + $PytestTargets
            Invoke-GateStep -Name "Playwright E2E (Real Local Server)" -WorkDir $ProductDir -FilePath $PythonExe -Arguments $args
        }
        "full" {
            Invoke-GateStep -Name "Pytest (Full Non-E2E)" -WorkDir $ProductDir -FilePath $PythonExe -Arguments @("-m", "pytest", "-q")
            Invoke-GateStep -Name "Playwright E2E (Real Local Server)" -WorkDir $ProductDir -FilePath $PythonExe -Arguments @("-m", "pytest", "-m", "e2e", "-q")
        }
    }
}

# 3. 可选：真实隔离服务截图取证（交付包看图验收用）
if ($CaptureScreenshots) {
    $stamp = Get-Date -Format "yyyyMMdd_HHmmss"
    $EvidenceDir = Join-Path $ProductDir "local\verify-evidence\$stamp"
    New-Item -ItemType Directory -Path $EvidenceDir -Force | Out-Null

    $captureScript = @'
import os, shutil, socket, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

product_dir = Path(sys.argv[1])
core_dir = Path(sys.argv[2])
out_dir = Path(sys.argv[3])

with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]

base_url = f"http://127.0.0.1:{port}"

tmp_path = Path(tempfile.mkdtemp(prefix="verify_shot_"))
try:
    data_dir = tmp_path / "data"
    log_dir = tmp_path / "logs"
    data_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    env["PRODUCT_DATA_DIR"] = str(data_dir)
    env["PRODUCT_LOG_DIR"] = str(log_dir)
    env["DATABASE_URL"] = f"sqlite:///{(data_dir / 'verify_shot.db').as_posix()}"
    env.pop("PRODUCT_SENTRY_DSN", None)
    env.pop("SENTRY_DSN", None)

    proc = subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn",
            "--factory", "app.api.main:create_local_app",
            "--app-dir", str(core_dir),
            "--host", "127.0.0.1", "--port", str(port),
        ],
        cwd=str(product_dir),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 30.0
        ready = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"Server exited early: {proc.returncode}")
            try:
                with urllib.request.urlopen(f"{base_url}/", timeout=2.0) as resp:
                    if resp.status < 500:
                        ready = True
                        break
            except Exception:
                time.sleep(0.25)
        if not ready:
            raise RuntimeError("Server startup timed out")

        with sync_playwright() as p:
            browser = None
            last_launch_err = None
            for launch_kwargs in (
                {"headless": True},
                {"headless": True, "channel": "msedge"},
                {"headless": True, "channel": "chrome"},
            ):
                try:
                    browser = p.chromium.launch(**launch_kwargs)
                    break
                except Exception as exc:
                    last_launch_err = exc
            if browser is None:
                raise RuntimeError(f"Failed to launch Chromium/Edge/Chrome: {last_launch_err}")
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(base_url, wait_until="domcontentloaded")
            page.wait_for_selector("nav.rail", timeout=15000)

            for route in ("intake", "tasks", "library", "ask", "settings"):
                page.locator(f'nav.rail button.rail__item[data-route="{route}"]').click()
                page.wait_for_selector(f'section.screen[data-screen="{route}"]', state="visible", timeout=10000)
                page.wait_for_timeout(200)
                shot_path = out_dir / f"{route}.png"
                page.screenshot(path=str(shot_path), full_page=False)
                print(f"SCREENSHOT: {shot_path}")

            browser.close()
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5.0)
finally:
    for attempt in range(20):
        try:
            shutil.rmtree(tmp_path)
            break
        except FileNotFoundError:
            break
        except PermissionError:
            if os.name != "nt" or attempt == 19:
                raise
            time.sleep(0.25)
'@

    $tempPy = Join-Path $EvidenceDir "_capture_screenshots.py"
    [System.IO.File]::WriteAllText($tempPy, $captureScript, [System.Text.UTF8Encoding]::new($false))
    try {
        Invoke-GateStep -Name "Capture Primary UI Screenshots" -WorkDir $ProductDir -FilePath $PythonExe -Arguments @(
            $tempPy, $ProductDir, $CoreDir, $EvidenceDir
        )
    }
    finally {
        if (Test-Path $tempPy) {
            Remove-Item -Path $tempPy -Force -ErrorAction SilentlyContinue
        }
    }
}

# 3.5 可选：桌面壳原生改动轻量冒烟（仅改 services/desktop-shell/ 或打包脚本时启用）
if (-not [string]::IsNullOrWhiteSpace($DesktopShellExe)) {
    $smokePy = @'
import subprocess, sys, time, urllib.request
from pathlib import Path

exe = Path(sys.argv[1])
if not exe.is_file():
    raise FileNotFoundError(f"Desktop shell executable not found: {exe}")

proc = subprocess.Popen([str(exe)], cwd=str(exe.parent))
try:
    deadline = time.monotonic() + 20.0
    ready = False
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"Desktop shell exited prematurely with code {proc.returncode}")
        try:
            with urllib.request.urlopen("http://127.0.0.1:8765/health", timeout=1.5) as resp:
                if resp.status < 500:
                    ready = True
                    break
        except Exception:
            time.sleep(0.5)
    if not ready:
        raise RuntimeError("Desktop shell did not expose http://127.0.0.1:8765/health within 20s")
    print("DESKTOP_SHELL_SMOKE: OK (port 8765 ready, process alive)")
finally:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=6.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5.0)
'@
    $tempSmoke = Join-Path $env:TEMP ("verify_desktop_smoke_" + [guid]::NewGuid().ToString("N") + ".py")
    [System.IO.File]::WriteAllText($tempSmoke, $smokePy, [System.Text.UTF8Encoding]::new($false))
    try {
        Invoke-GateStep -Name "Desktop Shell Smoke Check" -WorkDir $ProductDir -FilePath $PythonExe -Arguments @(
            $tempSmoke, $DesktopShellExe
        )
    }
    finally {
        if (Test-Path $tempSmoke) {
            Remove-Item -Path $tempSmoke -Force -ErrorAction SilentlyContinue
        }
    }
}

# 4. 输出结构化汇总（可直接粘贴到 L3 任务记录或交付包）
Push-Location $RepoRoot
try {
    $HeadSha = (& git rev-parse --short HEAD).Trim()
    $DirtyLines = & git status --porcelain
    $TreeState = if ($DirtyLines) { "dirty" } else { "clean" }
}
finally {
    Pop-Location
}

Write-Host ""
Write-Host "========================================" -ForegroundColor Cyan
Write-Host "VERIFY GATE SUMMARY" -ForegroundColor Cyan
Write-Host "Mode      : $Mode"
Write-Host "HEAD      : $HeadSha ($TreeState)"
if ($EvidenceDir) {
    Write-Host "Evidence  : $EvidenceDir"
}
Write-Host "----------------------------------------"
$Results | Format-Table -AutoSize | Out-String | Write-Host
Write-Host "========================================" -ForegroundColor Cyan

if ($HasFailure) {
    Write-Host "GATE RESULT: FAILED" -ForegroundColor Red
    exit 1
}

Write-Host "GATE RESULT: PASSED" -ForegroundColor Green
exit 0
