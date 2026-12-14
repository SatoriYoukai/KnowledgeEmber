@echo off
setlocal
chcp 65001 >nul
set "KE_ROOT=%~dp0"
if "%KE_ROOT:~-1%"=="\" set "KE_ROOT=%KE_ROOT:~0,-1%"
set "CODEX_EXE=%KE_ROOT%\runtimes\windows-x64-codex\codex.exe"
if not exist "%CODEX_EXE%" (
  echo [错误] 未找到随盘 Codex CLI：%CODEX_EXE%
  exit /b 1
)
set "CODEX_HOME=%KE_ROOT%\user\codex-home"
set "TEMP=%KE_ROOT%\work\codex-temp"
set "TMP=%TEMP%"
set "PATH=%KE_ROOT%\runtimes\windows-x64-codex;%PATH%"
if not exist "%CODEX_HOME%" mkdir "%CODEX_HOME%"
if not exist "%TEMP%" mkdir "%TEMP%"
if not exist "%KE_ROOT%\user\workspace" mkdir "%KE_ROOT%\user\workspace"
cd /d "%KE_ROOT%\user\workspace"
if "%~1"=="" (
  "%CODEX_EXE%" --skip-git-repo-check
) else (
  "%CODEX_EXE%" %*
)
endlocal
