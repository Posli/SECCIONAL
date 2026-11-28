"""Carga de documentos: PDF (PyMuPDF), JPG, JPEG, PNG.

Para PDF se renderiza cada página y, si el PDF trae capa de texto vectorial, se conservan
las palabras con sus coordenadas (fuente exacta, sin OCR). Las actas escaneadas no traen
capa de texto y pasan por OCR.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, Optional

import cv2
import numpy as np

SUPPORTED = {".pdf", ".jpg", ".jpeg", ".png"}


@dataclass
class PageImage:
    source_file: str
    page_index: int
    image: np.ndarray  # BGR
    dpi: float
    # palabras de la capa de texto del PDF: (texto, x0, y0, x1, y1) en píxeles de `image`
    text_layer: list[tuple[str, float, float, float, float]] = field(default_factory=list)
    pdf_path: Optional[str] = None
    page_rect_pt: Optional[tuple[float, float]] = None  # tamaño de la página en puntos


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def imread_unicode(path: Path) -> Optional[np.ndarray]:
    """cv2.imread no soporta rutas con tildes/ñ en Windows: se lee como bytes."""
    data = np.fromfile(str(path), dtype=np.uint8)
    if data.size == 0:
        return None
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    return img


def imwrite_unicode(path: Path, img: np.ndarray, ext: str = ".png", params: Optional[list] = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(ext, img, params or [])
    if not ok:
        raise IOError(f"no se pudo codificar {path}")
    buf.tofile(str(path))


def load_pages(path: Path, dpi: float = 200) -> Iterator[PageImage]:
    """Carga de página para DETECCIÓN (resolución moderada).

    Las actas detectadas en PDF se re-renderizan después a la resolución de trabajo
    (render_pdf_clip) para no perder calidad cuando el acta ocupa una parte pequeña de la página.
    """
    path = Path(path)
    ext = path.suffix.lower()
    if ext not in SUPPORTED:
        raise ValueError(f"formato no soportado: {ext}")
    if ext == ".pdf":
        import pymupdf

        with pymupdf.open(str(path)) as doc:
            for i, page in enumerate(doc):
                zoom = dpi / 72.0
                pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
                img = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)
                img = cv2.cvtColor(img, cv2.COLOR_RGB2BGR) if pix.n == 3 else cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
                words = [(w[4], w[0] * zoom, w[1] * zoom, w[2] * zoom, w[3] * zoom) for w in page.get_text("words")]
                yield PageImage(str(path), i, img.copy(), dpi, words, str(path), (page.rect.width, page.rect.height))
    else:
        img = imread_unicode(path)
        if img is None:
            raise ValueError(f"imagen ilegible: {path.name}")
        yield PageImage(str(path), 0, img, dpi=0)


def render_pdf_clip(pdf_path: str, page_index: int, clip_pt: tuple[float, float, float, float],
                    target_width_px: int) -> tuple[np.ndarray, float, list[tuple[str, float, float, float, float]]]:
    """Renderiza una región del PDF para que su ancho sea ~target_width_px.

    Devuelve imagen BGR, zoom usado y palabras de la capa de texto en píxeles del recorte.
    """
    import pymupdf

    with pymupdf.open(pdf_path) as doc:
        page = doc[page_index]
        x0, y0, x1, y1 = clip_pt
        zoom = max(1.0, min(40.0, target_width_px / max(1e-6, (x1 - x0))))
        rect = pymupdf.Rect(x0, y0, x1, y1)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=rect, alpha=False)
        img = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)
        img = cv2.cvtColor(img, cv2.COLOR_RGB2BGR) if pix.n == 3 else cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        words = []
        for w in page.get_text("words", clip=rect):
            words.append((w[4], (w[0] - x0) * zoom, (w[1] - y0) * zoom, (w[2] - x0) * zoom, (w[3] - y0) * zoom))
        return img.copy(), zoom, words
