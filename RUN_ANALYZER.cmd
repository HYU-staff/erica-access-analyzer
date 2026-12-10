@echo off
rem ERICA access analyzer - local launcher (ASCII only; paths come from %~dp0)
setlocal
cd /d "%~dp0"
title ERICA access analyzer (local)

set "PYEXE="
where py >nul 2>nul && set "PYEXE=py -3"
if not defined PYEXE (where python >nul 2>nul && set "PYEXE=python")
if not defined PYEXE (
  echo [ERROR] Python 3.10 or newer is not installed.
  echo         Install Python from python.org for your user account, then run this file again.
  goto :fail
)
%PYEXE% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"
if errorlevel 1 (
  echo [ERROR] Python 3.10 or newer is required.
  %PYEXE% --version
  goto :fail
)

if not exist ".venv\Scripts\python.exe" (
  echo Creating a private Python environment in this folder ^(.venv^) ...
  %PYEXE% -m venv .venv
  if errorlevel 1 (
    echo [ERROR] Could not create .venv. Check disk space and folder permissions.
    goto :fail
  )
)

".venv\Scripts\python.exe" -c "import openpyxl" >nul 2>nul
if errorlevel 1 (
  echo The Excel library openpyxl is needed ^(see requirements.txt^).
  echo It will be installed into .venv in this folder only. No administrator rights are used.
  if not defined NOPROMPT (
    choice /c YN /m "Install now from the Python package index"
    if errorlevel 2 goto :fail
  )
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
  if errorlevel 1 (
    echo [ERROR] Package install failed. Check the internet connection or proxy, or ask IT.
    goto :fail
  )
)

echo Starting the analyzer at http://127.0.0.1:8788/  ^(this PC only^)
echo To stop: press the quit button on the page, or press Ctrl+C in this window.
".venv\Scripts\python.exe" server.py %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" goto :fail
exit /b 0

:fail
echo.
echo The analyzer did not start or stopped with an error.
if not defined NOPAUSE pause
exit /b 1
