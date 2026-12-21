@echo off
rem Starts the proxy.
rem   start.bat               run by hand; the window stays open if it fails
rem   start.bat /scheduled    for Windows Task Scheduler; never waits for a key press
rem Any other options are passed to "serve", for example: start.bat --port 9443
setlocal
rem Task Scheduler starts in System32; .env, certs, logs and .cache are relative to this folder.
cd /d "%~dp0"

set "SCHEDULED="
if /i not "%~1"=="/scheduled" goto check
set "SCHEDULED=1"
shift

:check
if not exist ".venv\Scripts\python.exe" goto noinstall
if not exist ".env" goto noenv
if defined SCHEDULED goto scheduled

".venv\Scripts\python.exe" -m mptvseries_api.cli serve %1 %2 %3 %4 %5 %6 %7 %8 %9
set "RC=%errorlevel%"
if "%RC%"=="0" exit /b 0
echo.
echo mptvseries-api stopped with exit code %RC%.
pause
exit /b %RC%

:scheduled
rem The app writes its own rotating log (LOG_FILE). startup-error.log catches anything that fails
rem before logging is running, such as a bad setting in .env. It is overwritten on each start.
if not exist "logs" mkdir "logs"
set "LOG_TO_CONSOLE=false"
".venv\Scripts\python.exe" -m mptvseries_api.cli serve %1 %2 %3 %4 %5 %6 %7 %8 %9 2>"logs\startup-error.log"
exit /b %errorlevel%

:noinstall
echo .venv was not found. Run install.bat first.
goto stop

:noenv
echo .env was not found. Run install.bat, or copy .env.example to .env and edit it.

:stop
if not defined SCHEDULED pause
exit /b 1
