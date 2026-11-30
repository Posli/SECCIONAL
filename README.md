# Actas Seccionales y CPCCS 2027 — sistema web local

Sistema para **digitalizar, validar y consolidar** actas de escrutinio del CNE (Elecciones Seccionales y CPCCS 2027).
Se ejecuta en su PC con Windows y se usa desde el navegador en `http://localhost:8027`.
No usa servicios en la nube, APIs de IA externas ni suscripciones; tampoco Docker ni compilación de interfaz.

## Instalación (una sola vez)

> Si aparece `DLL load failed while importing onnxruntime_pybind11_state`: instale
> **Microsoft Visual C++ Redistributable x64** (https://aka.ms/vs/17/release/vc_redist.x64.exe) y vuelva a
> ejecutar `install.bat`. No instale PaddleOCR (`requirements-paddle.txt`): no es necesario (RapidOCR usa los
> mismos modelos PP-OCR) y sus dependencias pueden chocar con OpenCV/numpy. Si ya lo instaló, borre la carpeta
> `.venv` y ejecute `install.bat` de nuevo.


1. Instale **Python 3.11 o 3.12** desde python.org (marque *Add python.exe to PATH*).
2. Doble clic en **`install.bat`**. Crea un entorno `.venv`, instala dependencias y ejecuta las pruebas
   (incluida la lectura del acta de referencia).

## Uso diario

- Doble clic en **`start.bat`** → se abre el navegador en `http://localhost:8027`.
  Deje la ventana negra abierta mientras trabaja; ciérrela para detener el sistema.
- Flujo de trabajo:
  1. **Procesos electorales**: cree el proceso e indique las **mesas (JRV) esperadas**: se espera un acta por
     mesa y por dignidad. Ejemplo: 25 recintos × (30 mesas de hombres + 30 de mujeres) = **1500** actas de alcalde,
     1500 de CPCCS (cada una con sus grupos M/H/P), etc. Puede cambiar el número cuando quiera y actas esperadas,
     faltantes y avance se recalculan. Si una dignidad espera otra
     cantidad, fíjela en *Dignidades y reglas*. Si carga el padrón de juntas, se usa el padrón.
  2. **Dignidades y reglas**: revise grupos y reglas; pulse *verificar* (sin esto no se puede confirmar ninguna acta).
  3. **Padrón de juntas** y **Organizaciones y candidatos**: importe CSV/Excel.
  4. **Carga de actas**: arrastre PDF/JPG/PNG (uno o cientos). La cola muestra el progreso.
  5. **Revisión**: acta original a la izquierda, campos a la derecha. Teclado: `↑/↓` navegar, `Enter`
     confirmar (o escribir el valor correcto y `Enter`), `Esc` deshacer, `Ctrl+Enter` confirmar acta, `Ctrl+→` siguiente.
  6. **Dashboard** y **Reportes** (Excel): solo cuentan actas **confirmadas**. El dashboard incluye una tabla
     *actas por junta* que muestra qué dignidad falta en cada junta.

### Cuando las cuentas no cuadran

Si una suma no cuadra (p. ej. alcalde: candidaturas + blancos + nulos ≠ total de sufragantes), la revisión
muestra cuánto sobra o falta y **qué casilla probablemente está mal leída o mal escrita**
(p. ej. *Lista A: decena 3→8, 034→084*), ordenando las sugerencias por la probabilidad que el modelo dio a
cada dígito. Si falta un solo valor, indica cuál debería ser para cuadrar. También avisa si un valor supera
el total de sufragantes. Pulse una sugerencia para ir a la casilla con el valor precargado y verifíquelo en la
imagen: **nada se cambia sin su confirmación**. Si el acta física está mal escrita, confirme lo escrito y
registre la observación.

CPCCS: en las papeletas de mujeres (M) y hombres (H) cada elector marca **hasta 3** candidaturas, por eso
no se usa la fórmula del alcalde. La regla activa es: papeletas válidas = sufragantes − blancos − nulos, y
**válidas ≤ votos de candidaturas ≤ 3 × válidas** (cada papeleta válida tiene entre 1 y 3 marcas). Si no se
cumple, el sistema indica cuánto sobra o falta. El "factor" (3) se puede cambiar en *Dignidades y reglas*.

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

## Electores y coherencia de cifras

En *Procesos electorales* indique también los **electores habilitados** del territorio (p. ej. Colimes:
20 921) y, si no tiene padrón por mesa, el **máximo de electores por mesa** (p. ej. 400). El sistema:
- muestra el promedio de electores por mesa y avisa si el número de mesas no es coherente
  (una JRV suele tener entre 150 y 450 electores: 20 921 electores ≈ 60 mesas);
- marca toda acta cuyo total de sufragantes supere el máximo por mesa (o los electores del padrón);
- calcula la participación y avisa si los sufragantes confirmados superan a los electores habilitados;
- muestra una **proyección de sufragantes** (promedio por acta confirmada × mesas esperadas), orientativa
  mientras llegan las actas. El tope de votos posible es siempre el número de electores habilitados.

## Dos copias reales del acta

| Copia | Cómo se reconoce | Plantilla |
|---|---|---|
| **Coordinador de mesa** (escáner) | 4 cuadrados negros en las esquinas; números a mano libre + total en letras | `alcalde_2027_real_v1`, `concejales_2027_real_v1` |
| **Conocimiento público** ("entregar a delegados"; suele llegar como **foto de celular**) | casillas centena/decena/unidad, columna LISTAS | `alcalde_2027_v1`, `concejales_2027_v1` (provisional) |

Las **fotos** se enderezan con el texto impreso del formato (no hace falta que se vea el borde): se aceptan
fotos inclinadas, en perspectiva, giradas 90°/180° y comprimidas por WhatsApp. Las filas se ubican por el texto
impreso, se borran las líneas de la tabla y se lee solo la tinta de cada casilla. Si llegan **las dos copias de
la misma junta**, la segunda se marca como duplicada (otra copia) y no se suma; si sus valores difieren, se avisa.

Candidatos de alcalde de Colimes listos para importar: `docs/colimes/candidatos_alcalde_colimes.csv`
(*Organizaciones y candidatos → Importar*).

## Formato real de las actas 2027 (dígitos a mano libre)

Las actas reales (p. ej. alcalde de Loja, 29-nov-2026) **no tienen casillas**: los números se escriben a mano
libre en tres posiciones (centena, decena, unidad), con el **total en letras** al lado, filas identificadas por
el texto impreso (TOTAL DE SUFRAGANTES, VOTOS BLANCOS, VOTOS NULOS, número de lista + nombre de cada
candidatura), **4 cuadrados negros** en las esquinas y varias páginas ("Página 1 de 3"). La plantilla
`alcalde_2027_real_v1` (modo `free`):
- endereza cada página con los 4 cuadrados (también si viene rotada o inclinada);
- ubica las filas por el texto impreso y lee los 3 dígitos por posición;
- lee también el total **en letras** y lo convierte a número: si no coincide con los dígitos, el campo
  queda marcado `discrepancia_letras_numeros` para revisión;
- identifica cada candidatura por su **nombre impreso** (igual en todas las actas del cantón) y unifica
  variantes de lectura del mismo nombre, para que los votos se sumen al mismo candidato;
- junta las páginas por junta y código de acta; la página de firmas se reconoce y no aporta votos.

Si llega un acta del formato real cuyo título no corresponde a una plantilla configurada (p. ej. el CPCCS o
concejales reales), **no se asigna a ninguna dignidad**: queda como "formato no soportado" en *Carga de actas*.
Envíe una muestra para configurarla. Pruebas con 5 actas reales (alcalde Loja, Puyo, Quito y Colimes —foto de celular—; concejales rurales Ambuquí): `docs/real/` (sin firmas ni cédulas), 48/48 valores correctos.

## Dignidades que se procesan

- **Alcalde** (`alcalde_2027_real_v1`; `alcalde_2027_v1` es el modelo ilustrativo): 1 marca por papeleta;
  candidaturas + blancos + nulos = sufragantes.
- **Concejales** (`concejales_2027_real_v1`): mismo formato real que el acta de alcalde, con filas por
  partido/movimiento (voto en plancha, 1 voto por lista) → votos de listas + blancos + nulos = sufragantes.
- **CPCCS** mujeres y hombres (`cpccs_2027_v1`): hasta 3 marcas; el grupo P se ignora.

### CPCCS (desactivado por ahora)

La plantilla `cpccs_2027_v1` está **inactiva** (`"activa": false`): las actas del CPCCS se reconocen por su título
y se ignoran, y la dignidad no aparece en el dashboard. Para reactivarla: `"activa": true` en la plantilla
(y crear una plantilla del formato real con un acta de muestra).

### Identificación de cada acta

Cada acta se identifica por **dignidad + número de junta + género** (masculino/femenino) **+ parroquia +
zona**: en ciudades grandes la "junta 1 masculina" existe en cada zona/recinto. Se toleran errores de lectura
en parroquia y zona (si no se leyó, no separa), pero los números deben coincidir ("ZONA 1" ≠ "ZONA 2").
El código de acta (ACTA N°) idéntico une páginas del mismo acta; un código parcial (escaneo cortado) solo
une si el lugar coincide, y dos códigos completos distintos nunca se juntan.

## Actas de otras dignidades (prefectura, vocales, representantes…)

Las demás dignidades no se procesan. Si llega un acta de otra dignidad, el sistema
la reconoce por su título impreso y la marca como **ignorada**: no se suma ni aparece para revisión
(en *Carga de actas* se indica cuántas se ignoraron). Si el título no se puede leer, el acta no se ignora:
queda para revisión con la alerta `titulo_no_reconocido`, para que una persona decida.

### Grupos que no interesan (grupo P del CPCCS)

En el acta del CPCCS, el grupo **P** (pueblos y nacionalidades / exterior) viene marcado como **ignorar**:
sus valores quedan guardados en el resultado del acta, pero no se piden en la revisión, no se validan ni se
suman. Se reactiva desmarcando "ignorar" en *Dignidades y reglas → Grupos*.

## Carpeta de entrada (actas que llegan por un repositorio)

Si las personas de cada junta suben sus actas a un repositorio git, clónelo en este PC e indique esa
carpeta en *Procesos electorales → Carpeta de entrada* con **git pull automático**. Cada minuto el sistema
actualiza el repositorio y pone en cola solo los archivos nuevos (PDF/JPG/PNG, en cualquier subcarpeta).
Un archivo se identifica por su contenido: renombrarlo o subirlo dos veces no lo duplica. La carpeta de
entrada nunca se modifica. *Carga de actas → Revisar ahora* fuerza la revisión inmediata.
Requiere Git instalado y con acceso al repositorio ya configurado en el PC (no se guardan contraseñas).
No hacen falta carpetas de "procesadas" o "erróneas": el sistema no mueve archivos (moverlos dentro de un
repositorio git provocaría conflictos); el estado de cada archivo se ve en *Carga de actas* y en *Revisión*.
La carpeta `ACTAS/` dentro del proyecto está excluida del repositorio del sistema (`.gitignore`).

## Compartir el avance con compañeros (fuera de la provincia)

**Reportes → Exportar avance para compartir** genera un único archivo `avance_AAAAMMDD_HHMM.html`:
avance por dignidad (esperadas, recibidas, confirmadas, faltantes, %), resultados por candidato y grupo,
blancos y nulos, y la tabla de actas por junta. Es de solo lectura, incluye solo actas **confirmadas** y se
abre en cualquier celular o computadora sin instalar nada. Súbalo a Google Drive/OneDrive (compartido con
"cualquier persona con el enlace") o envíelo por WhatsApp/correo; para actualizar, exporte de nuevo.
Los Excel de *Reportes* sirven para el detalle por junta.

No se recomienda publicar el sistema completo en internet: daría acceso a editar y confirmar actas.

## Logo

Coloque `logo.png` (o `logo.jpg`) en la carpeta raíz del proyecto: se usa como ícono de la pestaña del
navegador, en el menú y dentro del archivo de avance exportado.

## Capacidad (medida)

Prueba con 3000 actas (1500 de alcalde + 1500 de CPCCS, 51 000 campos): base de datos de 17 MB, dashboard en ~3 s,
archivo de avance de 325 KB, Excel consolidado en ~11 s. Procesamiento OCR: ~2,7 s por acta en un PC de 4 núcleos
(≈ 70 min por cada 1500 actas, en segundo plano mientras se revisa). Espacio: ~1,8 MB por acta procesada más el
archivo escaneado original (≈ 3 GB + originales para 1500 actas). Respalde a disco externo o Drive.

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
- Los códigos de barras y QR no se procesan. "PÁGINA X DE Y" no es numérico en el modelo; cuando el acta
  real traiga números de página se usan para las actas multipágina.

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
