@echo off
echo ╔══════════════════════════════════════════════════════╗
echo ║  DrawBot GRBL-SCARA Firmware Flasher                ║
echo ║  Target: Arduino UNO (ATmega328P)                   ║
echo ╚══════════════════════════════════════════════════════╝
echo.
echo  Before flashing:
echo    1. Connect Arduino UNO via USB
echo    2. Close any serial monitor or DrawBot server
echo.

cd /d "%~dp0"
pio run --target upload

if %ERRORLEVEL% EQU 0 (
    echo.
    echo  ✓ Firmware flashed successfully!
    echo  You can now run the DrawBot webapp:
    echo    cd ..\
    echo    python server.py
) else (
    echo.
    echo  ✗ Flash failed. Check:
    echo    - Is the Arduino plugged in?
    echo    - Is another program using the COM port?
    echo    - Try: pio device list  (to find the port)
    echo    - Then edit platformio.ini and set upload_port = COMx
)

echo.
pause
