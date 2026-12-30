@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "RUNNER=python"
if exist ".venv\Scripts\python.exe" set "RUNNER=.venv\Scripts\python.exe"
"%RUNNER%" -c "import sys;sys.exit(sys.version_info < (3,11))" >nul 2>&1
if errorlevel 1 goto launcher
"%RUNNER%" -m chartprep %*
goto done
:launcher
py -3 -m chartprep %*
:done
set "RESULT=%errorlevel%"
if "%~1"=="" if not "%RESULT%"=="0" pause
exit /b %RESULT%
