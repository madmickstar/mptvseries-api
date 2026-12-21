@echo off
rem Creates .venv, installs mptvseries-api into it and prepares .env. Safe to run again after an update.
setlocal
cd /d "%~dp0"

set "PY=py -3"
%PY% --version >nul 2>&1
if errorlevel 1 set "PY=python"
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if errorlevel 1 goto nopython

if exist ".venv\Scripts\python.exe" goto install
echo Creating virtual environment...
%PY% -m venv .venv
if errorlevel 1 goto failed

:install
echo Installing mptvseries-api...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -e .
if errorlevel 1 goto failed

if not exist "certs" mkdir "certs"
if exist ".env" goto done
copy ".env.example" ".env" >nul
if errorlevel 1 goto failed
echo Created .env from .env.example.

:done
echo.
echo Install complete.
echo   1. Edit .env and set your provider and API key.
echo   2. Put cert.pem and key.pem in the certs folder.
echo   3. Run start.bat
echo.
pause
exit /b 0

:nopython
echo Python 3.10 or newer was not found. Install it from https://www.python.org/downloads/
echo and tick "Add python.exe to PATH", then run install.bat again.
pause
exit /b 1

:failed
echo.
echo Install failed. See the messages above.
pause
exit /b 1
