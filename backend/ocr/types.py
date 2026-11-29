"""Estructuras de datos comunes del motor documental.

Convenciones:
- Las coordenadas "norm" están normalizadas a [0,1] respecto al acta ya rectificada
  (x hacia la derecha, y hacia abajo).
- Las coordenadas "px" son píxeles de la imagen normalizada del acta.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Optional

import numpy as np


@dataclass
class Box:
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def w(self) -> float:
        return self.x1 - self.x0

    @property
    def h(self) -> float:
        return self.y1 - self.y0

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2

    def scale(self, sx: float, sy: float) -> "Box":
        return Box(self.x0 * sx, self.y0 * sy, self.x1 * sx, self.y1 * sy)

    def to_list(self, nd: int = 5) -> list[float]:
        return [round(float(self.x0), nd), round(float(self.y0), nd), round(float(self.x1), nd), round(float(self.y1), nd)]

    def contains_pt(self, x: float, y: float) -> bool:
        return self.x0 <= x <= self.x1 and self.y0 <= y <= self.y1

    def y_overlap(self, o: "Box") -> float:
        return max(0.0, min(self.y1, o.y1) - max(self.y0, o.y0))

    def x_overlap(self, o: "Box") -> float:
        return max(0.0, min(self.x1, o.x1) - max(self.x0, o.x0))

    @staticmethod
    def from_list(v: list[float]) -> "Box":
        return Box(*[float(a) for a in v])


@dataclass
class Word:
    text: str
    box: Box  # normalizada
    conf: float
    source: str  # "pdf_text_layer" | "paddleocr" | "rapidocr"


@dataclass
class DigitResult:
    position: str  # centena | decena | unidad
    box_px: Box
    state: str  # "digito" | "vacio" | "ilegible"
    digit: Optional[int]
    conf: float
    top3: list[tuple[int, float]] = field(default_factory=list)
    ink_ratio: float = 0.0


@dataclass
class NumericField:
    key: str  # p.ej. "total_sufragantes", "M.blancos", "M.cand.M1", "UNICO.cand.A"
    kind: str  # "total_sufragantes" | "blancos" | "nulos" | "candidato"
    group: Optional[str]
    label: Optional[str]  # etiqueta de fila (A, M1, ...)
    label_source: str  # "ocr" | "ordinal" | "anchor"
    box_px: Box
    box_norm: Box
    digits: list[DigitResult]
    raw: str  # p.ej. "007", "_07", "??7", "___"
    value: Optional[int]  # None si hay vacíos/ilegibles
    suggested_value: Optional[int]  # interpretación con ceros a la izquierda (solo referencia)
    conf: float
    region_text: Optional[str] = None  # lectura de la región completa (método alternativo)
    region_conf: Optional[float] = None
    consensus: Optional[bool] = None
    method: str = "digito_individual"
    flags: list[str] = field(default_factory=list)
    crop_path: Optional[str] = None
    candidate_name: Optional[str] = None


@dataclass
class TextField:
    key: str
    value: Optional[str]
    normalized: Optional[str]
    conf: float
    box_norm: Optional[Box]
    source: str
    flags: list[str] = field(default_factory=list)


@dataclass
class ActaImage:
    """Un acta individual detectada dentro de una página."""
    source_file: str
    page_index: int
    sub_index: int
    original: np.ndarray  # recorte original (sin rectificar), BGR
    normalized: Optional[np.ndarray] = None  # rectificada a tamaño de referencia
    quad_px: Optional[list[list[float]]] = None  # esquinas en la imagen de página
    rotation: int = 0
    words: list[Word] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)


def to_jsonable(obj: Any) -> Any:
    if isinstance(obj, Box):
        return obj.to_list()
    if isinstance(obj, np.ndarray):
        return None  # las imágenes se guardan como archivos, nunca en JSON
    if hasattr(obj, "__dataclass_fields__"):
        return {k: to_jsonable(getattr(obj, k)) for k in obj.__dataclass_fields__}
    if isinstance(obj, dict):
        return {k: to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(v) for v in obj]
    if isinstance(obj, np.generic):
        return obj.item()
    if isinstance(obj, (float, np.floating)):
        return round(float(obj), 5)
    if isinstance(obj, np.integer):
        return int(obj)
    return obj
