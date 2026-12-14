@echo off
setlocal
chcp 65001 >nul
set "KE_ROOT=%~dp0"
if "%KE_ROOT:~-1%"=="\" set "KE_ROOT=%KE_ROOT:~0,-1%"
set "KE_WEB=%KE_ROOT%\runtimes\windows-x64-ke-web\ke-web.exe"
if not exist "%KE_WEB%" (
  echo [错误] 未找到 ke-web.exe：%KE_WEB%
  exit /b 1
)
set "TEMP=%KE_ROOT%\work\coding-exec-temp"
set "TMP=%TEMP%"
set "CODEX_HOME=%KE_ROOT%\user\codex-home"
if not exist "%TEMP%" mkdir "%TEMP%"
"%KE_WEB%" --cli --root "%KE_ROOT%" %*
endlocal
