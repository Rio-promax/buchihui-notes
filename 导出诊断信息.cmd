@echo off
setlocal EnableExtensions
chcp 65001 >nul 2>&1

set "PRODUCT_DIR=%~dp0"
set "DIAGNOSTIC_SCRIPT="
if exist "%PRODUCT_DIR%export_diagnostic_info.ps1" (
    set "DIAGNOSTIC_SCRIPT=%PRODUCT_DIR%export_diagnostic_info.ps1"
) else if exist "%PRODUCT_DIR%tools\export_diagnostic_info.ps1" (
    set "DIAGNOSTIC_SCRIPT=%PRODUCT_DIR%tools\export_diagnostic_info.ps1"
) else if exist "%PRODUCT_DIR%src\services\core\tools\export_diagnostic_info.ps1" (
    set "DIAGNOSTIC_SCRIPT=%PRODUCT_DIR%src\services\core\tools\export_diagnostic_info.ps1"
)
if not defined DIAGNOSTIC_SCRIPT (
    echo [ERROR] export_diagnostic_info.ps1 not found.
    pause
    exit /b 1
)

if not defined PRODUCT_LOG_DIR (
    if exist "%LOCALAPPDATA%\MultisourceKB\logs" (
        set "PRODUCT_LOG_DIR=%LOCALAPPDATA%\MultisourceKB\logs"
    ) else if exist "%PRODUCT_DIR%local\logs" (
        set "PRODUCT_LOG_DIR=%PRODUCT_DIR%local\logs"
    ) else (
        set "PRODUCT_LOG_DIR=%LOCALAPPDATA%\MultisourceKB\logs"
    )
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%DIAGNOSTIC_SCRIPT%" -LogDirectory "%PRODUCT_LOG_DIR%"
if errorlevel 1 (
  echo [ERROR] Diagnostic export failed.
  pause
  exit /b 1
)
exit /b 0
