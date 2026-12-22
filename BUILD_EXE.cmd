@echo off
REM DSMC PRODUCT TOOL EXE build. First run installs PySide6/PyInstaller (several minutes); later runs reuse them (about 1 minute).
cd /d "%~dp0"
if not exist .buildenv\Scripts\python.exe (
  py -3 -m venv .buildenv
  if errorlevel 1 goto fail
)
.buildenv\Scripts\python.exe -c "import PySide6, paramiko, PyInstaller, truststore, certifi" >nul 2>nul
if errorlevel 1 (
  .buildenv\Scripts\python.exe -m pip install "pyinstaller>=6.9" PySide6-Essentials paramiko truststore certifi
  if errorlevel 1 goto fail
)
REM PyInstaller 6.9+ needed (clean start of the restarted exe after a self-update)
.buildenv\Scripts\python.exe -c "import PyInstaller,sys; sys.exit(0 if tuple(int(x) for x in PyInstaller.__version__.split('.')[:2])>=(6,9) else 1)" >nul 2>nul
if errorlevel 1 (
  .buildenv\Scripts\python.exe -m pip install -U "pyinstaller>=6.9"
  if errorlevel 1 goto fail
)
REM update.json (GitHub repo + read token) is built into the exe when it exists here
set "EXTRA="
if exist update.json set "EXTRA=--add-data update.json;."
.buildenv\Scripts\python.exe -m PyInstaller --noconfirm --onefile --windowed --collect-all paramiko --hidden-import truststore --collect-data certifi --exclude-module tkinter --name DSMC_PRODUCT_TOOL --add-data "pi;pi" %EXTRA% dsmc_lite.pyw
if errorlevel 1 goto fail
echo.
echo EXE: %CD%\dist\DSMC_PRODUCT_TOOL.exe
if /i not "%~1"=="nopause" pause
exit /b 0
:fail
echo Build failed. Check Python installation and internet connection.
if /i not "%~1"=="nopause" pause
exit /b 1
