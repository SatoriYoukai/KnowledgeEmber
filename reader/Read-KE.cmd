@echo off
setlocal DisableDelayedExpansion
"%~dp0runtimes\windows-x64-ke-web\ke-web.exe" --root "%~dp0." --open-reader
if errorlevel 1 (
  echo Open guide.html for offline access.
  pause
  exit /b 1
)
endlocal
