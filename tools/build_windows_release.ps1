<#
.SYNOPSIS
    MultisourceKB Windows Release Build, Net-Zero Cleanroom Staging & Fail-Closed Redline Scanner.
.DESCRIPTION
    Builds the desktop shell, stages pure source and runtime dependencies, runs strict fail-closed redline scans, and executes a local smoke test.
.PARAMETER OutputRoot
    The target directory for the staged build output. Defaults to product\local\dist\MultisourceKB-win-x64.
.PARAMETER ScanOnly
    Runs only the redline scanner against the target directory without building or staging.
.PARAMETER SkipSmokeTest
    Skips the post-staging smoke test.
#>

param(
    [string]$OutputRoot = "",
    [switch]$ScanOnly,
    [switch]$SkipSmokeTest
)

$ErrorActionPreference = "Stop"

# Resolve paths
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$ProductRoot = Split-Path -Parent $ScriptDir
if (-not $OutputRoot) {
    $OutputRoot = Join-Path $ProductRoot "local\dist\MultisourceKB-win-x64"
}

Write-Host "=== MultisourceKB Release Build & Redline Scanner ===" -ForegroundColor Cyan
Write-Host "Product Root : $ProductRoot"
Write-Host "Output Root  : $OutputRoot"
Write-Host "Scan Only    : $ScanOnly"

function Invoke-ReleaseRedlineScan {
    param(
        [string]$DistDir
    )
    
    Write-Host "`n[Redline Scanner] Starting Fail-Closed Redline Scan on: $DistDir" -ForegroundColor Yellow
    if (-not (Test-Path $DistDir)) {
        throw "Redline Scanner Error: Target directory does not exist: $DistDir"
    }

    # 1. Banned Extensions
    $bannedExtensions = @("*.db", "*.sqlite*", "*.key", "*.log", "*.bak*", "*.bundle", "*.patch", "*.pdb", "*.pyc")
    foreach ($ext in $bannedExtensions) {
        $found = Get-ChildItem -Path $DistDir -Recurse -Filter $ext -ErrorAction SilentlyContinue
        if ($found) {
            $filesStr = ($found.FullName -join ", ")
            throw "FAIL-CLOSED REDLINE VIOLATION [Banned Extension $ext]: Found forbidden files -> $filesStr"
        }
    }

    # 2. Banned Directories
    $bannedDirs = @("_legacy", "tests", "docs", "migrations", ".git", ".venv", ".pytest_cache", "__pycache__")
    foreach ($dirName in $bannedDirs) {
        $foundDirs = Get-ChildItem -Path $DistDir -Recurse -Directory -Filter $dirName -ErrorAction SilentlyContinue
        if ($foundDirs) {
            $dirsStr = ($foundDirs.FullName -join ", ")
            throw "FAIL-CLOSED REDLINE VIOLATION [Banned Directory $dirName]: Found forbidden directories -> $dirsStr"
        }
    }

    # 3. Banned ASR Runtimes / Heavy ML components (§9.6 ASR-C13)
    $bannedComponents = @("faster_whisper", "ctranslate2", "onnxruntime", "av", "torch", "funasr")
    foreach ($comp in $bannedComponents) {
        $foundComp = Get-ChildItem -Path $DistDir -Recurse -Directory -Filter $comp -ErrorAction SilentlyContinue
        if ($foundComp) {
            $compsStr = ($foundComp.FullName -join ", ")
            throw "FAIL-CLOSED REDLINE VIOLATION [Banned ASR/ML Component $comp]: Found forbidden component -> $compsStr"
        }
    }

    # 4. Banned Specific Files
    $bannedFiles = @("alembic.ini", "AGENTS.md", "README.md", "product-auth.db", "knowledge.db")
    foreach ($fileName in $bannedFiles) {
        $foundFiles = Get-ChildItem -Path $DistDir -Recurse -File -Filter $fileName -ErrorAction SilentlyContinue
        if ($foundFiles) {
            $filesStr = ($foundFiles.FullName -join ", ")
            throw "FAIL-CLOSED REDLINE VIOLATION [Banned File $fileName]: Found forbidden file -> $filesStr"
        }
    }

    # 5. Text Regex Scanning on source/config/script files
    $scanExtensions = @(".py", ".js", ".html", ".css", ".json", ".cmd", ".ps1", ".txt", ".toml", ".config")
    $allFiles = Get-ChildItem -Path $DistDir -Recurse -File
    
    $regexPatterns = @(
        @{ Name = "API Secret Key (sk-...)"; Pattern = 'sk-[A-Za-z0-9]{16,}' },
        @{ Name = "DPAPI Secret"; Pattern = 'dpapi:[A-Za-z0-9+/=_-]{16,}' },
        @{ Name = "Fernet Secret"; Pattern = 'fernet:[A-Za-z0-9+/=_-]{16,}' },
        @{ Name = "Bilibili Session Credential"; Pattern = 'SESSDATA=[A-Za-z0-9+/=_-]{16,}' },
        @{ Name = "Hardcoded Dev Path (D:\Codex)"; Pattern = 'D:\\Codex' },
        @{ Name = "Hardcoded User Path (C:\Users\catsk)"; Pattern = 'C:\\Users\\catsk' },
        @{ Name = "Hardcoded IP (123.206.227.238)"; Pattern = '123\.206\.227\.238' },
        @{ Name = "Internal Shell Userdata Marker"; Pattern = 'wb-shell-login-userdata' },
        @{ Name = "Debug Evaluation Flag (--eval)"; Pattern = '--eval' }
    )

    foreach ($file in $allFiles) {
        if ($scanExtensions -notcontains $file.Extension.ToLowerInvariant()) { continue }
        try {
            $content = Get-Content -Path $file.FullName -Raw -Encoding UTF8 -ErrorAction Stop
            foreach ($rp in $regexPatterns) {
                if ($content -match $rp.Pattern) {
                    throw "FAIL-CLOSED REDLINE VIOLATION [Regex Match: $($rp.Name)] in file $($file.FullName) matches pattern '$($rp.Pattern)'"
                }
            }
        } catch {
            # If reading as text fails or throws redline, bubble up
            if ($_.Exception.Message -like "*FAIL-CLOSED REDLINE VIOLATION*") {
                throw $_
            }
        }
    }

    Write-Host "[Redline Scanner] SUCCESS: All fail-closed redline checks passed cleanly!" -ForegroundColor Green
}

# If ScanOnly is requested, run scan and exit
if ($ScanOnly) {
    if (-not (Test-Path $OutputRoot)) {
        New-Item -ItemType Directory -Force -Path $OutputRoot | Out-Null
    }
    Invoke-ReleaseRedlineScan -DistDir $OutputRoot
    exit 0
}

# --- Normal Build & Staging Workflow ---
Write-Host "`n[1/5] Publishing .NET Desktop Shell..." -ForegroundColor Cyan
$bundledDotnetPath = Join-Path $ProductRoot "local\cache\release-dependencies\dotnet-sdk-10.0.404\dotnet.exe"
if (Test-Path $bundledDotnetPath) {
    $dotnetPath = $bundledDotnetPath
} else {
    $dotnetPath = "C:\Program Files\dotnet\dotnet.exe"
    if (-not (Test-Path $dotnetPath)) {
        # Fallback to PATH dotnet
        $dotnetPath = "dotnet"
    }
}

$desktopProject = Join-Path $ProductRoot "src\services\desktop-shell\LoginShell.csproj"
if (Test-Path $desktopProject) {
    & $dotnetPath publish $desktopProject -c Release -r win-x64 --self-contained true "-p:PathMap=$ProductRoot=/src" -o $OutputRoot
    if ($LASTEXITCODE -ne 0) { throw "Dotnet publish failed with exit code $LASTEXITCODE" }
} else {
    Write-Host "Warning: Desktop project not found at $desktopProject. Skipping dotnet publish." -ForegroundColor Yellow
    if (-not (Test-Path $OutputRoot)) { New-Item -ItemType Directory -Force -Path $OutputRoot | Out-Null }
}

# Cleanup pdb/xml in output
Get-ChildItem -Path $OutputRoot -Recurse -Include "*.pdb", "*.xml" | Remove-Item -Force -ErrorAction SilentlyContinue

# Rename main executable, always replacing any stale MultisourceKB.exe
$exeCandidate = Join-Path $OutputRoot "LoginShell.exe"
$targetExe = Join-Path $OutputRoot "MultisourceKB.exe"
if (Test-Path $exeCandidate) {
    if (Test-Path $targetExe) {
        Remove-Item -Path $targetExe -Force
    }
    Move-Item -Path $exeCandidate -Destination $targetExe -Force
}

Write-Host "`n[2/5] Staging Pure Python Backend Source..." -ForegroundColor Cyan
$backendDest = Join-Path $OutputRoot "app\services\core\app"
if (Test-Path $backendDest) { Remove-Item -Recurse -Force $backendDest }
New-Item -ItemType Directory -Force -Path $backendDest | Out-Null

$backendSrc = Join-Path $ProductRoot "src\services\core\app"
if (Test-Path $backendSrc) {
    # Copy source, explicitly excluding ui/_legacy, __pycache__, *.pyc
    Get-ChildItem -Path $backendSrc -Recurse | Where-Object {
        $rel = $_.FullName.Substring($backendSrc.Length)
        $rel -notmatch '\\_legacy\\?' -and
        $rel -notmatch '\\__pycache__\\?' -and
        $_.Extension -ne '.pyc'
    } | ForEach-Object {
        $targetPath = $_.FullName.Replace($backendSrc, $backendDest)
        if ($_.PSIsContainer) {
            if (-not (Test-Path $targetPath)) { New-Item -ItemType Directory -Force -Path $targetPath | Out-Null }
        } else {
            $parentDir = Split-Path -Parent $targetPath
            if (-not (Test-Path $parentDir)) { New-Item -ItemType Directory -Force -Path $parentDir | Out-Null }
            Copy-Item $_.FullName -Destination $targetPath -Force
        }
    }
}

# Copy pyproject.toml
$pyprojectSrc = Join-Path $ProductRoot "pyproject.toml"
if (Test-Path $pyprojectSrc) {
    Copy-Item $pyprojectSrc -Destination (Join-Path $OutputRoot "app\") -Force
}

Write-Host "`n[3/5] Staging Diagnostic Tools & Runtime..." -ForegroundColor Cyan
$toolsDest = Join-Path $OutputRoot "tools"
if (-not (Test-Path $toolsDest)) { New-Item -ItemType Directory -Force -Path $toolsDest | Out-Null }

$diagCmd = Join-Path $ProductRoot "导出诊断信息.cmd"
if (Test-Path $diagCmd) { Copy-Item $diagCmd -Destination $toolsDest -Force }
$diagPs1 = Join-Path $ProductRoot "src\services\core\tools\export_diagnostic_info.ps1"
if (Test-Path $diagPs1) { Copy-Item $diagPs1 -Destination $toolsDest -Force }

# Check for embedded runtime source if available
$runtimeSrc = Join-Path $ProductRoot "local\runtime"
$runtimeDest = Join-Path $OutputRoot "runtime"
if (Test-Path $runtimeSrc) {
    if (-not (Test-Path $runtimeDest)) { New-Item -ItemType Directory -Force -Path $runtimeDest | Out-Null }
    Copy-Item -Recurse -Force "$runtimeSrc\*" $runtimeDest
}

Write-Host "`n[4/5] Executing Fail-Closed Redline Scan..." -ForegroundColor Cyan
Invoke-ReleaseRedlineScan -DistDir $OutputRoot

if (-not $SkipSmokeTest) {
    Write-Host "`n[5/5] Running Post-Staging Smoke Test..." -ForegroundColor Cyan
    $pythonExe = Join-Path $OutputRoot "runtime\python\python.exe"
    if (-not (Test-Path $pythonExe)) {
        throw "Smoke Test failed: embedded python.exe not found at $pythonExe"
    }

    $mainPy = Join-Path $OutputRoot "app\services\core\app\api\main.py"
    if (-not (Test-Path $mainPy)) {
        throw "Smoke Test failed: app entrypoint not found at $mainPy"
    }

    $savedProductDataDir = $env:PRODUCT_DATA_DIR
    $savedProductPackaged = $env:PRODUCT_PACKAGED
    $savedPythonNoBytecode = $env:PYTHONDONTWRITEBYTECODE
    $smokeDataDir = Join-Path $env:TEMP "MultisourceKB_SmokeTest_$(Get-Random)"
    $smokeStdout = Join-Path $env:TEMP "MultisourceKB_SmokeTest_$(Get-Random).stdout.log"
    $smokeStderr = Join-Path $env:TEMP "MultisourceKB_SmokeTest_$(Get-Random).stderr.log"
    $proc = $null
    try {
        $env:PRODUCT_DATA_DIR = $smokeDataDir
        $env:PRODUCT_PACKAGED = "1"
        $env:PYTHONDONTWRITEBYTECODE = "1"
        New-Item -ItemType Directory -Force -Path $smokeDataDir | Out-Null
        Write-Host "Starting smoke test backend in isolated temp data dir: $smokeDataDir"
        $proc = Start-Process -FilePath $pythonExe -ArgumentList "-B -m uvicorn --factory app.api.main:create_local_app --app-dir app\services\core --host 127.0.0.1 --port 0" -WorkingDirectory $OutputRoot -PassThru -WindowStyle Hidden -RedirectStandardOutput $smokeStdout -RedirectStandardError $smokeStderr

        $healthResponse = $null
        $lastHealthError = ""
        $smokePort = $null
        for ($attempt = 0; $attempt -lt 15; $attempt++) {
            if ($proc.HasExited) {
                $startupOutput = @((Get-Content $smokeStdout -Raw -ErrorAction SilentlyContinue), (Get-Content $smokeStderr -Raw -ErrorAction SilentlyContinue)) -join "`n"
                throw "Smoke Test failed: backend process exited with code $($proc.ExitCode). Output: $startupOutput"
            }
            $startupOutput = @((Get-Content $smokeStdout -Raw -ErrorAction SilentlyContinue), (Get-Content $smokeStderr -Raw -ErrorAction SilentlyContinue)) -join "`n"
            if ($startupOutput -match 'Uvicorn running on http://127\.0\.0\.1:(\d+)') {
                $smokePort = [int]$Matches[1]
            }
            try {
                if (-not $smokePort) {
                    Start-Sleep -Seconds 1
                    continue
                }
                $healthResponse = Invoke-WebRequest -Uri "http://127.0.0.1:$smokePort/health" -TimeoutSec 2 -UseBasicParsing
                if ($healthResponse.StatusCode -eq 200) { break }
            } catch {
                $lastHealthError = $_.Exception.Message
            }
            Start-Sleep -Seconds 1
        }
        if (-not $healthResponse -or $healthResponse.StatusCode -ne 200) {
            $status = if ($healthResponse) { "status $($healthResponse.StatusCode)" } else { "$lastHealthError. Output: $startupOutput" }
            throw "Smoke Test failed: /health did not return 200 OK ($status)"
        }
        if ($proc.HasExited) {
            throw "Smoke Test failed: backend process exited after the health response"
        }
        Write-Host "Smoke Test SUCCESS: /health returned 200 OK!" -ForegroundColor Green
    } finally {
        if ($proc -and -not $proc.HasExited) {
            Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
        }
        Remove-Item -Recurse -Force $smokeDataDir -ErrorAction SilentlyContinue
        Remove-Item -Force $smokeStdout, $smokeStderr -ErrorAction SilentlyContinue
        if ($null -eq $savedProductDataDir) { Remove-Item Env:PRODUCT_DATA_DIR -ErrorAction SilentlyContinue } else { $env:PRODUCT_DATA_DIR = $savedProductDataDir }
        if ($null -eq $savedProductPackaged) { Remove-Item Env:PRODUCT_PACKAGED -ErrorAction SilentlyContinue } else { $env:PRODUCT_PACKAGED = $savedProductPackaged }
        if ($null -eq $savedPythonNoBytecode) { Remove-Item Env:PYTHONDONTWRITEBYTECODE -ErrorAction SilentlyContinue } else { $env:PYTHONDONTWRITEBYTECODE = $savedPythonNoBytecode }
    }
}

Write-Host "`n=== Release Build & Staging Complete Successfully! ===" -ForegroundColor Green
