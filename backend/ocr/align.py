"""Enderezado de FOTOS de actas usando el texto impreso como referencia.

Una foto de celular no tiene un borde limpio (fondo, otros papeles, hoja doblada). Pero el texto impreso del
formato (ELECCIONES SECCIONALES..., PROVINCIA, PARROQUIA, TOTAL DE SUFRAGANTES, VOTOS BLANCOS, LISTAS...)
siempre está en el mismo lugar. El OCR lo encuentra en la foto y, comparando con su posición conocida en la
plantilla, se calcula la homografía (perspectiva) con RANSAC, que descarta coincidencias erróneas.
"""
from __future__ import annotations

import difflib
from typing import Optional

import cv2
import numpy as np

from .text import OCREngine, norm_text


def _locate(anchor: str, text: str) -> Optional[tuple[int, int]]:
    """Posición (inicio, fin) del ancla dentro del texto normalizado de una línea (tolerante a errores)."""
    if not anchor or not text:
        return None
    i = text.find(anchor)
    if i >= 0:
        return i, i + len(anchor)
    n = len(anchor)
    if len(text) < n * 0.7:
        return None
    best = (0.0, None)
    for L in (n - 1, n, n + 1):
        for s in range(0, max(1, len(text) - L + 1)):
            r = difflib.SequenceMatcher(None, text[s:s + L], anchor).ratio()
            if r > best[0]:
                best = (r, (s, s + L))
    return best[1] if best[0] >= 0.84 else None


def _matches(lines: list, anchors: list[dict], scale: float) -> tuple[list, list, list[str]]:
    src, dst, used = [], [], []
    for a in anchors:
        an = norm_text(a["text"])
        cands = []
        for poly, txt, conf in lines:
            nt = norm_text(txt)
            loc = _locate(an, nt)
            if loc is None:
                continue
            xs = [p[0] for p in poly]
            ys = [p[1] for p in poly]
            x0, x1 = min(xs) / scale, max(xs) / scale
            cy = (min(ys) + max(ys)) / 2 / scale
            frac0, frac1 = loc[0] / max(1, len(nt)), loc[1] / max(1, len(nt))
            cands.append((x0 + frac0 * (x1 - x0), x0 + frac1 * (x1 - x0), cy))
        if len(cands) != 1:  # ancla ausente o repetida (ambigua): no se usa
            continue
        ax0, ax1, cy = cands[0]
        for mode in a.get("points", ["left"]):
            if mode == "left":
                src.append((ax0, cy)); dst.append((a["x0"], a["y"]))
            elif mode == "right" and "x1" in a:
                src.append((ax1, cy)); dst.append((a["x1"], a["y"]))
        used.append(a["text"])
    return src, dst, used


def _plausible(M: np.ndarray, w: int, h: int, W: int, H: int) -> bool:
    """Descarta homografías absurdas (espejo, giro grande, deformación extrema) producto de coincidencias casuales."""
    A = M[:2, :2] / M[2, 2]
    if np.linalg.det(A) <= 0:
        return False  # espejo
    # el texto ya está en la orientación probada: la imagen enderezada no debe quedar girada
    ang = np.degrees(np.arctan2(A[1, 0], A[0, 0]))
    if abs(ang) > 20:
        return False
    corners = np.float32([[0, 0], [w, 0], [w, h], [0, h]]).reshape(-1, 1, 2)
    q = cv2.perspectiveTransform(corners, M).reshape(-1, 2)
    if not cv2.isContourConvex(q.astype(np.float32).reshape(-1, 1, 2)):
        return False
    area = cv2.contourArea(q.astype(np.float32))
    return 0.3 * W * H <= area <= 4.0 * W * H


def align_by_text(img: np.ndarray, anchors: list[dict], ocr: OCREngine, ref_size: tuple[int, int],
                  try_rotations: bool = True) -> Optional[dict]:
    """Devuelve {'image', 'homography', 'rotation', 'inliers', 'anchors'} o None si no hay suficientes anclas."""
    W, H = ref_size
    best = None
    for k in ([0, 1, 2, 3] if try_rotations else [0]):
        im = img if k == 0 else cv2.rotate(img, [None, cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_180,
                                                  cv2.ROTATE_90_COUNTERCLOCKWISE][k])
        h, w = im.shape[:2]
        scale = min(1.0, 2000 / max(h, w))
        small = cv2.resize(im, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else im
        lines = ocr.detect_and_read(small)
        src, dst, used = _matches(lines, anchors, scale)
        if len(src) >= 5:
            S = np.float32(src).reshape(-1, 1, 2)
            D = np.float32([(x * W, y * H) for x, y in dst]).reshape(-1, 1, 2)
            M, mask = cv2.findHomography(S, D, cv2.RANSAC, 0.012 * W)
            if M is not None and _plausible(M, w, h, W, H):
                inl = int(mask.sum())
                if best is None or inl > best["inliers"]:
                    warped = cv2.warpPerspective(im, M, (W, H), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT,
                                                 borderValue=(255, 255, 255))
                    best = {"image": warped, "homography": M, "rotation": k * 90, "inliers": inl, "anchors": used}
        if best is not None and best["inliers"] >= 14:
            break  # orientación clara: no hace falta probar las demás
    return best if best is not None and best["inliers"] >= 5 else None
