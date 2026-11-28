"""Reconocimiento de dígitos manuscritos con ONNX Runtime.

Cada casilla (centena, decena, unidad) se procesa por separado:
  recorte -> separación de tinta -> limpieza de restos de líneas -> decisión vacío/ilegible/dígito
  -> normalización estilo MNIST (28x28) -> modelo ONNX -> softmax.

Una casilla sin tinta suficiente NUNCA se convierte en 0: queda como "vacio" (o "ilegible").
"""
from __future__ import annotations

import json
import unicodedata
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

from .types import Box, DigitResult

_CONFUSABLE = str.maketrans({"O": "0", "o": "0", "D": "0", "Q": "0", "I": "1", "l": "1", "|": "1", "i": "1",
                             "!": "1", "Z": "2", "z": "2", "S": "5", "s": "5", "G": "6", "b": "6", "B": "8",
                             "g": "9", "q": "9", "T": "7", "A": "4"})


def ink_mask(crop_bgr: np.ndarray) -> np.ndarray:
    """Máscara binaria de tinta (manuscrita) dentro de una casilla."""
    hsv = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2HSV)
    gray = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY)
    colored = (hsv[..., 1] > 70) & (hsv[..., 2] > 50)
    # umbral para tinta oscura: relativo al fondo de la casilla (blanco o gris de relleno)
    bg = float(np.percentile(gray, 90))
    dark = gray < min(bg - 45, 170)
    m = (colored | dark).astype(np.uint8) * 255
    return m


def clean_mask(m: np.ndarray) -> np.ndarray:
    """Elimina restos de bordes de la tabla y motas pequeñas."""
    h, w = m.shape
    n, lab, st, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    out = np.zeros_like(m)
    min_area = max(4, int(0.002 * h * w))
    for i in range(1, n):
        x, y, cw, ch, area = st[i]
        if area < min_area:
            continue
        touches = x <= 1 or y <= 1 or x + cw >= w - 1 or y + ch >= h - 1
        thin_line = (cw <= max(3, 0.08 * w) and ch >= 0.6 * h) or (ch <= max(3, 0.08 * h) and cw >= 0.6 * w)
        if touches and thin_line:
            continue  # resto de línea de tabla
        if touches and area < 0.01 * h * w:
            continue
        out[lab == i] = 255
    # un dígito es un trazo grande: si ningún componente alcanza ~30% de la altura de la casilla,
    # lo que queda es ruido/residuo (no se interpreta como dígito)
    if out.any():
        n2, _, st2, _ = cv2.connectedComponentsWithStats(out, connectivity=8)
        if max(st2[k][3] for k in range(1, n2)) < 0.3 * h:
            return np.zeros_like(out)
    return out


def to_mnist(mask: np.ndarray) -> Optional[np.ndarray]:
    ys, xs = np.where(mask > 0)
    if xs.size == 0:
        return None
    x0, x1, y0, y1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
    d = mask[y0:y1, x0:x1].astype(np.float32) / 255.0
    h, w = d.shape
    s = 20.0 / max(h, w)
    nh, nw = max(1, int(round(h * s))), max(1, int(round(w * s)))
    # grosor de trazo similar a MNIST: dilatar levemente si el trazo es muy fino tras reducir
    d = cv2.resize(d, (nw, nh), interpolation=cv2.INTER_AREA)
    if d.max() > 0:
        d = d / d.max()
    canvas = np.zeros((28, 28), np.float32)
    oy, ox = (28 - nh) // 2, (28 - nw) // 2
    canvas[oy:oy + nh, ox:ox + nw] = d
    m = cv2.moments(canvas)
    if m["m00"] > 0:
        cx, cy = m["m10"] / m["m00"], m["m01"] / m["m00"]
        M = np.float32([[1, 0, 14 - cx], [0, 1, 14 - cy]])
        canvas = cv2.warpAffine(canvas, M, (28, 28))
    return np.clip(canvas, 0, 1)


class DigitRecognizer:
    def __init__(self, model_path: Path):
        import onnxruntime as ort

        self.model_path = Path(model_path)
        so = ort.SessionOptions()
        so.log_severity_level = 3
        self.sess = ort.InferenceSession(str(self.model_path), so, providers=["CPUExecutionProvider"])
        self.inp = self.sess.get_inputs()[0].name
        card = self.model_path.with_suffix(".json")
        self.card = json.loads(card.read_text(encoding="utf-8")) if card.exists() else {}

    def predict(self, batch: np.ndarray) -> np.ndarray:
        """batch: Nx28x28 en [0,1] -> probabilidades Nx10."""
        if len(batch) == 0:
            return np.zeros((0, 10), np.float32)
        logits = self.sess.run(None, {self.inp: batch[:, None].astype(np.float32)})[0]
        e = np.exp(logits - logits.max(1, keepdims=True))
        return e / e.sum(1, keepdims=True)

    def read_cells(self, img_bgr: np.ndarray, cell_boxes: list[Box], positions: list[str],
                   min_ink: float, doubtful_ink: float, inset: float = 0.07) -> tuple[list[DigitResult], list[np.ndarray]]:
        H, W = img_bgr.shape[:2]
        results: list[DigitResult] = []
        normed: list[Optional[np.ndarray]] = []
        for b, pos in zip(cell_boxes, positions):
            dx, dy = b.w * inset, b.h * inset
            x0, y0 = int(max(0, b.x0 + dx)), int(max(0, b.y0 + dy))
            x1, y1 = int(min(W, b.x1 - dx)), int(min(H, b.y1 - dy))
            crop = img_bgr[y0:y1, x0:x1]
            if crop.size == 0:
                results.append(DigitResult(pos, b, "ilegible", None, 0.0))
                normed.append(None)
                continue
            m = clean_mask(ink_mask(crop))
            ratio = float((m > 0).mean())
            if ratio < doubtful_ink:
                results.append(DigitResult(pos, b, "vacio", None, 1.0, ink_ratio=ratio))
                normed.append(None)
                continue
            if ratio < min_ink:
                results.append(DigitResult(pos, b, "ilegible", None, 0.0, ink_ratio=ratio))
                normed.append(None)
                continue
            results.append(DigitResult(pos, b, "digito", None, 0.0, ink_ratio=ratio))
            normed.append(to_mnist(m))
        idx = [i for i, n in enumerate(normed) if n is not None]
        if idx:
            probs = self.predict(np.stack([normed[i] for i in idx]))
            for i, p in zip(idx, probs):
                order = np.argsort(-p)[:3]
                results[i].digit = int(order[0])
                results[i].conf = float(p[order[0]])
                results[i].top3 = [(int(k), round(float(p[k]), 4)) for k in order]
        return results, [n for n in normed]


def compose_value(digits: list[DigitResult], weights: list[int]) -> tuple[str, Optional[int], Optional[int], float, list[str]]:
    """Reconstruye el valor: valor = centena*100 + decena*10 + unidad.

    - raw conserva la representación original ("007"; "_" = vacío, "?" = ilegible).
    - value solo se calcula si TODAS las casillas tienen dígito.
    - suggested_value interpreta vacíos a la izquierda como ceros, solo como sugerencia para
      el revisor (nunca se usa sin confirmación).
    """
    raw = "".join(str(d.digit) if d.state == "digito" else ("_" if d.state == "vacio" else "?") for d in digits)
    flags: list[str] = []
    conf = min((d.conf for d in digits if d.state == "digito"), default=0.0)
    if all(d.state == "digito" for d in digits):
        val = sum(d.digit * w for d, w in zip(digits, weights))  # type: ignore[operator]
        return raw, val, val, conf, flags
    if all(d.state == "vacio" for d in digits):
        return raw, None, None, 1.0, ["campo_vacio"]
    if any(d.state == "ilegible" for d in digits):
        flags.append("casilla_ilegible")
    sug = None
    stripped = raw.lstrip("_")
    if stripped and all(c.isdigit() for c in stripped):
        flags.append("vacios_a_la_izquierda")
        sug = int(stripped)
    else:
        flags.append("vacio_intermedio")
    return raw, None, sug, conf if sug is not None else 0.0, flags


def normalize_region_text(t: str, n_digits: int) -> Optional[str]:
    s = unicodedata.normalize("NFKC", t or "")  # dígitos de ancho completo -> ASCII
    s = s.translate(_CONFUSABLE)
    s = "".join(c for c in s if c.isdigit())
    return s if s else None
