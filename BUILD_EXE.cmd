@echo off
rem Developer-only build script for the ERICA access analyzer desktop EXE (ASCII only).
rem End users never run this. They only double-click the EXE in release\.
setlocal
cd /d "%~dp0"
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo [ERROR] .venv not found. Create it first:  python -m venv .venv
  goto :fail
)
echo [1/5] Installing pinned build requirements into .venv ...
"%PY%" -m pip install --disable-pip-version-check -q -r requirements-build.txt
if errorlevel 1 goto :fail
echo [2/5] Running automated tests ...
"%PY%" -m unittest discover -s tests
if errorlevel 1 (
  echo [ERROR] Tests failed. Nothing was built.
  goto :fail
)
echo [3/5] Making the app icon ...
"%PY%" build\make_icon.py build\app.ico
if errorlevel 1 goto :fail
echo [4/5] Building with PyInstaller ^(onedir, windowed^) ...
"%PY%" -m PyInstaller --noconfirm --clean --distpath release --workpath build\work build\ERICA_Access_Analyzer.spec
if errorlevel 1 goto :fail
echo [5/5] Checking the release folder and making the ZIP ...
"%PY%" build\make_release.py
if errorlevel 1 goto :fail
echo BUILD SUCCESS
exit /b 0
:fail
echo BUILD FAILED
if not defined NOPAUSE pause
exit /b 1
