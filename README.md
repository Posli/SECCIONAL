# Actas Seccionales y CPCCS 2027 — sistema web local

Sistema para **digitalizar, validar y consolidar** actas de escrutinio del CNE (Elecciones Seccionales y CPCCS 2027).
Se ejecuta en su PC con Windows y se usa desde el navegador en `http://localhost:8027`.
No usa servicios en la nube, APIs de IA externas ni suscripciones; tampoco Docker ni compilación de interfaz.

## Instalación (una sola vez)

1. Instale **Python 3.11 o 3.12** desde python.org (marque *Add python.exe to PATH*).
2. Doble clic en **`install.bat`**. Crea un entorno `.venv`, instala dependencias y ejecuta las pruebas
   (incluida la lectura del acta de referencia).

## Uso diario

- Doble clic en **`start.bat`** → se abre el navegador en `http://localhost:8027`.
  Deje la ventana negra abierta mientras trabaja; ciérrela para detener el sistema.
- Flujo de trabajo:
  1. **Procesos electorales**: cree el proceso (se agregan las dignidades de las plantillas).
  2. **Dignidades y reglas**: revise grupos y reglas; pulse *verificar* (sin esto no se puede confirmar ninguna acta).
  3. **Padrón de juntas** y **Organizaciones y candidatos**: importe CSV/Excel.
  4. **Carga de actas**: arrastre PDF/JPG/PNG (uno o cientos). La cola muestra el progreso.
  5. **Revisión**: acta original a la izquierda, campos a la derecha. Teclado: `↑/↓` navegar, `Enter`
     confirmar (o escribir el valor correcto y `Enter`), `Esc` deshacer, `Ctrl+Enter` confirmar acta, `Ctrl+→` siguiente.
  6. **Dashboard** y **Reportes** (Excel): solo cuentan actas **confirmadas**.

### Formatos de importación

Padrón (CSV con `,` o `;`, o Excel):
```
provincia;canton;circunscripcion;parroquia;zona;junta;genero;electores;dignidades
PICHINCHA;QUITO;CIRCUNSCRIPCION 1 NORTE;IÑAQUITO;LA CAROLINA;1;F;350;"ALCALDE,CPCCS"
```
Candidatos:
```
dignidad;grupo;etiqueta;nombre;organizacion;lista;provincia;canton;circunscripcion;parroquia
ALCALDE;UNICO;A;APELLIDOS NOMBRES;MOVIMIENTO X;5;PICHINCHA;QUITO;;
CPCCS;M;M1;APELLIDOS NOMBRES;;;;;;
```
`etiqueta` es el identificador de la fila impreso en el acta (A, B… / M1, H1, P1…). El ámbito territorial
evita confundir la lista A de un cantón con la de otro. No hay límite de candidatos, listas ni grupos.

## Respaldo y restauración

- Desde la interfaz: **Sistema y respaldo → Crear y descargar respaldo** (ZIP con base de datos, originales,
  imágenes procesadas y plantillas; copia también en `data\respaldos`).
- Sin interfaz: `respaldo.bat`. Para restaurar: cierre `start.bat` y ejecute `restaurar.bat`
  (antes de restaurar se crea un respaldo automático del estado actual).
- Todos los datos están en la carpeta `data\`. Copiarla con el sistema detenido también es un respaldo válido.

## Cómo funciona el reconocimiento

```
archivo → páginas (PyMuPDF) → detección de varias actas por página → separación
→ orientación (0/90/180/270) → perspectiva e inclinación → normalización
→ identificación de plantilla → detección de tablas/casillas (OpenCV) → anclas de texto
→ texto impreso (capa del PDF o PaddleOCR/PP-OCR) → dígitos manuscritos (ONNX, casilla por casilla)
→ validación → revisión humana → consolidación
```

- **Plantillas** (`backend/templates/*.json`): definen dignidad, grupos, anclas, regiones de referencia,
  elementos visuales y reglas. Las coordenadas son solo *pistas*: las filas, columnas y casillas se detectan
  dinámicamente (líneas de la tabla, encabezados y etiquetas de fila), por eso se admiten más filas,
  columnas o bloques, otras cantidades de candidatos y variaciones de tamaño. Un formato nuevo (concejales,
  prefectos, vocales) es un JSON nuevo; no se modifica el motor ni la base de datos.
- **Votos**: cada casilla (centena, decena, unidad) se lee por separado; `valor = c×100 + d×10 + u`.
  Se guarda la representación original (`007`) y el valor (`7`). Una casilla vacía queda como `_`, una
  ilegible como `?`: **nunca se convierten en cero**. Como verificación cruzada se lee también la región
  completa; si ambos métodos discrepan, el campo se marca para revisión.
- **Multipágina**: las páginas se agrupan por proceso, dignidad, ubicación y junta (y se vinculan al padrón).
  Se aceptan en cualquier orden y desde distintos archivos; se detectan páginas faltantes y duplicadas;
  total, blancos y nulos repetidos se cuentan una sola vez y, si difieren entre páginas, el acta va a revisión.
  Un acta incompleta no se puede confirmar.
- **Duplicados**: archivo idéntico (hash SHA-256) → no se procesa; misma acta escaneada otra vez → página
  marcada *duplicada* y excluida del conteo (si sus valores difieren, se pide revisión).
- **Validación**: reglas por dignidad y grupo. Alcalde: candidaturas + blancos + nulos = sufragantes.
  CPCCS (pluripersonal) **no** usa esa fórmula; sus reglas de suma máxima vienen deshabilitadas hasta que se
  configure el número de votos por elector y se verifiquen. Nada se corrige automáticamente para cuadrar.

## Fase 1 — evidencia del motor OCR

`docs/fase1/` contiene el documento de referencia, su transcripción manual (`ground_truth.json`) y en
`resultados/`: imágenes de diagnóstico con regiones detectadas, JSON de resultados por acta y
`informe_errores.md`. Para regenerarlo: `fase1.bat`.

Resultado sobre el modelo de acta 2027 (incluye 11 variantes derivadas: escaneo sin capa de texto,
rotaciones, inclinación, perspectiva, baja calidad, tinta negra, dos actas por hoja, 9 candidaturas y
4 candidaturas por grupo): **todos los campos y dígitos correctos, 0 errores sin marcar**.
Lectura por región completa: 15–18 de 18 campos; por dígito individual: 18/18 → se usa el método por dígito.

**Importante (limitaciones honestas):**
- El acta de referencia es un *modelo ilustrativo* con dígitos de trazo regular. Las variantes son
  transformaciones del mismo documento. **Ninguna de estas pruebas mide la precisión con caligrafía real.**
- El modelo de dígitos (`models/digits/digits_cnn.onnx`) es un modelo **base** entrenado con MNIST
  (99,63 % en MNIST). Debe validarse en la **Fase 3** con actas reales escaneadas:
  `fase1.bat C:\actas_reales C:\actas_reales\ground_truth.json` (mismo formato de `ground_truth.json`).
- Cada acta confirmada exporta sus dígitos a `data\dataset_digitos\`. Con suficientes actas reales se
  afina el modelo: `pip install -r requirements-train.txt` y
  `python -m tools.train_digit_model --extra ..\data\dataset_digitos` (desde `backend\`).
- El código de barras y los QR del modelo son ilustrativos (se detectan pero no son decodificables);
  "PÁGINA X DE Y" no es numérico en el modelo. El contenido de un QR se usa solo como identificador,
  nunca como resultado.

## Estructura

```
backend/ocr/        motor documental (independiente de la web): plantillas, geometría, tablas, dígitos, texto, validación
backend/templates/  plantillas JSON (alcalde_2027_v1, cpccs_2027_v1)
backend/app/        servidor FastAPI + SQLite (procesos, catálogo, padrón, cola, revisión, consolidación, reportes, respaldo)
backend/tools/      fase 1/3 (diagnóstico y medición), entrenamiento del modelo de dígitos
backend/tests/      pruebas (OCR de referencia, multipágina, duplicados, consolidación)
web/                interfaz (HTML + CSS + JavaScript simple, sin compilación)
models/             modelo ONNX de dígitos y configuración de modelos OCR locales
data/               base de datos, originales, imágenes procesadas, respaldos (se crea al iniciar)
```

## Configuración (`config.json`)

| Clave | Valor por defecto | Descripción |
|---|---|---|
| `port` | 8027 | Puerto local |
| `ocr_engine` | `auto` | `auto`, `paddleocr`, `rapidocr` o `none` |
| `data_dir` | `data` | Carpeta de datos |
| `region_method` | `true` | Verificación cruzada por región completa |

## Pruebas

```
cd backend
..\.venv\Scripts\python -m pytest -q tests
```
