@echo off
chcp 65001 >nul
cd /d "%~dp0"
call ".venv\Scripts\activate.bat"
cd backend
python -c "from app.db import init_db; init_db(); from app.services.data_io import backup; print('Respaldo creado:', backup())"
pause
