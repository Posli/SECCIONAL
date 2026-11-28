@echo off
chcp 65001 >nul
title Instalacion - Actas Seccionales 2027
cd /d "%~dp0"
echo ================================================================
echo  Instalacion del sistema local de actas (solo se hace una vez)
echo ================================================================
where py >nul 2>nul
if %errorlevel%==0 (set PY=py -3) else (set PY=python)
%PY% --version >nul 2>nul
if errorlevel 1 (
  echo [ERROR] No se encontro Python. Instale Python 3.11 o 3.12 desde https://www.python.org
  echo         y marque la opcion "Add python.exe to PATH".
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  echo Creando entorno virtual .venv ...
  %PY% -m venv .venv || (echo [ERROR] no se pudo crear el entorno & pause & exit /b 1)
)
call ".venv\Scripts\activate.bat"
python -m pip install --upgrade pip
python -m pip install -r requirements.txt || (echo [ERROR] fallo la instalacion de dependencias & pause & exit /b 1)
echo.
set /p PADDLE="Instalar tambien PaddleOCR oficial (opcional, ~1 GB)? [s/N]: "
if /i "%PADDLE%"=="s" python -m pip install -r requirements-paddle.txt
if not exist config.json copy config.example.json config.json >nul
if not exist data mkdir data
echo.
echo Verificando el motor OCR con el documento de referencia ...
cd backend
python -m pytest -q tests
cd ..
echo.
echo Instalacion terminada. Ejecute start.bat para iniciar el sistema.
pause
