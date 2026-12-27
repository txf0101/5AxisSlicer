@echo off
setlocal
cd /d "%~dp0"

set "USE_CONSOLE=0"
set "PASS_ARGS=%*"
if /i not "%~1"=="--console" goto after_args
set "USE_CONSOLE=1"
shift
set "PASS_ARGS="
:collect_args
if "%~1"=="" goto after_args
set "PASS_ARGS=%PASS_ARGS% %1"
shift
goto collect_args
:after_args

set "PYTHONW_EXE="
set "PYTHON_EXE="
if exist "tmp\pytest9\Scripts\pythonw.exe" set "PYTHONW_EXE=tmp\pytest9\Scripts\pythonw.exe"
if not defined PYTHONW_EXE if exist ".venv\Scripts\pythonw.exe" set "PYTHONW_EXE=.venv\Scripts\pythonw.exe"
if not defined PYTHONW_EXE (
    for /f "delims=" %%I in ('where pythonw 2^>nul') do (
        if not defined PYTHONW_EXE set "PYTHONW_EXE=%%I"
    )
)

if exist "tmp\pytest9\Scripts\python.exe" set "PYTHON_EXE=tmp\pytest9\Scripts\python.exe"
if not defined PYTHON_EXE if exist ".venv\Scripts\python.exe" set "PYTHON_EXE=.venv\Scripts\python.exe"
if not defined PYTHON_EXE (
    for /f "delims=" %%I in ('where python 2^>nul') do (
        if not defined PYTHON_EXE set "PYTHON_EXE=%%I"
    )
)

set "PYTHONPATH=%CD%\src"

if "%USE_CONSOLE%"=="0" if defined PYTHONW_EXE (
    start "" "%PYTHONW_EXE%" "run_app.py" %PASS_ARGS%
    endlocal
    exit /b 0
)

if not defined PYTHON_EXE (
    echo [ERROR] Python not found.
    pause
    exit /b 1
)

echo Starting 5AxisSclicer with: %PYTHON_EXE%
"%PYTHON_EXE%" "run_app.py" %PASS_ARGS%
if errorlevel 1 (
    echo.
    echo [ERROR] 5AxisSclicer exited with code %errorlevel%.
    pause
)
endlocal
