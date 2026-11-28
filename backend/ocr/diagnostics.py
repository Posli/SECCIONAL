"""Imágenes de diagnóstico: regiones detectadas, campos asignados y resultados."""
from __future__ import annotations

import cv2
import numpy as np

from .template_engine import Template
from .types import Box, NumericField, TextField

COLORS = {
    "total_sufragantes": (0, 0, 220),
    "blancos": (0, 140, 255),
    "nulos": (160, 0, 160),
    "candidato": (0, 150, 0),
    "ident": (200, 90, 0),
    "visual": (120, 120, 120),
    "code": (180, 0, 180),
    "error": (0, 0, 255),
}


def _put(img, text, org, color, scale=0.55, thick=1):
    x, y = int(org[0]), int(org[1])
    (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, scale, thick)
    cv2.rectangle(img, (x, y - th - 4), (x + tw + 4, y + 2), (255, 255, 255), -1)
    cv2.putText(img, text, (x + 2, y - 2), cv2.FONT_HERSHEY_SIMPLEX, scale, color, thick, cv2.LINE_AA)


def _rect(img, b: Box, color, thick=2):
    cv2.rectangle(img, (int(b.x0), int(b.y0)), (int(b.x1), int(b.y1)), color, thick)


def page_overlay(page_img: np.ndarray, quads: list) -> np.ndarray:
    out = page_img.copy()
    for i, q in enumerate(quads):
        pts = np.asarray(q, np.int32).reshape(-1, 1, 2)
        cv2.polylines(out, [pts], True, (0, 0, 255), max(2, out.shape[1] // 500))
        _put(out, f"acta {i + 1}", pts[0, 0], (0, 0, 255), scale=max(0.6, out.shape[1] / 1500))
    return out


def acta_overlay(img: np.ndarray, template: Template, numeric: list[NumericField], ident: dict[str, TextField],
                 cells: list, codes: list[dict]) -> np.ndarray:
    H, W = img.shape[:2]
    out = img.copy()
    for c in cells:
        _rect(out, c.box, (200, 200, 200), 1)
    for r in template.visual_references:
        _rect(out, Box.from_list(r.roi).scale(W, H), COLORS["visual"], 1)
    for c in codes:
        b = Box.from_list(c["roi"]).scale(W, H)
        _rect(out, b, COLORS["code"], 1)
        _put(out, f"{c.get('format') or 'codigo'}: {c['estado']}", (b.x0, b.y1 + 16), COLORS["code"], 0.45)
    for k, tf in ident.items():
        if tf.box_norm is not None:
            b = tf.box_norm.scale(W, H)
            _rect(out, b, COLORS["ident"] if tf.value else COLORS["error"], 2)
            _put(out, f"{k}={tf.value}", (b.x0, b.y0 - 2), COLORS["ident"], 0.45)
    rows = []
    for n_i, nf in enumerate(numeric, 1):
        col = COLORS.get(nf.kind, (0, 0, 0))
        if nf.value is None or "discrepancia_metodos" in nf.flags:
            col = COLORS["error"]
        _rect(out, nf.box_px, col, 3)
        for d in nf.digits:
            _rect(out, d.box_px, col, 1)
        _put(out, str(n_i), (nf.box_px.x1 + 3, nf.box_px.y0 + 22), col, 0.6, 2)
        txt = f"{n_i:>2} {nf.key:<20} {nf.raw:>4} " + (f"={nf.value:<4}" if nf.value is not None else "=--  ") + \
            f" c={nf.conf:.2f}" + (f" reg={nf.region_text}" if nf.region_text is not None else "") + \
            (f" [{','.join(f for f in nf.flags if f != 'celda_inferida')}]" if set(nf.flags) - {"celda_inferida"} else "")
        rows.append((txt, col))
    panel = np.full((H, 900, 3), 255, np.uint8)
    _put(panel, f"Plantilla {template.id} v{template.version}", (10, 30), (0, 0, 0), 0.7, 2)
    for r_i, (txt, col) in enumerate(rows):
        cv2.putText(panel, txt, (10, 70 + 26 * r_i), cv2.FONT_HERSHEY_SIMPLEX, 0.5, col, 1, cv2.LINE_AA)
    return np.hstack([out, panel])
