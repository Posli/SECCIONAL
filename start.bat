@echo off
chcp 65001 >nul
title Actas Seccionales 2027 - servidor local
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Primero ejecute install.bat
  pause
  exit /b 1
)
call ".venv\Scripts\activate.bat"
python check_install.py
if errorlevel 1 (
  echo.
  echo [ERROR] Faltan componentes. Lea los mensajes de arriba y ejecute install.bat
  pause
  exit /b 1
)
set PORT=8027
for /f "usebackq tokens=2 delims=:, " %%p in (`findstr /c:"\"port\"" config.json 2^>nul`) do set PORT=%%p
echo ================================================================
echo  Sistema de actas en http://localhost:%PORT%
echo  Deje esta ventana abierta mientras trabaja. Cierre la ventana para detenerlo.
echo ================================================================
start "" "http://localhost:%PORT%"
cd backend
python -m uvicorn app.main:app --host 127.0.0.1 --port %PORT%
pause
