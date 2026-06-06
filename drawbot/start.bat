@echo off
echo ============================================
echo   Starting DrawBot...
echo ============================================
pip install -r requirements.txt --quiet
start python server.py
timeout /t 2 >nul
start http://localhost:5000
