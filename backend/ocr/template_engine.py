"""Motor de plantillas.

Las plantillas son archivos JSON (backend/templates/*.json) validados con Pydantic.
El motor OCR NO contiene coordenadas, nombres ni cantidades de candidatos: todo lo
específico de cada formato de acta vive en la plantilla. Para incorporar un nuevo
formato (concejales urbanos/rurales, prefectos, vocales) basta con crear un JSON nuevo.

Las coordenadas de la plantilla son PISTAS normalizadas (0..1). La extracción combina:
  1. anclas de texto (encabezados/etiquetas reconocidas),
  2. detección dinámica de tablas, líneas y casillas (OpenCV),
  3. las regiones de referencia de la plantilla como respaldo y para desambiguar.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

ROI = list[float]  # [x0, y0, x1, y1] normalizado


class VisualReference(BaseModel):
    """Elemento visual de referencia usado para orientación e identificación."""
    id: str
    kind: Literal["dark_region", "barcode_region", "light_region"]
    roi: ROI
    weight: float = 1.0
    description: str = ""


class IdentField(BaseModel):
    """Campo de identificación: valor a la derecha (o debajo) de una etiqueta."""
    key: str
    anchors: list[str]  # textos de la etiqueta (se comparan normalizados, sin tildes ni espacios)
    roi: ROI  # región donde buscar etiqueta y valor
    direction: Literal["right", "below"] = "right"
    max_gap: float = 0.25  # distancia máxima normalizada entre etiqueta y valor
    pattern: Optional[str] = None  # regex que debe cumplir el valor
    required: bool = True


class NumericFormat(BaseModel):
    digits: int = 3
    positions: list[str] = ["centena", "decena", "unidad"]
    weights: list[int] = [100, 10, 1]
    # tamaño esperado de cada casilla (normalizado) - rango amplio, solo para filtrar ruido
    cell_w: tuple[float, float] = (0.012, 0.09)
    cell_h: tuple[float, float] = (0.010, 0.07)
    min_ink_ratio: float = 0.012  # proporción de tinta mínima para considerar que hay un dígito
    doubtful_ink_ratio: float = 0.004  # entre doubtful y min => "ilegible" (marca dudosa)


class AnchoredNumeric(BaseModel):
    """Campo numérico ubicado por una etiqueta de fila (p.ej. TOTAL DE SUFRAGANTES)."""
    key: str
    kind: Literal["total_sufragantes", "blancos", "nulos"]
    anchors: list[str]
    roi: ROI  # región donde debe estar la fila (pista)
    shared_across_pages: bool = True  # se repite en cada página de un acta multipágina


class CandidateRows(BaseModel):
    """Filas de candidatos de un grupo: cantidad dinámica, detectadas en la tabla."""
    header_anchors: list[str] = []  # encabezado de la tabla de candidatos (inicio de filas)
    label_regex: str  # regex de la etiqueta de fila, p.ej. "^M\\d{1,3}$" o "^[A-Z]{1,2}$"
    label_sequence: Literal["letters", "prefixed_numbers", "numbers"]
    label_prefix: str = ""
    label_roi_rel: tuple[float, float] = (0.0, 0.22)  # porción izquierda de la fila donde está la etiqueta
    name_roi_rel: tuple[float, float] = (0.05, 0.75)  # porción de la fila con el nombre del candidato
    # "auto": la candidatura se identifica por su NOMBRE impreso si es legible y único (igual en todas las
    # actas y en ambos formatos); si no (p. ej. "APELLIDOS Y NOMBRES" del modelo), por la etiqueta de fila
    key_by: Literal["label", "auto"] = "label"


class Group(BaseModel):
    code: str  # "UNICO", "M", "H", "P", ...
    name: str
    column_roi: ROI  # pista de la columna/bloque del grupo
    header_anchors: list[str] = []
    summary: list[AnchoredNumeric] = []  # blancos / nulos propios del grupo
    candidates: CandidateRows
    min_candidates: int = 0  # sin límite superior: la cantidad real viene del catálogo
    expected_candidates: Optional[int] = None  # solo referencia; el catálogo del proceso manda


class ValidationRule(BaseModel):
    id: str
    description: str
    type: Literal[
        "sum_equals",  # suma(terms) == target
        "sum_le",  # suma(terms) <= target * factor
        "each_le",  # cada término <= target
        "required",  # todos los campos presentes (no vacíos)
        "repeated_equal",  # valores repetidos entre páginas deben coincidir
        "le_electores",  # target <= electores habilitados (padrón)
        "votos_multiples",  # elección con hasta N marcas: válidas <= suma(candidatos) <= N x válidas
    ]
    terms: list[str] = []  # claves; "G.cand.*" = todos los candidatos del grupo G
    target: Optional[str] = None
    factor: float = 1.0
    severity: Literal["error", "warning"] = "error"
    group: Optional[str] = None
    blancos: Optional[str] = None  # solo votos_multiples: clave de blancos y nulos del grupo
    nulos: Optional[str] = None
    enabled: bool = True
    # una regla "pendiente" se evalúa e informa, pero no bloquea ni habilita la confirmación definitiva
    # hasta que un administrador verifique las reglas de la dignidad (ver módulo Plantillas/Reglas).
    requires_verification: bool = True


class FreeLayout(BaseModel):
    """Formato real del CNE 2027: dígitos manuscritos a mano libre (sin casillas), total en letras al lado,
    filas identificadas por el texto impreso a la izquierda. Coordenadas normalizadas a la página
    enderezada con los 4 cuadrados de las esquinas."""
    label_zone_x: tuple[float, float] = (0.10, 0.40)
    letters_zone_x: tuple[float, float] = (0.38, 0.70)
    digits_zone_x: tuple[float, float] = (0.70, 0.955)
    digit_centers_x: list[float] = [0.787, 0.851, 0.915]
    center_tolerance: float = 0.035
    content_y: tuple[float, float] = (0.17, 0.93)
    candidates_start_anchors: list[str] = []  # en la página 1 los candidatos empiezan bajo este encabezado
    content_end_anchors: list[str] = []  # la zona de votos termina antes de estos textos (firmas, observaciones)
    list_number_regex: str = "^\\d{1,3}(-\\d{1,3})*$"
    row_match_max_dist: float = 0.05
    min_digit_height: float = 0.007
    entry_gap: float = 0.022  # separación vertical máxima entre líneas impresas de una misma fila
    label_block_h: float = 0.055  # alto de la etiqueta fija (p. ej. TOTAL DE SUFRAGANTES + su texto explicativo)
    remove_table_lines: bool = False  # formato con casillas: borrar líneas de la tabla antes de leer la tinta
    column_header_anchors: list[str] = []  # p. ej. ["Centena","Decena","Unidad"]: centros de columna dinámicos
    ignore_label_texts: list[str] = []  # encabezados de tabla que no son filas (LISTAS, NOMBRES DE CANDIDATAS)


class Template(BaseModel):
    id: str
    version: str
    dignidad: str  # código de dignidad (ALCALDE, CPCCS, CONCEJAL_URBANO, ...)
    dignidad_nombre: str
    tipo_eleccion: Literal["unipersonal", "pluripersonal"]
    orientation: Literal["portrait", "landscape"] = "portrait"
    reference_size: tuple[int, int] = (1600, 2160)  # ancho, alto de normalización
    aspect_ratio: tuple[float, float] = (1.25, 1.50)  # alto/ancho aceptado para el borde del acta
    classifier_keywords: list[str]  # deben aparecer en el título
    classifier_roi: ROI = [0.2, 0.0, 0.8, 0.1]
    exclusion_keywords: list[str] = []
    structure_signature: dict = Field(default_factory=dict)  # p.ej. {"numeric_columns": 1}
    visual_references: list[VisualReference] = []
    identification: list[IdentField] = []
    page_number: Optional[IdentField] = None
    acta_code: Optional[IdentField] = None
    code_rois: list[ROI] = []  # zonas de código de barras / QR
    numeric_format: NumericFormat = NumericFormat()
    results_roi: ROI = [0.0, 0.1, 1.0, 0.8]  # zona con casillas de resultados
    common_fields: list[AnchoredNumeric] = []
    groups: list[Group]
    rules: list[ValidationRule] = []
    activa: bool = True  # una plantilla inactiva no se usa para clasificar ni crea dignidades
    # textos impresos con posición conocida, para enderezar FOTOS sin borde visible (ver ocr/align.py)
    alignment_anchors: list[dict] = []
    layout: Literal["cells", "free"] = "cells"
    fiducials: bool = False  # 4 cuadrados negros en las esquinas de la página
    free: Optional[FreeLayout] = None
    notes: str = ""

    @field_validator("groups")
    @classmethod
    def _unique_groups(cls, v: list[Group]) -> list[Group]:
        codes = [g.code for g in v]
        if len(codes) != len(set(codes)):
            raise ValueError("códigos de grupo duplicados")
        return v


class TemplateRegistry:
    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.templates: dict[str, Template] = {}
        self.errors: dict[str, str] = {}
        self.reload()

    def reload(self) -> None:
        self.templates.clear()
        self.errors.clear()
        for f in sorted(self.folder.glob("*.json")):
            try:
                t = Template.model_validate(json.loads(f.read_text(encoding="utf-8")))
                self.templates[t.id] = t
            except Exception as e:  # plantilla inválida: se reporta, no detiene el sistema
                self.errors[f.name] = str(e)

    def get(self, tid: str) -> Template:
        return self.templates[tid]

    def all(self) -> list[Template]:
        return list(self.templates.values())

    def active(self) -> list[Template]:
        return [t for t in self.templates.values() if t.activa]

    def save(self, t: Template) -> Path:
        p = self.folder / f"{t.id}.json"
        p.write_text(json.dumps(t.model_dump(), indent=2, ensure_ascii=False), encoding="utf-8")
        self.reload()
        return p
