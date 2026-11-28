@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Restaura un respaldo ZIP (de data\respaldos). DETENGA el servidor (cierre start.bat) antes de continuar.
set /p ZIP="Ruta del archivo de respaldo .zip: "
set /p OK="Esto reemplaza TODOS los datos actuales. Escriba RESTAURAR para continuar: "
if not "%OK%"=="RESTAURAR" (echo Cancelado & pause & exit /b 1)
call ".venv\Scripts\activate.bat"
cd backend
python -c "import sys; from pathlib import Path; from app.services.data_io import restore; restore(Path(sys.argv[1])); print('Restaurado. Inicie start.bat')" "%ZIP%"
pause
