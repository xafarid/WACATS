@echo off
title WACAT Scrapper - Setup
echo ============================================
echo   WACAT Scrapper - One-Time Setup
echo ============================================
echo.

echo [1/3] Installing Python packages ...
pip install playwright Pillow requests
echo.

echo [2/3] Installing Playwright Chromium browser ...
python -m playwright install chromium
echo.

echo [3/3] Done!
echo.
echo ============================================
echo   Setup selesai. Running klik "run.bat" atau CLI ./run.bat untuk
echo   memulai scraping.
echo ============================================
pause
