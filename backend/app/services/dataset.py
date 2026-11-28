"""Exporta los dígitos de actas CONFIRMADAS como dataset etiquetado (data/dataset_digitos/<d>/*.png)
para afinar el modelo con caligrafía real:  python -m tools.train_digit_model --extra ../data/dataset_digitos
"""
from __future__ import annotations

import cv2
import numpy as np

from ocr.digits import clean_mask, ink_mask, to_mnist
from ocr.loader import imread_unicode, imwrite_unicode

from ..config import settings
from ..models import Acta
from .actas import active_campos


def export_acta(acta: Acta) -> int:
    n = 0
    cache: dict[str, np.ndarray] = {}
    pages = {p.id: p for p in acta.paginas}
    for c in active_campos(acta):
        if c.valor_confirmado is None or not c.digitos or c.pagina_id not in pages:
            continue
        raw = str(c.valor_confirmado).zfill(len(c.digitos))
        if len(raw) != len(c.digitos):
            continue
        path = pages[c.pagina_id].imagen_normalizada
        if not path:
            continue
        if path not in cache:
            cache[path] = imread_unicode(__import__("pathlib").Path(path))
        img = cache[path]
        if img is None:
            continue
        for d, label in zip(c.digitos, raw):
            if d.get("state") != "digito":
                continue
            x0, y0, x1, y1 = d["box_px"]
            dx, dy = (x1 - x0) * 0.07, (y1 - y0) * 0.07
            crop = img[int(y0 + dy):int(y1 - dy), int(x0 + dx):int(x1 - dx)]
            m = to_mnist(clean_mask(ink_mask(crop))) if crop.size else None
            if m is None:
                continue
            out = settings.dataset_dir / label / f"acta{acta.id}_{c.id}_{d['position']}.png"
            imwrite_unicode(out, (m * 255).astype(np.uint8))
            n += 1
    return n
