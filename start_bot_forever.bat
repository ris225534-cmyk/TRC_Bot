@echo off
cd /d "%~dp0"
set EXIT_RUNTIME_ERROR=10

:loop
echo [%date% %time%] Starting TRC Bot supervisor run...
python main.py
set EXIT_CODE=%errorlevel%
echo [%date% %time%] TRC Bot stopped with exit code %EXIT_CODE%.

if "%EXIT_CODE%"=="%EXIT_RUNTIME_ERROR%" (
    echo Restarting in 15 seconds...
    timeout /t 15 /nobreak >nul
    goto loop
)

echo Exit code does not require restart. Supervisor is stopping.
exit /b %EXIT_CODE%
