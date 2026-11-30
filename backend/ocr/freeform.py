"""Lectura del formato REAL de las actas CNE 2027 (dígitos a mano libre, sin casillas).

Características del formato (acta de alcalde de Loja, 29-nov-2026):
  - 4 cuadrados negros en las esquinas de cada página (referencias de alineación);
  - filas identificadas por texto impreso a la izquierda: TOTAL DE SUFRAGANTES, VOTOS BLANCOS,
    VOTOS NULOS y cada candidatura (número de lista + nombre);
  - total en LETRAS manuscrito en el centro y en NÚMEROS a la derecha (centena, decena, unidad
    escritos a mano en posiciones fijas, sin casillas);
  - actas de varias páginas ("Página 1 de 3"); los candidatos continúan en las páginas siguientes.

Cada valor se lee dos veces: por dígitos (modelo ONNX) y por letras (OCR + conversión a número).
Si no coinciden, el campo se marca para revisión.
"""
from __future__ import annotations

import re
from typing import Optional

import cv2
import numpy as np

from .digits import DigitRecognizer, clean_mask, compose_value, ink_mask, to_mnist
from .extract import extract_ident, find_anchor, parse_page
from .numwords import words_to_int
from .template_engine import IdentField, Template
from .text import OCREngine, clean_value, merge_lines, norm_text
from .types import Box, DigitResult, NumericField, TextField, Word


# ----------------------------------------------------------------------------- alineación

def detect_fiducials(img: np.ndarray) -> Optional[np.ndarray]:
    """Busca los 4 cuadrados negros sólidos de las esquinas. Devuelve el cuadrilátero exterior o None."""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    H, W = gray.shape
    bw = (gray < 110).astype(np.uint8)
    n, _, st, _ = cv2.connectedComponentsWithStats(bw, connectivity=8)
    best: dict[str, tuple] = {}
    for x, y, w, h, a in st[1:]:
        # cuadrado sólido; se tolera que el escaneo lo haya recortado contra el borde (más ancho que alto)
        if not (0.008 * W <= w <= 0.07 * W and 0.006 * W <= h <= 0.07 * W and 0.4 <= w / max(1, h) <= 2.6
                and a >= 0.8 * w * h):
            continue
        cx, cy = x + w / 2, y + h / 2
        if cx < 0.15 * W and cy < 0.12 * H:
            k = "tl"
        elif cx > 0.85 * W and cy < 0.12 * H:
            k = "tr"
        elif cx > 0.85 * W and cy > 0.88 * H:
            k = "br"
        elif cx < 0.15 * W and cy > 0.88 * H:
            k = "bl"
        else:
            continue
        if k not in best or a > best[k][4]:
            best[k] = (x, y, w, h, a)
    # Se reconstruye la esquina EXTERIOR del cuadrado completo con su lado real (s = lado mayor), usando los
    # bordes que el escaneo no corta (los que miran al centro de la página).
    pts = {}
    if "tl" in best:
        x, y, w, h, _ = best["tl"]
        s_ = max(w, h)
        pts["tl"] = (x + w - s_, y + h - s_)
    if "tr" in best:
        x, y, w, h, _ = best["tr"]
        s_ = max(w, h)
        pts["tr"] = (x + s_, y + h - s_)
    if "br" in best:
        x, y, w, h, _ = best["br"]
        s_ = max(w, h)
        pts["br"] = (x + s_, y + s_)
    if "bl" in best:
        x, y, w, h, _ = best["bl"]
        s_ = max(w, h)
        pts["bl"] = (x + w - s_, y + s_)
    if len(pts) == 3:  # se deduce el cuarto (paralelogramo)
        miss = ({"tl", "tr", "br", "bl"} - set(pts)).pop()
        opp = {"tl": ("tr", "bl", "br"), "tr": ("tl", "br", "bl"), "br": ("tr", "bl", "tl"), "bl": ("tl", "br", "tr")}[miss]
        a_, b_, c_ = (np.array(pts[k], float) for k in opp)
        pts[miss] = tuple(a_ + b_ - c_)
    if len(pts) != 4:
        return None
    return np.array([pts["tl"], pts["tr"], pts["br"], pts["bl"]], dtype=np.float32)


# ----------------------------------------------------------------------------- filas de dígitos

def _digit_rows(gray: np.ndarray, t: Template, printed: Optional[list[Word]] = None,
                centers: Optional[list[float]] = None) -> list[dict]:
    f = t.free
    H, W = gray.shape
    x0, x1 = int(f.digits_zone_x[0] * W), int(f.digits_zone_x[1] * W)
    y0, y1 = int(f.content_y[0] * H), int(f.content_y[1] * H)
    zone = gray[y0:y1, x0:x1]
    # tinta: oscuro respecto al fondo local (tolera sombras e iluminación desigual de las fotos)
    bgz = cv2.dilate(zone, cv2.getStructuringElement(cv2.MORPH_RECT, (31, 31)))
    bw = ((cv2.subtract(bgz, zone) > 45) | (zone < 100)).astype(np.uint8)
    if f.remove_table_lines:
        # líneas de tabla (también ligeramente inclinadas en fotos): verticales más altas que un dígito,
        # horizontales más anchas que un dígito; se borran y queda solo la escritura
        kv = max(15, int(0.028 * H))
        kh = max(25, int(0.06 * W))
        ver = cv2.morphologyEx(cv2.dilate(bw, np.ones((1, 3), np.uint8)), cv2.MORPH_OPEN, np.ones((kv, 1), np.uint8))
        hor = cv2.morphologyEx(cv2.dilate(bw, np.ones((3, 1), np.uint8)), cv2.MORPH_OPEN, np.ones((1, kh), np.uint8))
        lines = cv2.dilate(cv2.bitwise_or(ver, hor), np.ones((3, 3), np.uint8))
        bw = cv2.bitwise_and(bw, 1 - lines)
        bw = cv2.morphologyEx(bw, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(bw, connectivity=8)
    comps = []
    for cid, (x, y, w, h, a) in enumerate(st[1:], start=1):
        if h < f.min_digit_height * H * 0.5 and w < 0.01 * W:
            continue  # motas
        if a < 0.000008 * H * W:
            continue
        if a > 0.8 * w * h and w > 2.5 * h:
            continue  # barra impresa negra
        cx = (x + x0 + w / 2) / W
        if min(abs(cx - c) for c in (centers or f.digit_centers_x)) > 1.4 * f.center_tolerance:
            continue  # fuera de las columnas de dígitos (p. ej. el final de un total en letras muy largo)
        comps.append({"x0": x + x0, "y0": y + y0, "x1": x + w + x0, "y1": y + h + y0, "id": cid})
    comps.sort(key=lambda c: (c["y0"] + c["y1"]) / 2)
    rows: list[dict] = []
    for c in comps:
        for r in rows:
            ov = min(r["y1"], c["y1"]) - max(r["y0"], c["y0"])
            if ov > 0.3 * min(r["y1"] - r["y0"], c["y1"] - c["y0"]):
                r["comps"].append(c)
                r["y0"], r["y1"] = min(r["y0"], c["y0"]), max(r["y1"], c["y1"])
                break
        else:
            rows.append({"y0": c["y0"], "y1": c["y1"], "comps": [c]})
    out = []
    for r in rows:
        if r["y1"] - r["y0"] < f.min_digit_height * H:
            continue  # sin trazos de altura de dígito: ruido
        r["cy"] = (r["y0"] + r["y1"]) / 2 / H
        r["_lab"], r["_off"] = lab, (x0, y0)  # trazos ya limpios (sin líneas de tabla) para leer los dígitos
        # texto IMPRESO que cruza la zona de números (p. ej. "VOTACIÓN OBTENIDA POR..."): no son votos
        if printed and any(w.box.x0 < f.digits_zone_x[0] - 0.02 and w.box.x1 > f.digit_centers_x[0] - 0.01 and
                           min(w.box.y1, r["y1"] / H) - max(w.box.y0, r["y0"] / H) > 0.3 * (r["y1"] - r["y0"]) / H
                           for w in printed):
            continue
        if len(r["comps"]) > 6:  # demasiados trazos alineados: texto, no 3 dígitos
            continue
        # texto impreso con letras DENTRO de la zona de números (p. ej. "Centena Decena Unidad", "TOTAL EN
        # NÚMEROS", marcas de agua): no es una fila de votos
        if printed and any(sum(ch.isalpha() for ch in w.text) >= 3 and
                           w.box.x0 >= f.digits_zone_x[0] - 0.01 and w.box.x0 < f.digits_zone_x[1] and
                           min(w.box.y1, r["y1"] / H) - max(w.box.y0, r["y0"] / H) > 0.25 * (r["y1"] - r["y0"]) / H
                           for w in printed):
            continue
        out.append(r)
    return out


def _adapt_centers(rows: list[dict], t: Template, W: int, init: Optional[list[float]] = None) -> list[float]:
    """Ajusta los centros de columna (centena/decena/unidad) a lo observado en la página."""
    centers = list(init or t.free.digit_centers_x)
    tol = t.free.center_tolerance
    for k in range(len(centers)):
        xs = [((c["x0"] + c["x1"]) / 2) / W for r in rows for c in r["comps"]
              if abs(((c["x0"] + c["x1"]) / 2) / W - centers[k]) < tol]
        if len(xs) >= 3:
            centers[k] = float(np.median(xs))
    return centers


def _read_row(img: np.ndarray, row: dict, centers: list[float], t: Template, digits: DigitRecognizer) -> tuple[list[DigitResult], Box, list[str]]:
    H, W = img.shape[:2]
    tol = t.free.center_tolerance
    groups: list[list[dict]] = [[] for _ in centers]
    flags = []
    for c in row["comps"]:
        cx = ((c["x0"] + c["x1"]) / 2) / W
        k = int(np.argmin([abs(cx - z) for z in centers]))
        if abs(cx - centers[k]) <= tol:
            groups[k].append(c)
        elif (c["x1"] - c["x0"]) * (c["y1"] - c["y0"]) > 0.0002 * W * H:
            flags.append("trazo_fuera_de_columna")
    results: list[DigitResult] = []
    batch, idx = [], []
    pos_names = t.numeric_format.positions
    for k, g in enumerate(groups):
        if len(g) > 1:  # fuera restos planos de líneas de tabla junto al dígito ("3_" se leería como 2)
            hmax = max(c["y1"] - c["y0"] for c in g)
            g = [c for c in g if not ((c["y1"] - c["y0"]) < 0.3 * hmax and (c["x1"] - c["x0"]) > 3 * (c["y1"] - c["y0"]))]
            groups[k] = g
        half_w = 0.03 * W
        if not g:
            bx = Box(centers[k] * W - half_w, row["y0"], centers[k] * W + half_w, row["y1"])
            results.append(DigitResult(pos_names[k], bx, "vacio", None, 1.0))
            continue
        bx = Box(min(c["x0"] for c in g), min(c["y0"] for c in g), max(c["x1"] for c in g), max(c["y1"] for c in g))
        lab, (ox, oy) = row["_lab"], row["_off"]
        # solo los trazos de ESTE dígito (sin líneas de la tabla ni trazos vecinos)
        sub = lab[int(bx.y0) - oy:int(bx.y1) - oy, int(bx.x0) - ox:int(bx.x1) - ox]
        m = (np.isin(sub, [c["id"] for c in g]).astype(np.uint8) * 255) if sub.size else None
        if m is not None:
            pad = int(0.15 * max(m.shape))
            m = cv2.copyMakeBorder(m, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0)
        mn = to_mnist(m) if m is not None else None
        if mn is None:
            results.append(DigitResult(pos_names[k], bx, "ilegible", None, 0.0))
            continue
        results.append(DigitResult(pos_names[k], bx, "digito", None, 0.0, ink_ratio=float((m > 0).mean())))
        batch.append(mn)
        idx.append(len(results) - 1)
    if batch:
        probs = digits.predict(np.stack(batch))
        for i, p in zip(idx, probs):
            order = np.argsort(-p)[:3]
            results[i].digit, results[i].conf = int(order[0]), float(p[order[0]])
            results[i].top3 = [(int(o), round(float(p[o]), 4)) for o in order]
    box = Box(min(d.box_px.x0 for d in results), row["y0"], max(d.box_px.x1 for d in results), row["y1"])
    return results, box, flags


def _read_letters(img: np.ndarray, row: dict, t: Template, ocr: Optional[OCREngine]) -> tuple[Optional[str], Optional[int]]:
    if ocr is None or t.free.letters_zone_x[1] <= t.free.letters_zone_x[0]:
        return None, None  # formato sin total en letras
    H, W = img.shape[:2]
    lx0, lx1 = t.free.letters_zone_x
    pad = 0.012 * H
    crop = img[int(max(0, row["y0"] - pad)):int(min(H, row["y1"] + pad)), int(lx0 * W):int(lx1 * W)]
    if crop.size == 0:
        return None, None
    g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
    ys, xs = np.where(g < 140)
    if xs.size < 30:
        return None, None
    g = g[max(0, ys.min() - 6):ys.max() + 7, max(0, xs.min() - 6):xs.max() + 7]
    g = cv2.copyMakeBorder(g, 10, 10, 14, 14, cv2.BORDER_CONSTANT, value=255)
    s = 48 / g.shape[0]
    g = cv2.resize(g, (max(16, int(g.shape[1] * s)), 48), interpolation=cv2.INTER_AREA)
    try:
        txt, _ = ocr.read_line(cv2.cvtColor(g, cv2.COLOR_GRAY2BGR))
    except Exception:  # noqa: BLE001
        return None, None
    return txt, words_to_int(txt)


def _letters_vs_digits(txt: Optional[str], letters_val: Optional[int], val: Optional[int]) -> tuple[Optional[int], Optional[bool]]:
    """Las letras manuscritas se leen con errores ("Cen0"): si alguna interpretación plausible coincide con
    los dígitos, hay consenso. Si ninguna coincide, hay discrepancia."""
    if txt is None:
        return letters_val, None
    from .numwords import words_to_candidates
    cands = words_to_candidates(txt)
    if letters_val is not None:
        cands.add(letters_val)
    if val is not None and val in cands:
        return val, True
    if val is not None and letters_val is not None:
        return letters_val, False  # las letras se entienden y dicen otro número
    return letters_val, None  # letras ilegibles: no se usan para alertar


# ----------------------------------------------------------------------------- etiquetas de filas

def _label_entries(words: list[Word], t: Template, y_from: float, y_to: float) -> list[dict]:
    """Agrupa las líneas impresas de la zona de etiquetas en entradas (una por fila del acta)."""
    f = t.free
    zw = [w for w in words if f.label_zone_x[0] - 0.02 <= w.box.cx <= f.label_zone_x[1] and y_from <= w.box.cy <= y_to]
    if zw:  # sin textos verticales o muy altos (marcas de agua como "Tu voto, tu decisión")
        mh = float(np.median([w.box.h for w in zw]))
        zw = [w for w in zw if w.box.h <= 2.2 * mh and w.box.w >= 0.6 * w.box.h]
    zw.sort(key=lambda w: w.box.cy)
    entries: list[dict] = []
    single_line = f.entry_gap < 0.01  # tabla densa: cada fila es UNA línea impresa
    for w in zw:
        if single_line:
            if entries and abs(w.box.cy - entries[-1]["cy0"]) < 0.007:
                e = entries[-1]
                e["words"].append(w)
                e["y0"], e["y1"] = min(e["y0"], w.box.y0), max(e["y1"], w.box.y1)
            else:
                entries.append({"y0": w.box.y0, "y1": w.box.y1, "words": [w], "cy0": w.box.cy})
            continue
        if entries and w.box.y0 - entries[-1]["y1"] < f.entry_gap:
            e = entries[-1]
            e["words"].append(w)
            e["y1"] = max(e["y1"], w.box.y1)
        else:
            entries.append({"y0": w.box.y0, "y1": w.box.y1, "words": [w]})
    ign = [norm_text(x) for x in f.ignore_label_texts]
    entries = [e for e in entries if not any(i and i in norm_text(" ".join(w.text for w in e["words"])) for i in ign)]
    pat = re.compile(f.list_number_regex)
    for e in entries:
        e["words"].sort(key=lambda w: (round(w.box.cy, 2), w.box.x0))
        nums = [w.text.strip() for w in e["words"] if pat.match(w.text.strip())]
        names = [w.text for w in e["words"] if not pat.match(w.text.strip())]
        e["lista"] = " ".join(nums) or None
        e["nombre"] = clean_value(" ".join(names)) or None
        e["cy"] = (e["y0"] + e["y1"]) / 2
    # sin número de lista ni nombre legible: no es una fila de candidatura (restos, sellos, marcas)
    return [e for e in entries if e["lista"] or sum(ch.isalpha() for ch in (e["nombre"] or "")) >= 4]


def candidate_key(nombre: Optional[str], lista: Optional[str]) -> str:
    """Clave estable de una candidatura: su nombre impreso normalizado (igual en todas las actas del
    cantón). Si el nombre no se leyó, el número de lista."""
    n = re.sub(r"\d+", "", norm_text(nombre or ""))  # sin números de lista pegados por el OCR
    if len(n) >= 6:
        return n[:40]
    return norm_text(lista or "") or "SIN_ETIQUETA"


# ----------------------------------------------------------------------------- extracción

def extract_free(t: Template, img: np.ndarray, words: list[Word], digits: DigitRecognizer,
                 ocr: Optional[OCREngine]) -> dict:
    H, W = img.shape[:2]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    lines = merge_lines(words)
    search = words + [l for l in lines if l.text not in {w.text for w in words}]
    res: dict = {"template_id": t.id, "template_version": t.version, "dignidad": t.dignidad, "ident": {},
                 "numeric": [], "issues": [], "layout": "free"}

    all_anchors = [a for f in t.identification for a in f.anchors]
    for spec in t.identification:
        tf = extract_ident(search, spec, [a for a in all_anchors if a not in spec.anchors], words)
        res["ident"][spec.key] = tf
    jt = res["ident"].get("junta")
    if jt is not None:  # el género suele estar en otra palabra de la misma línea
        roi = Box.from_list(next(f.roi for f in t.identification if f.key == "junta"))
        gen = next((w.text for w in words if roi.contains_pt(w.box.cx, w.box.cy) and
                    re.search(r"MASCUL|FEMEN", norm_text(w.text))), None)
        if gen and (not jt.value or not re.search(r"MASCUL|FEMEN", norm_text(jt.value))):
            jt.value = clean_value(f"{jt.value or ''} {gen}")
    for spec in t.identification:
        if spec.required and res["ident"][spec.key].value is None:
            res["issues"].append({"code": "identificacion_incompleta", "field": spec.key, "severity": "warning"})
    page_num = page_tot = None
    if t.page_number:
        anc = find_anchor(search, t.page_number.anchors, Box.from_list(t.page_number.roi))
        page_num, page_tot, fl = parse_page(anc.text if anc is not None else None)
        res["page"] = {"text": anc.text if anc is not None else None, "page": page_num, "total": page_tot, "flags": fl}
    if t.acta_code:
        tf = extract_ident(search, t.acta_code, [], words)
        m = re.search(r"\d{4,}", (tf.value or "") + " " + " ".join(w.text for w in search if "ACTA" in norm_text(w.text)))
        res["acta_code"] = m.group(0) if m else None
        res["acta_codes"] = [tf] if m else []

    # centros de columna desde los encabezados impresos ("Centena", "Decena", "Unidad") si existen
    init_centers = None
    if t.free.column_header_anchors:
        cs = []
        for a in t.free.column_header_anchors:
            ws_ = [w for w in words if norm_text(a) in norm_text(w.text) and w.box.cx > t.free.digits_zone_x[0] - 0.05]
            if ws_:
                cs.append(float(np.median([w.box.cx for w in ws_])))
        if len(cs) == len(t.free.digit_centers_x) and all(b > a for a, b in zip(cs, cs[1:])):
            init_centers = cs
    rows = _digit_rows(gray, t, words, init_centers)
    # fin de la zona de votos: firmas / "Quienes suscribimos" / observaciones
    y_end = t.free.content_y[1]
    for a in t.free.content_end_anchors:
        anc = find_anchor(search, [a], None)
        if anc is not None:  # si aparece arriba (página de firmas), la página no tiene votos
            y_end = min(y_end, anc.box.y0)
    rows = [r for r in rows if r["cy"] < y_end]
    centers = _adapt_centers(rows, t, W, init_centers)

    # entradas fijas (total, blancos, nulos) y candidaturas
    fixed = []
    for spec in t.common_fields + [s for g in t.groups for s in g.summary]:
        anc = find_anchor(search, spec.anchors, Box.from_list(spec.roi))
        if anc is not None:
            grp = next((g.code for g in t.groups if spec in g.summary), None)
            fixed.append({"key": spec.key if grp is None else f"{grp}.{spec.kind}", "kind": spec.kind, "group": grp,
                          "anchor": anc})
    start_anc = find_anchor(search, t.free.candidates_start_anchors, None) if t.free.candidates_start_anchors else None
    y_from = start_anc.box.y1 if start_anc is not None else t.free.content_y[0]
    if start_anc is None and fixed:  # página 1 sin encabezado leído: candidatos bajo el último campo fijo
        y_from = max(f["anchor"].box.y1 for f in fixed) + 0.04
    entries = _label_entries(words, t, y_from, y_end)
    fixed_entries = []
    for fx in fixed:
        a = fx["anchor"]
        block = [w for w in words if t.free.label_zone_x[0] - 0.02 <= w.box.cx <= t.free.label_zone_x[1]
                 and a.box.y0 - 0.002 <= w.box.y0 <= a.box.y0 + t.free.label_block_h]
        y1 = max([w.box.y1 for w in block] + [a.box.y1])
        fixed_entries.append({**fx, "cy": (a.box.y0 + y1) / 2})

    targets = [{"type": "fixed", **f} for f in fixed_entries] + [{"type": "cand", **e} for e in entries]
    pairs = sorted(((abs(r["cy"] - tg["cy"]), ri, ti) for ri, r in enumerate(rows) for ti, tg in enumerate(targets)))
    used_r, used_t, assign = set(), set(), {}
    for d, ri, ti in pairs:
        if d > t.free.row_match_max_dist or ri in used_r or ti in used_t:
            continue
        used_r.add(ri)
        used_t.add(ti)
        assign[ti] = ri
    for ri, r in enumerate(rows):
        if ri not in used_r:
            res["issues"].append({"code": "numeros_sin_etiqueta", "severity": "warning", "y": round(r["cy"], 3)})

    numeric: list[NumericField] = []
    group = t.groups[0].code if t.groups else "UNICO"
    seen = set()
    for ti, tg in enumerate(targets):
        ri = assign.get(ti)
        if tg["type"] == "fixed":
            key, kind, grp, label, lsrc, name = tg["key"], tg["kind"], tg["group"], None, "ancla", None
        else:
            lab = candidate_key(tg.get("nombre"), tg.get("lista"))
            key, kind, grp, label, lsrc = f"{group}.cand.{lab}", "candidato", group, lab, "nombre_impreso"
            name = " · ".join(x for x in (tg.get("lista"), tg.get("nombre")) if x)
        if ri is None:
            if tg["type"] == "cand":
                res["issues"].append({"code": "candidatura_sin_numeros", "severity": "warning", "candidato": name})
            continue
        row = rows[ri]
        dres, box, rflags = _read_row(img, row, centers, t, digits)
        raw, val, sug, conf, flags = compose_value(dres, t.numeric_format.weights)
        flags = rflags + flags
        if any(d.state == "digito" and d.conf < 0.90 for d in dres):
            flags.append("baja_confianza")
        letters_txt, letters_val = _read_letters(img, row, t, ocr)
        nf = NumericField(key=key, kind=kind, group=grp, label=label, label_source=lsrc, box_px=box,
                          box_norm=box.scale(1 / W, 1 / H), digits=dres, raw=raw, value=val, suggested_value=sug,
                          conf=conf, region_text=None if letters_val is None else str(letters_val),
                          method="digitos_y_letras", flags=flags, candidate_name=name)
        nf.region_conf = None
        if letters_txt is not None:
            nf.flags.append(f"letras:{letters_txt[:20]}")
        letters_val, nf.consensus = _letters_vs_digits(letters_txt, letters_val, val)
        nf.region_text = None if letters_val is None else str(letters_val)
        if nf.consensus is False:
            nf.flags.append("discrepancia_letras_numeros")
        if letters_val is not None and val is None:
            nf.suggested_value = letters_val  # el revisor ve la lectura en letras como sugerencia
        if key in seen:
            nf.flags.append("etiqueta_duplicada")
        seen.add(key)
        numeric.append(nf)

    # falta un campo fijo solo si su etiqueta impresa está en la página (si no, es página de continuación)
    found = {n.key for n in numeric}
    labels_here = {f["key"] for f in fixed}
    for fx in t.common_fields:
        if fx.key in labels_here and fx.key not in found:
            res["issues"].append({"code": "campo_no_encontrado", "field": fx.key, "severity": "error"})
    res["numeric"] = numeric
    res["groups"] = {group: {"candidatos_detectados": sum(1 for n in numeric if n.kind == "candidato"),
                             "encabezado": start_anc.text if start_anc is not None else None}}
    res["digit_centers"] = [round(c, 4) for c in centers]
    return res
