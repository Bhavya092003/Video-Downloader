@echo off
cd /d "%~dp0"

if not exist venv (
    echo Creating virtual environment...
    python -m venv venv
)

call venv\Scripts\activate.bat

echo Installing requirements...
python -m pip install -r requirements.txt --quiet

echo Updating yt-dlp to the latest version...
python -m pip install -U yt-dlp --quiet

where ffmpeg >nul 2>nul
if errorlevel 1 (
    echo.
    echo FFmpeg was not found. Install it with:
    echo     winget install Gyan.FFmpeg
    echo Then close this window, open a new one, and run run.bat again.
    pause
    exit /b 1
)

echo.
echo Open http://127.0.0.1:8000 in your browser. Press Ctrl+C to stop.
python -m app.main
pause
