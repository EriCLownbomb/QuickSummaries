@echo off
chcp 65001 >nul
setlocal EnableExtensions EnableDelayedExpansion

cd /d "%~dp0"

echo ============================================================
echo   Zoom2Guide Lite — מפעיל מקומי למדריכי לימוד אינטראקטיביים
echo ============================================================
echo.

REM 1. בדיקת Python
set "PYTHON_CMD="
where py >nul 2>&1
if %ERRORLEVEL% EQU 0 (
    py -3 --version >nul 2>&1
    if !ERRORLEVEL! EQU 0 set "PYTHON_CMD=py -3"
)
if not defined PYTHON_CMD (
    where python >nul 2>&1
    if %ERRORLEVEL% EQU 0 set "PYTHON_CMD=python"
)
if not defined PYTHON_CMD (
    echo [שגיאה] לא נמצא Python 3.10+ במערכת.
    echo אנא התקינו Python מכתובת: https://www.python.org/downloads/
    echo שימו לב לסמן "Add Python to PATH" בזמן ההתקנה.
    pause
    exit /b 1
)

REM 2. יצירת סביבה וירטואלית אם אינה קיימת
if not exist ".venv\Scripts\python.exe" (
    echo [1/4] יוצר סביבה וירטואלית (.venv^)...
    %PYTHON_CMD% -m venv .venv
    if !ERRORLEVEL! NEQ 0 (
        echo [שגיאה] יצירת הסביבה הווירטואלית נכשלה.
        pause
        exit /b 1
    )
)

REM 3. הפעלת הסביבה והתקנת חבילות
call ".venv\Scripts\activate.bat"
echo [2/4] מתקין / מעדכן חבילות Python מתוך requirements.txt...
python -m pip install --upgrade pip >nul 2>&1
pip install -r requirements.txt
if %ERRORLEVEL% NEQ 0 (
    echo [אזהרה] חלק מהחבילות לא הותקנו כראוי. בדקו חיבור אינטרנט או שגיאות למעלה.
    pause
)

REM 4. יצירת .env אם חסר
if not exist ".env" if exist ".env.example" (
    copy /Y ".env.example" ".env" >nul
    echo [מידע] נוצר קובץ .env ראשוני מתוך .env.example.
)

REM 5. בדיקת ffmpeg
where ffmpeg >nul 2>&1
if %ERRORLEVEL% NEQ 0 (
    echo.
    echo [אזהרה] ffmpeg לא נמצא ב-PATH!
    echo דחיסת האודיו וחיתוך השקט דורשים ffmpeg. להתקנה מהירה ב-Windows הריצו:
    echo     winget install Gyan.FFmpeg
    echo המערכת תמשיך לפעול ותציג הנחיית התקנה גם בממשק הדפדפן.
    echo.
)

echo [3/4] מפעיל את שרת Zoom2Guide Lite בכתובת http://localhost:8000 ...
echo [4/4] פותח את הדפדפן... (לעצירה לחצו Ctrl+C)
echo.

REM פתיחת הדפדפן ברקע לאחר השהיה קצרה
start "" /b cmd /c "timeout /t 2 /nobreak >nul && start http://localhost:8000"

python -m uvicorn app.main:app --host 127.0.0.1 --port 8000

endlocal
