# Modelos OCR de texto impreso (locales)

Por defecto (`"ocr_engine": "auto"`) el sistema usa, en este orden:

1. **PaddleOCR oficial**, si está instalado (`requirements-paddle.txt`). Para usar modelos
   propios o descargados previamente, colóquelos aquí:
   - `models/paddleocr/det/`  → modelo de detección (p. ej. PP-OCRv5_server_det)
   - `models/paddleocr/rec/`  → modelo de reconocimiento (p. ej. latin_PP-OCRv5_mobile_rec)
   Si estas carpetas no existen, PaddleOCR descarga sus modelos la primera vez (requiere internet una sola vez).
2. **RapidOCR**: los modelos PP-OCR de PaddleOCR convertidos a ONNX, incluidos en el paquete
   `rapidocr_onnxruntime`. Funciona 100 % sin internet. Para usar otros modelos ONNX colóquelos en
   `models/paddleocr/onnx/` (archivos `*det*.onnx` y `*rec*.onnx`).

El OCR de texto impreso solo se usa para identificación (provincia, cantón, parroquia, zona,
junta, dignidad, etiquetas de filas, código del acta). Cuando el PDF trae capa de texto vectorial,
se usa esa capa (exacta) y no se ejecuta OCR. Los **votos** se leen siempre de la imagen con el
modelo de dígitos (`models/digits/digits_cnn.onnx`).
