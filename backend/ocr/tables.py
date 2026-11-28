"""Detección dinámica de tablas, líneas y casillas numéricas.

No usa coordenadas fijas: extrae las líneas horizontales/verticales con morfología,
reconstruye las celdas y agrupa celdas contiguas del mismo tamaño en grupos de N
(centena, decena, unidad). Así se soportan tablas con más filas, columnas adicionales,
bloques desplazados y variaciones de tamaño de casillas.

Robustez frente a trazos manuscritos que tocan o cruzan las líneas:
  1. La tinta de color (bolígrafo azul, etc.) se suprime antes de buscar líneas.
  2. Pasada de regularización: las columnas detectadas completas definen la posición
     de los separadores; las filas de la misma columna donde un trazo rompió una celda
     se reconstruyen con esos separadores (se marcan como "celda_inferida").
"""
from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from .types import Box


@dataclass
class Cell:
    box: Box  # px
    inferred: bool = False


@dataclass
class NumericBoxes:
    cells: list[Cell]
    flags: list[str] = field(default_factory=list)

    @property
    def box(self) -> Box:
        return Box(self.cells[0].box.x0, min(c.box.y0 for c in self.cells), self.cells[-1].box.x1,
                   max(c.box.y1 for c in self.cells))


def color_ink_mask(img_bgr: np.ndarray) -> np.ndarray:
    """Píxeles de tinta saturada (azul, roja, verde): normalmente escritura manuscrita."""
    hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
    colored = (hsv[..., 1] > 70) & (hsv[..., 2] > 60)
    return cv2.dilate(colored.astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool)


def line_masks(img_bgr: np.ndarray, min_h_len: int, min_v_len: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Máscaras de líneas horizontales y verticales.

    - Horizontales: la tinta de color se considera oscura, para que un dígito que cruza una
      línea no la interrumpa (la apertura con kernel largo elimina el resto del dígito).
    - Verticales: la tinta de color se elimina, para que trazos como "1" no parezcan separadores.
    """
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    colored = color_ink_mask(img_bgr)
    # oscuridad relativa al fondo local (máximo local): una línea tenue junto a dígitos grandes
    # sigue siendo detectable, a diferencia del umbral adaptativo por media.
    bg = cv2.dilate(gray, cv2.getStructuringElement(cv2.MORPH_RECT, (31, 31)))
    diff = cv2.subtract(bg, gray)
    # umbral adaptado al ruido: desviación robusta (MAD) de la diferencia en zonas de fondo
    d_bg = diff[diff < 30]
    sigma = 1.4826 * float(np.median(np.abs(d_bg - np.median(d_bg)))) if d_bg.size else 3.0
    thr = float(np.clip(5.0 * sigma + 8.0, 18.0, 40.0))
    bw = ((diff > thr) | (gray < 110)).astype(np.uint8) * 255
    bw_h = bw.copy()
    bw_h[colored] = 255
    bw_v = bw.copy()
    bw_v[colored] = 0
    hor = cv2.morphologyEx(bw_h, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (min_h_len, 1)))
    # adelgazar: la línea no debe heredar el grosor de los dígitos que la cruzan
    hor = cv2.morphologyEx(hor, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (min_h_len, 1)))
    ver = cv2.morphologyEx(bw_v, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, min_v_len)))
    # cerrar pequeñas interrupciones (escaneos de baja calidad)
    hor = cv2.morphologyEx(hor, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (15, 1)))
    ver = cv2.morphologyEx(ver, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (1, 15)))
    hor = cv2.dilate(hor, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)))
    ver = cv2.dilate(ver, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)))
    light = cv2.medianBlur(gray, 5)
    light[colored] = 255
    return hor, ver, light


def _interior_is_light(light: np.ndarray, b: Box) -> bool:
    """Las casillas de votos son blancas o gris claro; descarta bandas negras/oscuras."""
    dx, dy = b.w * 0.15, b.h * 0.15
    roi = light[int(b.y0 + dy):int(b.y1 - dy), int(b.x0 + dx):int(b.x1 - dx)]
    return roi.size > 0 and float(np.median(roi)) > 150


def detect_cells(hor: np.ndarray, ver: np.ndarray, light: np.ndarray, w_range: tuple[float, float],
                 h_range: tuple[float, float]) -> list[Cell]:
    grid = cv2.bitwise_or(hor, ver)
    inv = cv2.bitwise_not(grid)
    n, _, stats, _ = cv2.connectedComponentsWithStats(inv, connectivity=4)
    cells = []
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if not (w_range[0] <= w <= w_range[1] and h_range[0] <= h <= h_range[1]):
            continue
        if area < 0.75 * w * h:
            continue
        ar = w / max(1, h)
        if not (0.35 <= ar <= 2.2):
            continue
        b = Box(float(x), float(y), float(x + w), float(y + h))
        if _interior_is_light(light, b):
            cells.append(Cell(b))
    return cells


def chain_cells(cells: list[Cell], n_digits: int) -> list[NumericBoxes]:
    """Cadenas horizontales de celdas contiguas y similares; solo las de longitud n_digits."""
    cs = sorted(cells, key=lambda c: c.box.x0)
    used: set[int] = set()
    out = []
    for i in range(len(cs)):
        if i in used:
            continue
        chain = [i]
        while True:
            a = cs[chain[-1]].box
            best, nxt = 1e9, None
            for j in range(len(cs)):
                if j in used or j in chain:
                    continue
                b = cs[j].box
                gap = b.x0 - a.x1
                if gap < -0.2 * a.w or gap > 0.5 * a.w:
                    continue
                if abs(b.cy - a.cy) > 0.25 * a.h or abs(b.h - a.h) > 0.3 * a.h:
                    continue
                if abs(b.w - a.w) > 0.45 * max(a.w, b.w):
                    continue
                if gap < best:
                    best, nxt = gap, j
            if nxt is None:
                break
            chain.append(nxt)
        used.update(chain)
        if len(chain) == n_digits:
            out.append(NumericBoxes([cs[k] for k in chain]))
    return out


def _peaks(profile: np.ndarray, thr: float, min_dist: int) -> list[int]:
    idx = np.where(profile >= thr)[0]
    if idx.size == 0:
        return []
    groups = np.split(idx, np.where(np.diff(idx) > 1)[0] + 1)
    pk = [int(g[np.argmax(profile[g])]) for g in groups]
    merged: list[int] = []
    for p in pk:
        if merged and p - merged[-1] < min_dist:
            if profile[p] > profile[merged[-1]]:
                merged[-1] = p
        else:
            merged.append(p)
    return merged


def regularize(fields: list[NumericBoxes], hor: np.ndarray, ver: np.ndarray, light: np.ndarray, n_digits: int,
               h_range: tuple[float, float], roi_px: Box | None = None) -> list[NumericBoxes]:
    """Reconstruye campos de filas donde la detección de celdas falló, usando los separadores
    verticales de la misma columna (alineación de tabla)."""
    if not fields:
        return fields
    H, W = hor.shape
    # agrupar por columna: misma x de inicio y fin (tolerancia de media celda)
    cols: list[list[NumericBoxes]] = []
    for f in sorted(fields, key=lambda f: f.box.x0):
        for c in cols:
            ref = c[0].box
            tol = 0.5 * ref.w / n_digits
            if abs(f.box.x0 - ref.x0) < tol and abs(f.box.x1 - ref.x1) < tol:
                c.append(f)
                break
        else:
            cols.append([f])
    added: list[NumericBoxes] = []
    for col in cols:
        xs = np.array([[c.box.x0 for c in f.cells] + [f.cells[-1].box.x1] for f in col])
        seps = np.median(xs, axis=0)
        x0, x1 = int(max(0, seps[0] - 4)), int(min(W, seps[-1] + 4))
        # filas: líneas horizontales que cruzan la columna completa
        prof = hor[:, x0:x1].mean(axis=1) / 255.0
        ys = _peaks(prof, 0.6, int(h_range[0] * 0.5))
        existing = [f.box for f in col]
        for ya, yb in zip(ys, ys[1:]):
            h = yb - ya
            if not (h_range[0] <= h <= h_range[1]):
                continue
            cy = (ya + yb) / 2
            if any(e.y0 - 2 <= cy <= e.y1 + 2 for e in existing):
                continue
            # verificar que existan separadores verticales en esta franja (al menos los extremos)
            band = ver[ya + 2:yb - 1, :]
            if band.size == 0:
                continue
            ok = 0
            for s in seps:
                s0, s1 = int(max(0, s - 5)), int(min(W, s + 6))
                cov = band[:, s0:s1].max(axis=1).mean() / 255.0
                ok += cov > 0.6
            if ok < len(seps):
                continue
            if roi_px is not None and not roi_px.contains_pt((seps[0] + seps[-1]) / 2, cy):
                continue
            cells = [Cell(Box(float(seps[k]), float(ya), float(seps[k + 1]), float(yb)), inferred=True)
                     for k in range(n_digits)]
            if not all(_interior_is_light(light, c.box) for c in cells):
                continue
            added.append(NumericBoxes(cells, ["celda_inferida"]))
    return fields + added


def _typical_row_height(hor: np.ndarray, h_range: tuple[float, float], roi_px: Box | None) -> float | None:
    """Altura típica de fila: mediana de la separación entre líneas horizontales consecutivas."""
    H, W = hor.shape
    x0, x1 = (int(roi_px.x0), int(roi_px.x1)) if roi_px is not None else (0, W)
    y0, y1 = (int(roi_px.y0), int(roi_px.y1)) if roi_px is not None else (0, H)
    prof = hor[y0:y1, x0:x1].mean(axis=1) / 255.0
    ys = _peaks(prof, 0.08, int(h_range[0] * 0.5))
    d = [b - a for a, b in zip(ys, ys[1:]) if h_range[0] <= b - a <= h_range[1]]
    return float(np.median(d)) if d else None


def _iou(a: Box, b: Box) -> float:
    ix = a.x_overlap(b)
    iy = a.y_overlap(b)
    inter = ix * iy
    return inter / max(1e-6, a.w * a.h + b.w * b.h - inter)


def _resolve_overlaps(fields: list[NumericBoxes], n_digits: int) -> list[NumericBoxes]:
    """Cuando dos campos candidatos se superponen (p.ej. una cadena desplazada una casilla),
    se conserva el que está alineado con más campos de su misma columna (soporte de tabla)."""
    def support(f: NumericBoxes) -> int:
        tol = 0.35 * f.box.w / n_digits
        return sum(1 for g in fields if g is not f and abs(g.box.x0 - f.box.x0) < tol and abs(g.box.x1 - f.box.x1) < tol)

    scored = sorted(fields, key=lambda f: (-support(f), "celda_inferida" in f.flags, f.box.y0))
    kept: list[NumericBoxes] = []
    for f in scored:
        if any(_iou(f.box, k.box) > 0.15 for k in kept):
            continue
        kept.append(f)
    return kept


def detect_numeric_fields(img_bgr: np.ndarray, n_digits: int, cell_w: tuple[float, float],
                          cell_h: tuple[float, float], roi: Box | None = None) -> tuple[list[NumericBoxes], dict]:
    """Detecta todos los campos numéricos de n_digits casillas en el acta normalizada.

    cell_w / cell_h son rangos NORMALIZADOS (fracción del ancho/alto del acta).
    Dos escalas de separadores verticales:
      - cortos (una fila): necesarios para campos aislados;
      - largos (>= 1.6 filas): inmunes a trazos de dígitos en tinta negra que cruzan la casilla.
    """
    H, W = img_bgr.shape[:2]
    w_rng = (cell_w[0] * W, cell_w[1] * W)
    h_rng = (cell_h[0] * H, cell_h[1] * H)
    roi_px = roi.scale(W, H) if roi is not None else None
    min_h_len = max(20, int(2.2 * w_rng[1]))  # las líneas de tabla abarcan >= 3 casillas
    min_v_len = max(12, int(0.7 * h_rng[0]))
    hor, ver, light = line_masks(img_bgr, min_h_len, min_v_len)
    row_h = _typical_row_height(hor, h_rng, roi_px)
    cand: list[NumericBoxes] = []
    cells = detect_cells(hor, ver, light, w_rng, h_rng)
    cand += chain_cells(cells, n_digits)
    ver_long = None
    if row_h:
        k = int(1.6 * row_h)
        ver_long = cv2.morphologyEx(ver, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, k)))
        cells_long = detect_cells(hor, ver_long, light, w_rng, h_rng)
        cand += [f for f in chain_cells(cells_long, n_digits)]
    if roi_px is not None:
        cand = [f for f in cand if roi_px.contains_pt(f.box.cx, f.box.cy)]
    fields = _resolve_overlaps(cand, n_digits)
    fields = regularize(fields, hor, ver if ver_long is None else cv2.bitwise_or(ver, ver_long), light, n_digits,
                        h_rng, roi_px)
    fields = _resolve_overlaps(fields, n_digits)
    fields.sort(key=lambda f: (f.box.y0, f.box.x0))
    debug = {"cells": cells, "hor": hor, "ver": ver, "row_h": row_h}
    return fields, debug


def cluster_columns(fields: list[list[Cell]], min_gap_px: float) -> list[list[int]]:
    """Agrupa campos numéricos (listas de celdas) en columnas según la x de su centro."""
    if not fields:
        return []
    xs = sorted((sum(c.box.cx for c in f) / len(f), i) for i, f in enumerate(fields))
    cols: list[list[int]] = [[xs[0][1]]]
    last = xs[0][0]
    for x, i in xs[1:]:
        if x - last > min_gap_px:
            cols.append([i])
        else:
            cols[-1].append(i)
        last = x
    return cols


def fields_from_row_band(img_bgr: np.ndarray, anchor_cy_px: float, x_range_px: tuple[float, float], n_digits: int,
                         w_range: tuple[float, float], h_range: tuple[float, float]) -> NumericBoxes | None:
    """Respaldo guiado por ancla: en la franja de la fila de una etiqueta, busca n+1 separadores
    verticales equiespaciados (regularidad de la tabla), aunque los dígitos crucen las casillas."""
    H, W = img_bgr.shape[:2]
    hor, ver, _ = line_masks(img_bgr, max(20, int(2.2 * w_range[1])), max(12, int(0.7 * h_range[0])))
    x0, x1 = int(max(0, x_range_px[0])), int(min(W, x_range_px[1]))
    if x1 - x0 < n_digits * w_range[0]:
        return None
    prof = hor[:, x0:x1].mean(axis=1) / 255.0
    ys = _peaks(prof, 0.3, int(h_range[0] * 0.5))
    above = [y for y in ys if y < anchor_cy_px]
    below = [y for y in ys if y > anchor_cy_px]
    if not above or not below:
        return None
    ya, yb = above[-1], below[0]
    if not (h_range[0] <= yb - ya <= h_range[1]):
        return None
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    bgm = cv2.dilate(gray, cv2.getStructuringElement(cv2.MORPH_RECT, (31, 31)))
    band = (cv2.subtract(bgm, gray)[ya + 2:yb - 1, x0:x1] > 30)
    cov = band.mean(axis=0)
    pk = [p + x0 for p in _peaks(cov, 0.75, int(w_range[0] * 0.5))]
    best = None
    from itertools import combinations
    if len(pk) > 14:
        pk = pk[-14:]
    for combo in combinations(range(len(pk)), n_digits + 1):
        xs = [pk[i] for i in combo]
        d = np.diff(xs)
        if d.min() < w_range[0] or d.max() > w_range[1]:
            continue
        cv = float(d.std() / max(1e-6, d.mean()))
        if cv > 0.12:
            continue
        score = (cv, -xs[-1])  # más regular y más a la derecha
        if best is None or score < best[0]:
            best = (score, xs)
    if best is None:
        return None
    xs = best[1]
    cells = [Cell(Box(float(xs[k]), float(ya), float(xs[k + 1]), float(yb)), inferred=True) for k in range(n_digits)]
    return NumericBoxes(cells, ["celda_inferida", "ubicado_por_fila_ancla"])
