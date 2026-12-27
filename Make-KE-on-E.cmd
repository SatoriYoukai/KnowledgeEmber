@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "SCRIPT_DIR=%~dp0"
set "ERRORLEVEL="
chcp 65001 >nul
set "PYTHONUTF8=1"
set "KE_DEST=%KE_DESTINATION%"
set "KE_EXTRA_ARGS="
set "KE_IS_PLAN=0"
set "KE_FIRST_SEEN=0"
if /I "%CI%"=="true" set "KE_NON_INTERACTIVE=1"
if "%CI%"=="1" set "KE_NON_INTERACTIVE=1"

:parse_loop
if "%~1"=="" goto check_empty
if /I "%~1"=="--non-interactive" goto mark_noninteractive
if /I "%~1"=="-NonInteractive" goto mark_noninteractive
if /I "%~1"=="--plan" set "KE_IS_PLAN=1"
if "%KE_FIRST_SEEN%"=="1" goto append_extra
set "KE_FIRST_SEEN=1"
set "KE_FIRST_ARG=%~1"
goto check_first_arg

:mark_noninteractive
set "KE_NON_INTERACTIVE=1"
shift /1
goto parse_loop

:check_first_arg
if "%KE_FIRST_ARG:~0,1%"=="-" goto append_extra
set "KE_DEST=%~1"
shift /1
goto parse_loop

:append_extra
set "KE_ARG=%~1"
if "%KE_ARG:~-1%"=="\" set "KE_ARG=%KE_ARG%."
set KE_EXTRA_ARGS=%KE_EXTRA_ARGS% "%KE_ARG%"
shift /1
goto parse_loop

:check_empty
rem Only a missing argument has no raw token. Reject explicit empty quotes.
if [%1]==[] goto resolve_dest
echo Empty argument is not allowed. 1>&2
exit /b 2

:resolve_dest
if not defined KE_DEST set "KE_DEST=%SCRIPT_DIR%.ke\preview-v0.2"

:trim_dest_slash
if not "%KE_DEST:~-1%"=="\" goto dest_ready
if "%KE_DEST:~-2,1%"==":" goto dest_drive_root
set "KE_DEST=%KE_DEST:~0,-1%"
goto trim_dest_slash

:dest_drive_root
rem Append a trailing dot so a bare drive root like E:\ never escapes the closing quote in C argv parsing.
set "KE_DEST_ARG=%KE_DEST%."
goto find_python

:dest_ready
set "KE_DEST_ARG=%KE_DEST%"

:find_python
python -B -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>nul
if not errorlevel 1 goto use_python
py -3 -B -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>nul
if errorlevel 1 goto missing_python
py -3 -B "%SCRIPT_DIR%prepare-ke.py" --destination "%KE_DEST_ARG%" %KE_EXTRA_ARGS%
goto prepared

:use_python
python -B "%SCRIPT_DIR%prepare-ke.py" --destination "%KE_DEST_ARG%" %KE_EXTRA_ARGS%

:prepared
set "KE_STATUS=%ERRORLEVEL%"
if not "%KE_STATUS%"=="0" goto done
if "%KE_IS_PLAN%"=="1" goto done
if "%KE_NON_INTERACTIVE%"=="1" goto done
if exist "%KE_DEST%\guide.html" start "" "%KE_DEST%\guide.html"
goto done

:missing_python
echo 制盘电脑需要 Python 3.10 或更新版本。
set "KE_STATUS=1"

:done
if not "%KE_NON_INTERACTIVE%"=="1" pause
exit /b %KE_STATUS%
