@echo off
setlocal

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

pushd "%~dp0" >nul 2>&1
if errorlevel 1 cd /d "%~dp0"

echo ============================================================
echo   Zoom2Guide Lite - Local Study Guide Generator
echo ============================================================
echo.

REM 1. Find a working Python 3.10+ interpreter
set "PYTHON_CMD="

where py >nul 2>&1
if errorlevel 1 goto check_python
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if errorlevel 1 goto check_python
set "PYTHON_CMD=py -3"
goto python_found

:check_python
where python >nul 2>&1
if errorlevel 1 goto no_python
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if errorlevel 1 goto no_python
set "PYTHON_CMD=python"
goto python_found

:no_python
echo [ERROR] Python 3.10 or newer was not found on PATH.
echo Please install Python from: https://www.python.org/downloads/
echo Make sure to check "Add Python to PATH" during installation.
pause
exit /b 1

:python_found
echo [INFO] Using Python command: %PYTHON_CMD%

REM 2. Create or repair .venv if missing or broken
set "VENV_PY=%~dp0.venv\Scripts\python.exe"
if not exist "%VENV_PY%" goto create_venv
"%VENV_PY%" -c "import sys" >nul 2>&1
if not errorlevel 1 goto venv_ready
echo [INFO] Existing .venv is broken - recreating it...
rmdir /s /q "%~dp0.venv" >nul 2>&1

:create_venv
echo [1/3] Creating virtual environment in .venv ...
%PYTHON_CMD% -m venv "%~dp0.venv"
if errorlevel 1 goto venv_failed
if not exist "%VENV_PY%" goto venv_failed
goto venv_ready

:venv_failed
echo [ERROR] Failed to create virtual environment at:
echo         %VENV_PY%
pause
exit /b 1

:venv_ready
REM Ensure pip exists inside .venv
"%VENV_PY%" -m pip --version >nul 2>&1
if not errorlevel 1 goto install_deps
echo [INFO] Bootstrapping pip inside .venv ...
"%VENV_PY%" -m ensurepip --upgrade
if errorlevel 1 goto pip_failed

:install_deps
echo [2/3] Installing / verifying Python packages...
"%VENV_PY%" -m pip install --prefer-binary -r requirements.txt
if not errorlevel 1 goto verify_core

echo.
echo [WARNING] Full requirements install returned an error.
echo Installing core web server packages so the app can still start...
"%VENV_PY%" -m pip install --prefer-binary fastapi uvicorn jinja2 python-dotenv python-multipart yt-dlp google-genai openai
if errorlevel 1 goto pip_failed

:verify_core
"%VENV_PY%" -c "import fastapi, uvicorn, jinja2" >nul 2>&1
if not errorlevel 1 goto launch_app

:pip_failed
echo.
echo [ERROR] Failed to install or import core packages inside .venv.
echo Check the error output above and verify your internet connection.
pause
exit /b 1

:launch_app
"%VENV_PY%" -m app.launcher
if errorlevel 1 goto launch_failed
goto done

:launch_failed
echo.
echo [ERROR] Zoom2Guide Lite exited with an error.
pause
exit /b 1

:done
popd >nul 2>&1
endlocal
