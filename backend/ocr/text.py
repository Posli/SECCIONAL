"""Reconocimiento de texto impreso.

Fuentes, en orden de preferencia:
  1. Capa de texto vectorial del PDF (exacta, cuando existe).
  2. PaddleOCR (paquete oficial `paddleocr`, modelos locales en models/paddleocr).
  3. RapidOCR: los mismos modelos PP-OCR de PaddleOCR exportados a ONNX y ejecutados con
     ONNX Runtime (sin dependencia de paddlepaddle). Útil cuando paddlepaddle no está disponible.

Todo se ejecuta localmente; ningún motor llama a servicios externos.
"""
from __future__ import annotations

import logging
import os
import re
import unicodedata
from pathlib import Path
from typing import Optional, Protocol

import numpy as np

from .types import Box, Word

log = logging.getLogger(__name__)


def norm_text(s: str) -> str:
    """Mayúsculas, sin tildes ni espacios ni signos: para comparar etiquetas."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.upper().replace("Ñ", "N")
    return re.sub(r"[^A-Z0-9]", "", s)


def clean_value(s: str) -> str:
    s = re.sub(r"\s+", " ", s or "").strip(" :.-_")
    return s


class OCREngine(Protocol):
    name: str

    def detect_and_read(self, img: np.ndarray) -> list[tuple[list[list[float]], str, float]]: ...

    def read_line(self, img: np.ndarray) -> tuple[str, float]: ...


class RapidOCREngine:
    name = "rapidocr"

    def __init__(self, model_dir: Optional[str] = None):
        from rapidocr_onnxruntime import RapidOCR

        kw = {}
        if model_dir and Path(model_dir).exists():
            d = Path(model_dir)
            det = next(iter(d.glob("*det*.onnx")), None)
            rec = next(iter(d.glob("*rec*.onnx")), None)
            if det and rec:
                kw = {"det_model_path": str(det), "rec_model_path": str(rec)}
        self.engine = RapidOCR(**kw)

    def detect_and_read(self, img):
        res, _ = self.engine(img)
        return [(b, t, float(c)) for b, t, c in (res or [])]

    def read_line(self, img):
        """Reconocimiento (sin detección) de una región pequeña de una sola línea."""
        rec = getattr(self.engine, "text_recognizer", None)
        if rec is not None:
            out, _ = rec([img])
            if out:
                return str(out[0][0]), float(out[0][1])
            return "", 0.0
        res, _ = self.engine(img)
        if not res:
            return "", 0.0
        res = sorted(res, key=lambda r: min(p[0] for p in r[0]))
        return "".join(str(r[1]) for r in res), float(min(float(r[2]) for r in res))


class PaddleOCREngine:
    name = "paddleocr"

    def __init__(self, model_dir: Optional[str] = None):
        os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
        from paddleocr import PaddleOCR  # type: ignore

        kw: dict = {"lang": "es"}
        if model_dir and Path(model_dir).exists():
            d = Path(model_dir)
            for sub, key in (("det", "text_detection_model_dir"), ("rec", "text_recognition_model_dir")):
                if (d / sub).exists():
                    kw[key] = str(d / sub)
        try:  # PaddleOCR 3.x
            self.engine = PaddleOCR(use_doc_orientation_classify=False, use_doc_unwarping=False,
                                    use_textline_orientation=False, **kw)
            self.v3 = True
        except TypeError:  # PaddleOCR 2.x
            self.engine = PaddleOCR(use_angle_cls=False, show_log=False, lang="es")
            self.v3 = False

    def detect_and_read(self, img):
        out = []
        if self.v3:
            for r in self.engine.predict(img):
                for poly, t, c in zip(r["rec_polys"], r["rec_texts"], r["rec_scores"]):
                    out.append((np.asarray(poly).tolist(), t, float(c)))
        else:
            for line in (self.engine.ocr(img, cls=False) or [[]])[0] or []:
                out.append((line[0], line[1][0], float(line[1][1])))
        return out

    def read_line(self, img):
        r = self.detect_and_read(img)
        if not r:
            return "", 0.0
        r.sort(key=lambda t: min(p[0] for p in t[0]))
        return " ".join(t for _, t, _ in r), float(min(c for _, _, c in r))


_ENGINE_CACHE: dict[str, Optional[OCREngine]] = {}


def get_ocr_engine(preferred: str = "auto", model_dir: Optional[str] = None) -> Optional[OCREngine]:
    """Obtiene el motor OCR configurado (auto: RapidOCR primero, probado y sin internet). None si no hay ninguno."""
    key = f"{preferred}|{model_dir}"
    if key in _ENGINE_CACHE:
        return _ENGINE_CACHE[key]
    order = {"auto": ["rapidocr", "paddleocr"], "paddleocr": ["paddleocr"], "rapidocr": ["rapidocr"],
             "none": []}.get(preferred, ["paddleocr", "rapidocr"])
    eng: Optional[OCREngine] = None
    for name in order:
        try:
            eng = PaddleOCREngine(model_dir) if name == "paddleocr" else RapidOCREngine(
                str(Path(model_dir) / "onnx") if model_dir else None)
            log.info("motor OCR: %s", name)
            break
        except Exception as e:  # noqa: BLE001 - se intenta el siguiente motor
            log.warning("motor OCR %s no disponible: %s", name, e)
    _ENGINE_CACHE[key] = eng
    return eng


def words_from_ocr(engine: OCREngine, img: np.ndarray) -> list[Word]:
    H, W = img.shape[:2]
    words = []
    for poly, text, conf in engine.detect_and_read(img):
        xs = [p[0] for p in poly]
        ys = [p[1] for p in poly]
        words.append(Word(text=text, box=Box(min(xs) / W, min(ys) / H, max(xs) / W, max(ys) / H),
                          conf=conf, source=engine.name))
    return words


def merge_lines(words: list[Word], y_tol: float = 0.5, gap_factor: float = 1.6) -> list[Word]:
    """Une palabras vecinas de la misma línea (la capa PDF y algunos OCR entregan palabras sueltas).

    Dos palabras se unen si tienen altura similar, su centro vertical coincide y la separación
    horizontal es menor a gap_factor x altura. Se usan componentes conexas (union-find), de modo
    que textos de distinto tamaño en la misma franja horizontal no se mezclan.
    """
    n = len(words)
    parent = list(range(n))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    order = sorted(range(n), key=lambda i: words[i].box.x0)
    for a_i, a in enumerate(order):
        A = words[a].box
        for b in order[a_i + 1:]:
            B = words[b].box
            h = min(A.h, B.h)
            if B.x0 - A.x1 > gap_factor * max(A.h, B.h):
                if B.x0 > A.x1 + 0.2:
                    break
                continue
            if B.x0 - A.x1 < -0.3 * h:
                continue
            if max(A.h, B.h) > 1.6 * h or abs(A.cy - B.cy) > y_tol * h:
                continue
            parent[find(b)] = find(a)
    groups: dict[int, list[Word]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(words[i])
    out = []
    for ln in groups.values():
        ln.sort(key=lambda w: w.box.x0)
        out.append(Word(" ".join(w.text for w in ln),
                        Box(min(w.box.x0 for w in ln), min(w.box.y0 for w in ln), max(w.box.x1 for w in ln),
                            max(w.box.y1 for w in ln)), min(w.conf for w in ln), ln[0].source))
    out.sort(key=lambda w: (w.box.cy, w.box.x0))
    return out


def find_anchor(words: list[Word], anchors: list[str], roi: Optional[Box] = None) -> Optional[Word]:
    """Busca la palabra/línea cuyo texto normalizado contiene alguna de las anclas."""
    best = None
    for a in anchors:
        na = norm_text(a)
        if not na:
            continue
        for w in words:
            nw = norm_text(w.text)
            if na in nw and (roi is None or roi.contains_pt(w.box.cx, w.box.cy)):
                # preferir la coincidencia más corta (más específica)
                score = len(na) / max(1, len(nw))
                if best is None or score > best[0]:
                    best = (score, w)
    return best[1] if best else None
