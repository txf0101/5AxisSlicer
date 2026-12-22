@echo off
setlocal
cd /d "%~dp0"

set "PYTHON_EXE="
if exist "tmp\pytest9\Scripts\python.exe" set "PYTHON_EXE=tmp\pytest9\Scripts\python.exe"
if not defined PYTHON_EXE if exist ".venv\Scripts\python.exe" set "PYTHON_EXE=.venv\Scripts\python.exe"
if not defined PYTHON_EXE (
    where python >nul 2>nul && set "PYTHON_EXE=python"
)

if not defined PYTHON_EXE (
    echo [ERROR] Python not found.
    pause
    exit /b 1
)

set "PYTHONPATH=%CD%\src"
echo Starting 5AxisSclicer with: %PYTHON_EXE%
"%PYTHON_EXE%" "run_app.py" %*
if errorlevel 1 (
    echo.
    echo [ERROR] 5AxisSclicer exited with code %errorlevel%.
    pause
)
endlocal