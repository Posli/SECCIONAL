@echo off
chcp 65001 >nul
title Instalacion - Actas Seccionales 2027
cd /d "%~dp0"
echo ================================================================
echo  Instalacion del sistema local de actas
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
if not exist config.json copy config.example.json config.json >nul
if not exist data mkdir data
echo.
echo Verificando componentes ...
python check_install.py
if errorlevel 1 (
  echo.
  echo Intentando instalar "Microsoft Visual C++ Redistributable" con winget ...
  winget install -e --id Microsoft.VCRedist.2015+.x64 --accept-package-agreements --accept-source-agreements
  python check_install.py
  if errorlevel 1 (
    echo.
    echo [ACCION NECESARIA] Descargue e instale Microsoft Visual C++ Redistributable x64:
    echo     https://aka.ms/vs/17/release/vc_redist.x64.exe
    echo Luego vuelva a ejecutar install.bat
    pause
    exit /b 1
  )
)
echo.
echo Verificando el motor OCR con el documento de referencia ...
cd backend
python -m pytest -q tests
cd ..
echo.
echo Instalacion terminada. Ejecute start.bat para iniciar el sistema.
pause
