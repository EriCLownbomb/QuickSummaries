@echo off
setlocal EnableExtensions EnableDelayedExpansion

cd /d "%~dp0"

echo ============================================================
echo   Zoom2Guide Lite - Local Study Guide Generator
echo ============================================================
echo.

REM 1. Locate Python 3.10+
set "PYTHON_CMD="
where py >nul 2>&1
if %ERRORLEVEL% EQU 0 (
    py -3 --version >nul 2>&1
    if !ERRORLEVEL! EQU 0 set "PYTHON_CMD=py -3"
)
if not defined PYTHON_CMD (
    where python >nul 2>&1
    if %ERRORLEVEL% EQU 0 (
        python --version >nul 2>&1
        if !ERRORLEVEL! EQU 0 set "PYTHON_CMD=python"
    )
)
if not defined PYTHON_CMD (
    echo [ERROR] Python 3.10+ was not found on PATH.
    echo Please install Python from: https://www.python.org/downloads/
    echo Make sure to check "Add Python to PATH" during installation.
    pause
    exit /b 1
)

REM 2. Create virtual environment if missing
set "VENV_PY=%~dp0.venv\Scripts\python.exe"
if not exist "%VENV_PY%" (
    echo [1/4] Creating virtual environment (.venv)...
    %PYTHON_CMD% -m venv .venv
    if !ERRORLEVEL! NEQ 0 (
        echo [ERROR] Failed to create virtual environment.
        pause
        exit /b 1
    )
)

REM 3. Activate venv and install dependencies using venv Python directly
call "%~dp0.venv\Scripts\activate.bat"
echo [2/4] Installing / updating Python packages from requirements.txt...
"%VENV_PY%" -m pip install --upgrade pip >nul 2>&1
"%VENV_PY%" -m pip install -r requirements.txt
if %ERRORLEVEL% NEQ 0 (
    echo.
    echo [ERROR] Failed to install dependencies from requirements.txt.
    echo Check the error output above and verify your internet connection.
    pause
    exit /b 1
)

REM 4. Create .env from .env.example if missing
if not exist ".env" (
    if exist ".env.example" (
        copy /Y ".env.example" ".env" >nul
        echo [INFO] Created initial .env from .env.example.
    )
)

REM 5. Check ffmpeg availability
where ffmpeg >nul 2>&1
if %ERRORLEVEL% NEQ 0 (
    echo.
    echo [WARNING] ffmpeg was not found on PATH.
    echo Audio compression and silence trimming require ffmpeg.
    echo Quick install on Windows:
    echo     winget install Gyan.FFmpeg
    echo Then restart this window. The app will still start now.
    echo.
)

echo [3/4] Starting Zoom2Guide Lite server at http://localhost:8000 ...
echo [4/4] Opening browser... (Press Ctrl+C to stop)
echo.

start "" /b cmd /c "timeout /t 2 /nobreak >nul && start http://localhost:8000"

"%VENV_PY%" -m uvicorn app.main:app --host 127.0.0.1 --port 8000
if %ERRORLEVEL% NEQ 0 (
    echo.
    echo [ERROR] Server stopped unexpectedly (exit code %ERRORLEVEL%).
    pause
)

endlocal
