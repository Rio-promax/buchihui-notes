param(
    [string]$LogDirectory = $(Join-Path $env:LOCALAPPDATA 'MultisourceKB\logs')
)

$ErrorActionPreference = 'Stop'
$utf8 = [System.Text.UTF8Encoding]::new($false)
$workDirectory = Join-Path $env:TEMP ('diagnostic-' + [guid]::NewGuid().ToString('N'))
$logOutputDirectory = Join-Path $workDirectory 'logs'
$desktop = [Environment]::GetFolderPath('Desktop')
$archivePath = Join-Path $desktop ('diagnostic-info-' + (Get-Date -Format 'yyyyMMdd-HHmm') + '.zip')

function Protect-LogText([string]$Text) {
    $Text = [regex]::Replace(
        $Text,
        '(?i)(?<prefix>\b[A-Z]:(?:\\+|/)Users(?:\\+|/))[^\\/]+',
        '${prefix}<user>'
    )
    $Text = [regex]::Replace(
        $Text,
        '(?i)(?<prefix>(?<![\w.])/(?:Users|home)/)[^/]+',
        '${prefix}<user>'
    )
    $Text = [regex]::Replace($Text, '(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+', 'Bearer [REDACTED]')
    $Text = [regex]::Replace($Text, '(?i)\bBasic\s+[A-Za-z0-9+/=]+', 'Basic [REDACTED]')
    $Text = [regex]::Replace($Text, '(?i)(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{8,}', 'sk-[REDACTED]')

    $contentPattern = @'
(?im)(?<key>(?<![A-Za-z0-9_])(?:request[-_]?body|body|payload|transcript|prompt|messages|title|source[-_]?url|canonical[-_]?url|content[-_]?url|url|link|request[-_]?headers|headers|cookie|set[-_]?cookie))(?<separator>\s*["']?\s*[:=]\s*)[^\r\n]*
'@
    $Text = [regex]::Replace($Text, $contentPattern, {
        param($match)
        $match.Groups['key'].Value + $match.Groups['separator'].Value + '[REDACTED]'
    })

    $secretPattern = @'
(?i)(?<key>(?<![A-Za-z0-9_])(?:authorization|proxy[-_]?authorization|auth|cookie|set[-_]?cookie|x[-_]?api[-_]?key|api[-_]?key|key|access[-_]?token|refresh[-_]?token|id[-_]?token|token|password|passwd|secret|client[-_]?secret|session(?:[-_]?(?:id|key))?|signature|sessdata|bili_jct|dedeuserid(?:__ckmd5)?|z_c0|web_session|a1|w_rid|sign))(?<separator>\s*["']?\s*[:=]\s*)(?<value>"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;&\[\]}\)"']+)
'@
    $Text = [regex]::Replace($Text, $secretPattern, {
        param($match)
        $match.Groups['key'].Value + $match.Groups['separator'].Value + '[REDACTED]'
    })
    [regex]::Replace(
        $Text,
        '(?i)https?://(?:www\.)?(?:bilibili\.com|b23\.tv|youtube\.com|youtu\.be|xiaohongshu\.com|xhslink\.com|zhihu\.com|douyin\.com|iesdouyin\.com)[^\s"''<>\])}]*',
        '[CONTENT_URL_REDACTED]'
    )
}

function Read-RecentLogText([string]$Path, [long]$MaxBytes) {
    $share = [System.IO.FileShare]::ReadWrite -bor [System.IO.FileShare]::Delete
    $stream = [System.IO.File]::Open($Path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, $share)
    try {
        $start = [Math]::Max(0, $stream.Length - $MaxBytes)
        $stream.Position = $start
        $reader = [System.IO.StreamReader]::new($stream, [System.Text.Encoding]::UTF8, $true, 4096, $true)
        try {
            if ($start -gt 0) { $null = $reader.ReadLine() }
            return $reader.ReadToEnd()
        }
        finally { $reader.Dispose() }
    }
    finally { $stream.Dispose() }
}

function Write-LogFiles([string[]]$Names, [long]$Budget) {
    $remaining = $Budget
    foreach ($name in $Names) {
        if ($remaining -le 0) { break }
        $path = Join-Path $LogDirectory $name
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { continue }
        try {
            $item = Get-Item -LiteralPath $path -Force
            if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) { continue }
            $safeText = Protect-LogText (Read-RecentLogText $path $remaining)
            $bytes = $utf8.GetBytes($safeText)
            if ($bytes.Length -gt $remaining) {
                $start = $bytes.Length - [int]$remaining
                $tail = New-Object byte[] ([int]$remaining)
                [Array]::Copy($bytes, $start, $tail, 0, $tail.Length)
                $newline = [Array]::IndexOf($tail, [byte]10)
                if ($newline -lt 0) { continue }
                $bytes = New-Object byte[] ($tail.Length - $newline - 1)
                [Array]::Copy($tail, $newline + 1, $bytes, 0, $bytes.Length)
            }
            if ($bytes.Length -eq 0) { continue }
            [System.IO.File]::WriteAllBytes((Join-Path $logOutputDirectory $name), $bytes)
            $remaining -= $bytes.Length
        }
        catch [System.IO.IOException] { continue }
        catch [System.UnauthorizedAccessException] { continue }
    }
    return $Budget - $remaining
}

try {
    New-Item -ItemType Directory -Path $logOutputDirectory -Force | Out-Null
    $canCollectLogs = $false
    if (Test-Path -LiteralPath $LogDirectory -PathType Container) {
        try {
            $logRoot = Get-Item -LiteralPath $LogDirectory -Force
            $canCollectLogs = ($logRoot.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -eq 0
        }
        catch { }
    }
    $startupBytes = 0
    if ($canCollectLogs) {
        $startupBytes = Write-LogFiles @('startup.log', 'startup.log.1') 262144
        $shellBytes = Write-LogFiles @('desktop-shell.log', 'desktop-shell.log.1', 'shell.log', 'shell.log.1') 262144
        $backendNames = @('backend.log', 'backend.log.1', 'backend.log.2', 'backend.log.3', 'backend.log.4', 'backend.log.5')
        $null = Write-LogFiles $backendNames (8388608 - $startupBytes - $shellBytes)
    }

    $os = $null
    try { $os = Get-CimInstance Win32_OperatingSystem -ErrorAction Stop } catch { }
    $runtimeVersions = @()
    if (Get-Command dotnet -ErrorAction SilentlyContinue) {
        try {
            foreach ($line in (& dotnet --list-runtimes 2>$null)) {
                $parts = ($line -split '\s+') | Where-Object { $_ }
                if ($parts.Count -ge 2) { $runtimeVersions += ($parts[0] + ' ' + $parts[1]) }
            }
        }
        catch { }
    }
    $webViewVersion = $null
    foreach ($registryPath in @(
        'HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F1E8E4B7-5D13-4D08-8E6A-9A5E0B89E3F5}',
        'HKLM:\SOFTWARE\Microsoft\EdgeUpdate\Clients\{F1E8E4B7-5D13-4D08-8E6A-9A5E0B89E3F5}'
    )) {
        if (-not $webViewVersion -and (Test-Path $registryPath)) {
            $webViewVersion = (Get-ItemProperty $registryPath -ErrorAction SilentlyContinue).pv
        }
    }
    $portInUse = $false
    try { $portInUse = [bool](Get-NetTCPConnection -LocalPort 8765 -ErrorAction Stop) } catch { }
    $windowsVersion = if ($os) { $os.Version } else { $null }
    $windowsBuild = if ($os) { $os.BuildNumber } else { $null }
    $system = [ordered]@{
        windows_version = $windowsVersion
        windows_build = $windowsBuild
        dotnet_runtimes = $runtimeVersions
        webview2_version = $webViewVersion
        port_8765_in_use = $portInUse
    }
    [System.IO.File]::WriteAllBytes((Join-Path $workDirectory 'system.json'), ($utf8.GetBytes(($system | ConvertTo-Json -Depth 4))))

    Compress-Archive -Path (Join-Path $workDirectory '*') -DestinationPath $archivePath -Force
    if ((Get-Item -LiteralPath $archivePath).Length -gt 10485760) {
        foreach ($name in @('backend.log.5', 'backend.log.4', 'backend.log.3', 'backend.log.2', 'backend.log.1', 'backend.log')) {
            $candidate = Join-Path $logOutputDirectory $name
            if (Test-Path -LiteralPath $candidate) {
                Remove-Item -LiteralPath $candidate -Force
                Compress-Archive -Path (Join-Path $workDirectory '*') -DestinationPath $archivePath -Force
                if ((Get-Item -LiteralPath $archivePath).Length -le 10485760) { break }
            }
        }
    }
    if ((Get-Item -LiteralPath $archivePath).Length -gt 10485760) { throw 'diagnostic_bundle_too_large' }
    Write-Host "Diagnostic package created: $archivePath"
}
finally {
    $tempRoot = [System.IO.Path]::GetFullPath($env:TEMP).TrimEnd('\') + '\'
    $resolvedWork = [System.IO.Path]::GetFullPath($workDirectory)
    if ($resolvedWork.StartsWith($tempRoot, [System.StringComparison]::OrdinalIgnoreCase) -and (Test-Path -LiteralPath $resolvedWork)) {
        Remove-Item -LiteralPath $resolvedWork -Recurse -Force
    }
}
