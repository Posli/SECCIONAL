"""Visión artificial: detección de múltiples actas por página, separación,
corrección de perspectiva/inclinación, orientación y normalización de dimensiones."""
from __future__ import annotations

from typing import Optional

import cv2
import numpy as np

from .template_engine import Template, VisualReference


def order_quad(pts: np.ndarray) -> np.ndarray:
    """Ordena 4 puntos como sup-izq, sup-der, inf-der, inf-izq."""
    pts = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    s = pts.sum(1)
    d = np.diff(pts, axis=1).ravel()
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]], dtype=np.float32)


def _quad_dims(q: np.ndarray) -> tuple[float, float]:
    w = (np.linalg.norm(q[1] - q[0]) + np.linalg.norm(q[2] - q[3])) / 2
    h = (np.linalg.norm(q[3] - q[0]) + np.linalg.norm(q[2] - q[1])) / 2
    return float(w), float(h)


def detect_acta_quads(img: np.ndarray, min_area_frac: float = 0.008,
                      aspect: tuple[float, float] = (1.15, 1.75), work_long_side: int = 2400) -> list[np.ndarray]:
    """Detección independiente de la resolución: la página se lleva a un tamaño de trabajo,
    se detecta y las coordenadas se devuelven en la escala original."""
    h, w = img.shape[:2]
    s = work_long_side / max(h, w)
    if abs(s - 1) > 0.05:
        small = cv2.resize(img, (max(1, int(w * s)), max(1, int(h * s))),
                           interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)
        return [q / s for q in _detect_quads(small, min_area_frac, aspect)]
    return _detect_quads(img, min_area_frac, aspect)


def _detect_quads(img: np.ndarray, min_area_frac: float, aspect: tuple[float, float]) -> list[np.ndarray]:
    """Detecta los bordes exteriores (cuadriláteros) de las actas presentes en una página.

    Soporta varias actas por página. Devuelve cuadriláteros ordenados de arriba-abajo,
    izquierda-derecha. Lista vacía si no se encuentra ningún borde.
    """
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    H, W = gray.shape
    page_area = H * W
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    bw = cv2.adaptiveThreshold(blur, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 31, 10)
    edges = cv2.Canny(blur, 40, 120)
    mask = cv2.bitwise_or(bw, edges)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    cands: list[tuple[float, np.ndarray]] = []
    for c in contours:
        area = cv2.contourArea(c)
        if area < min_area_frac * page_area:
            continue
        peri = cv2.arcLength(c, True)
        approx = cv2.approxPolyDP(c, 0.02 * peri, True)
        if len(approx) == 4 and cv2.isContourConvex(approx):
            q = order_quad(approx)
        else:
            rect = cv2.minAreaRect(c)
            q = order_quad(cv2.boxPoints(rect))
            # descartar contornos que no se parecen a un rectángulo
            if area < 0.85 * cv2.contourArea(q.reshape(-1, 1, 2)):
                continue
        w, h = _quad_dims(q)
        r = max(w, h) / max(1.0, min(w, h))
        if not (aspect[0] <= r <= aspect[1]):
            continue
        cands.append((cv2.contourArea(q.reshape(-1, 1, 2)), q))
    cands.sort(key=lambda t: -t[0])
    kept: list[np.ndarray] = []
    for area, q in cands:
        poly = q.reshape(-1, 1, 2)
        inside = False
        for k in kept:
            kp = k.reshape(-1, 1, 2)
            n_in = sum(cv2.pointPolygonTest(kp, (float(x), float(y)), True) > -0.01 * max(H, W) for x, y in q)
            if n_in >= 3:  # contenido en un acta ya aceptada (tabla interna o doble borde)
                inside = True
                break
        if not inside:
            kept.append(q)
    kept.sort(key=lambda q: (round(q[:, 1].min() / (0.2 * H)), q[:, 0].min()))
    return kept


def warp_quad(img: np.ndarray, quad: np.ndarray, out_w: int, out_h: int) -> tuple[np.ndarray, np.ndarray]:
    """Corrige perspectiva e inclinación llevando el cuadrilátero a un rectángulo out_w x out_h."""
    dst = np.array([[0, 0], [out_w - 1, 0], [out_w - 1, out_h - 1], [0, out_h - 1]], dtype=np.float32)
    M = cv2.getPerspectiveTransform(order_quad(quad), dst)
    warped = cv2.warpPerspective(img, M, (out_w, out_h), flags=cv2.INTER_AREA if _quad_dims(quad)[0] > out_w else cv2.INTER_CUBIC,
                                 borderMode=cv2.BORDER_REPLICATE)
    return warped, M


def rotate_k(img: np.ndarray, k: int) -> np.ndarray:
    k %= 4
    if k == 0:
        return img
    return cv2.rotate(img, [None, cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_180, cv2.ROTATE_90_COUNTERCLOCKWISE][k])


def _roi(img: np.ndarray, roi: list[float]) -> np.ndarray:
    H, W = img.shape[:2]
    x0, y0, x1, y1 = roi
    return img[int(y0 * H):max(int(y0 * H) + 1, int(y1 * H)), int(x0 * W):max(int(x0 * W) + 1, int(x1 * W))]


def visual_score(gray: np.ndarray, refs: list[VisualReference]) -> float:
    """Puntaje 0..1 de coincidencia de los elementos visuales de referencia de una plantilla."""
    if not refs:
        return 0.0
    tot = 0.0
    wsum = 0.0
    for r in refs:
        g = _roi(gray, r.roi).astype(np.float32) / 255.0
        if g.size == 0:
            continue
        if r.kind == "dark_region":
            s = float(1.0 - g.mean())
        elif r.kind == "light_region":
            s = float(g.mean())
        else:  # barcode_region: barras verticales => gradiente horizontal >> vertical
            gx = np.abs(cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)).mean()
            gy = np.abs(cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)).mean()
            s = float(gx / (gx + gy + 1e-6))
        tot += r.weight * s
        wsum += r.weight
    return tot / max(wsum, 1e-6)


def find_quad_in_crop(img: np.ndarray, aspect: tuple[float, float]) -> Optional[np.ndarray]:
    """Busca el borde exterior del acta dentro de un recorte (el mayor cuadrilátero)."""
    qs = detect_acta_quads(img, min_area_frac=0.35, aspect=aspect, work_long_side=max(img.shape[:2]))
    return qs[0] if qs else None


def normalize_acta(img: np.ndarray, quad: Optional[np.ndarray], templates: list[Template]) -> dict:
    """Rectifica el acta y determina su orientación (0/90/180/270) con los elementos visuales
    de referencia de las plantillas. Devuelve dict con imagen normalizada, rotación, matriz
    y puntajes por plantilla."""
    H, W = img.shape[:2]
    if quad is None:
        quad = np.array([[0, 0], [W - 1, 0], [W - 1, H - 1], [0, H - 1]], dtype=np.float32)
    q = order_quad(quad)
    qw, qh = _quad_dims(q)
    ref_w, ref_h = templates[0].reference_size if templates else (1600, 2160)
    # rectificar a un rectángulo con la misma orientación que el cuadrilátero
    if qw <= qh:
        warped, M = warp_quad(img, q, ref_w, ref_h)
        ks = [0, 2]
    else:
        warped, M = warp_quad(img, q, ref_h, ref_w)
        ks = [1, 3]
    best = None
    scores = {}
    for k in ks:
        cand = rotate_k(warped, k)
        if cand.shape[1] != ref_w or cand.shape[0] != ref_h:
            cand = cv2.resize(cand, (ref_w, ref_h), interpolation=cv2.INTER_AREA)
        g = cv2.cvtColor(cand, cv2.COLOR_BGR2GRAY)
        for t in templates:
            s = visual_score(g, t.visual_references)
            scores[f"{t.id}@{k * 90}"] = round(s, 4)
            if best is None or s > best[0]:
                best = (s, k, cand)
    assert best is not None
    # margen entre la mejor ROTACIÓN y la segunda (no entre plantillas: varias pueden compartir diseño)
    by_rot: dict[str, float] = {}
    for key, v in scores.items():
        rot = key.rsplit("@", 1)[1]
        by_rot[rot] = max(by_rot.get(rot, 0.0), v)
    rot_scores = sorted(by_rot.values(), reverse=True)
    return {
        "image": best[2],
        "rotation": best[1] * 90,
        "homography": M,
        "quad": q.tolist(),
        "visual_scores": scores,
        "orientation_margin": round(rot_scores[0] - rot_scores[1], 4) if len(rot_scores) > 1 else None,
    }


def map_points(pts: np.ndarray, M: np.ndarray, rotation: int, warped_size: tuple[int, int]) -> np.ndarray:
    """Transforma puntos (Nx2) de la imagen original a la imagen normalizada (después de rotar)."""
    p = cv2.perspectiveTransform(np.asarray(pts, np.float32).reshape(-1, 1, 2), M).reshape(-1, 2)
    w, h = warped_size  # tamaño ANTES de rotar
    k = (rotation // 90) % 4
    x, y = p[:, 0].copy(), p[:, 1].copy()
    if k == 1:
        p = np.stack([h - 1 - y, x], 1)
    elif k == 2:
        p = np.stack([w - 1 - x, h - 1 - y], 1)
    elif k == 3:
        p = np.stack([y, w - 1 - x], 1)
    return p
