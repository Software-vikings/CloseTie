@echo off
rem Double-click to open CloseTie on Windows. Nothing is installed and nothing leaves this computer.
cd /d "%~dp0"
set "PY="
for %%C in ("py -3" "python" "python3") do call :try %%~C
if not defined PY goto nopython
echo Starting CloseTie. Keep this window open while you work.
set "PYTHONPATH=src"
%PY% -m closetie ui %*
if errorlevel 1 pause
exit /b

:try
if defined PY exit /b
%* -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 set "PY=%*"
exit /b

:nopython
echo.
echo CloseTie needs Python 3.10 or newer, and none was found on this computer.
echo.
echo 1. Open your web browser and go to python.org/downloads
echo 2. Download the latest Python for Windows. In the installer, tick "Add python.exe to PATH".
echo 3. When it finishes, double-click "Start CloseTie" again.
echo.
pause
exit /b 1
