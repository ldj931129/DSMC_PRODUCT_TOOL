@echo off
REM Run DSMC PRODUCT TOOL from source (development PC). Service PCs use the built EXE.
cd /d "%~dp0"
py -3 -c "import PySide6, paramiko" >nul 2>nul
if errorlevel 1 (
  echo Installing PySide6-Essentials and paramiko once...
  py -3 -m pip install PySide6-Essentials paramiko
  if errorlevel 1 goto fail
)
start "" pyw.exe -3 "%~dp0dsmc_lite.pyw"
exit /b 0
:fail
echo Python 3.10~3.13 and internet are required. Or use the built EXE.
pause
exit /b 1
