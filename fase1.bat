@echo off
chcp 65001 >nul
cd /d "%~dp0"
call ".venv\Scripts\activate.bat"
cd backend
rem Uso: fase1.bat  (documento de referencia y variantes)
rem      fase1.bat C:\ruta\carpeta_actas_reales C:\ruta\ground_truth.json   (Fase 3)
if "%~1"=="" (
  python -m tools.phase1_diagnostics --variants --out ..\data\fase1
) else (
  python -m tools.phase1_diagnostics --input "%~1" --truth "%~2" --out ..\data\fase3
)
pause
