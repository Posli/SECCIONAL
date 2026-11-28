# Informe de errores de reconocimiento — Fase 1

Generado: 2026-11-28 19:08:45  
Modelo de dígitos: `digits_cnn.onnx` (sha256 `d7ef04f47e784e1f…`, BASE - pendiente de validación con actas reales (tools/phase1_diagnostics.py))  
Motor OCR de texto impreso: `rapidocr`

## Resumen por variante

| Variante | Descripción | Actas | Rotación | Texto | Campos OK | Exactitud | A revisión | Errores de valor | Errores NO marcados | Dígitos OK | Región OK | Ident OK |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| original | Documento de referencia (PDF original) | 2 | [0, 0] | pdf_text_layer | 34/34 | 1.0 | 0 | 0 | 0 | 54/54 | 15/18 | 14/14 |
| escaneo_300dpi | Cada acta escaneada en su propia hoja A4 a 300 dpi (sin capa de texto: OCR) | 2 | [0, 0] | rapidocr | 34/34 | 1.0 | 0 | 0 | 0 | 54/54 | 16/18 | 14/14 |
| rotada_90 | Hojas rotadas 90° | 2 | [270, 270] | rapidocr | 34/34 | 1.0 | 0 | 0 | 0 | 54/54 | 16/18 | 14/14 |
| rotada_180 | Hojas rotadas 180° | 2 | [180, 180] | rapidocr | 34/34 | 1.0 | 0 | 0 | 0 | 54/54 | 17/18 | 14/14 |
| rotada_270 | Hojas rotadas 270° | 2 | [90, 90] | rapidocr | 34/34 | 1.0 | 0 | 0 | 0 | 54/54 | 16/18 | 14/14 |
| inclinada_3_5grados | Inclinación de 3.5° | 2 | [0, 0] | rapidocr | 34/34 | 1.0 | 0 | 0 | 0 | 54/54 | 17/18 | 14/14 |
| perspectiva | Distorsión de perspectiva (fotografía) | 2 | [0, 0] | rapidocr | 34/34 | 1.0 | 0 | 0 | 0 | 54/54 | 17/18 | 14/14 |
| baja_calidad | 150 dpi + ruido gaussiano + desenfoque + JPEG calidad 35 | 2 | [0, 0] | rapidocr | 34/34 | 1.0 | 0 | 0 | 0 | 54/54 | 17/18 | 12/14 |
| tinta_negra_grises | Escala de grises; dígitos en tinta negra (sin señal de color) | 2 | [0, 0] | rapidocr | 34/34 | 1.0 | 0 | 0 | 0 | 54/54 | 18/18 | 14/14 |
| alcalde_9_candidaturas | Alcalde con 9 candidaturas (filas G, H, I agregadas): la suma ya no cuadra | 1 | [0] | rapidocr | 12/12 | 1.0 | 0 | 0 | 0 | 36/36 | 9/12 | 7/7 |
| cpccs_4_por_grupo | CPCCS con 4 candidaturas por grupo (en lugar de 6) | 1 | [0] | rapidocr | 19/19 | 1.0 | 0 | 0 | 0 | 21/21 | 6/7 | 7/7 |
| dos_actas_una_hoja | Dos actas en una misma hoja (detección y separación) | 2 | [0, 0] | rapidocr | 34/34 | 1.0 | 0 | 0 | 0 | 54/54 | 15/18 | 14/14 |

**Errores NO marcados** = valor incorrecto sin ninguna alerta (baja confianza, discrepancia entre métodos, etc.). Es la métrica crítica: todo error debe llegar marcado a la revisión humana.

## Detalle de errores

| Variante | Dignidad | Campo | Esperado | Obtenido | Resultado | Alertas |
|---|---|---|---|---|---|---|
| baja_calidad | CPCCS | ident.codigo_acta | 012345678 | None | ident_error |  |
| baja_calidad | ALCALDE | ident.codigo_acta | 012345678 | None | ident_error |  |

## Comparación de métodos: dígito individual vs. región numérica completa

- *Dígito individual*: cada casilla (centena/decena/unidad) se recorta y se clasifica con el modelo ONNX.
- *Región completa*: la tinta de las tres casillas se une en una sola imagen y se lee con el reconocedor de texto (PP-OCR).
- Cuando ambos métodos discrepan el campo se marca `discrepancia_metodos` y pasa a revisión.

## Limitaciones

- El documento de referencia es un modelo ilustrativo: sus dígitos 'manuscritos' tienen trazos regulares. La precisión real debe medirse en la Fase 3 con actas escaneadas reales y su transcripción manual.
- Las variantes son transformaciones del mismo documento; no representan la diversidad de caligrafías reales.
- El código de barras y los QR del modelo son ilustrativos: se detectan pero no contienen datos decodificables.
- 'PÁGINA X DE Y' no es numérico en el modelo; la paginación real se leerá cuando el acta traiga números.
