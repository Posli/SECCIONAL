"""Verifica que los componentes del sistema se puedan cargar (lo usa install.bat y start.bat)."""
import sys

ok = True
for mod, ayuda in (
    ("numpy", "pip install -r requirements.txt"),
    ("cv2", "OpenCV: si instaló PaddleOCR, borre la carpeta .venv y ejecute install.bat de nuevo"),
    ("pymupdf", "pip install -r requirements.txt"),
    ("onnxruntime", "Instale Microsoft Visual C++ Redistributable x64: https://aka.ms/vs/17/release/vc_redist.x64.exe"),
    ("rapidocr_onnxruntime", "pip install -r requirements.txt"),
    ("fastapi", "pip install -r requirements.txt"),
    ("sqlalchemy", "pip install -r requirements.txt"),
    ("openpyxl", "pip install -r requirements.txt"),
):
    try:
        __import__(mod)
        print(f"  OK     {mod}")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"  FALLA  {mod}: {e}\n         -> {ayuda}")
try:
    import importlib.util
    if importlib.util.find_spec("paddle") is not None:
        print("  AVISO  PaddleOCR/paddlepaddle está instalado. No es necesario y puede causar conflictos;"
              " el sistema usa RapidOCR (mismos modelos). Para quitarlo: borre .venv y ejecute install.bat.")
except Exception:  # noqa: BLE001
    pass
sys.exit(0 if ok else 1)
