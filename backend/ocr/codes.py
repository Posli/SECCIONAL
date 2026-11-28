"""Lectura de códigos de barras y QR (cuando son legibles).

El contenido se guarda como identificador; NUNCA se asume que contiene resultados.
"""
from __future__ import annotations

import cv2
import numpy as np

from .types import Box


def read_codes(img_bgr: np.ndarray, rois: list[list[float]]) -> list[dict]:
    H, W = img_bgr.shape[:2]
    out = []
    try:
        import zxingcpp  # type: ignore
    except Exception:  # noqa: BLE001
        zxingcpp = None
    for roi in rois:
        b = Box.from_list(roi)
        crop = img_bgr[int(b.y0 * H):int(b.y1 * H), int(b.x0 * W):int(b.x1 * W)]
        if crop.size == 0:
            continue
        found = []
        if zxingcpp is not None:
            for scale in (1.0, 0.6, 1.6):
                im = crop if scale == 1.0 else cv2.resize(crop, None, fx=scale, fy=scale)
                for r in zxingcpp.read_barcodes(im):
                    found.append({"format": r.format.name, "text": r.text})
                if found:
                    break
        if not found:
            det = cv2.QRCodeDetector()
            txt, pts, _ = det.detectAndDecode(crop)
            if txt:
                found.append({"format": "QRCode", "text": txt})
            elif pts is not None:
                found.append({"format": "QRCode", "text": None, "estado": "detectado_no_legible"})
        for f in found:
            f["roi"] = roi
            f.setdefault("estado", "leido" if f.get("text") else "detectado_no_legible")
            out.append(f)
        if not found:
            out.append({"roi": roi, "format": None, "text": None, "estado": "no_detectado"})
    return out
