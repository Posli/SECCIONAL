"""Extracción guiada por plantilla: identificación, asignación semántica de casillas y lectura.

Combina anclas de texto + tablas detectadas dinámicamente + regiones de referencia.
Cada asignación registra el método usado ("ancla", "region", "ocr", "ordinal") para trazabilidad.
"""
from __future__ import annotations

import re
import string
from typing import Optional

import numpy as np

import cv2

from .digits import DigitRecognizer, clean_mask, compose_value, ink_mask, normalize_region_text
from .tables import NumericBoxes, cluster_columns
from .template_engine import AnchoredNumeric, Group, IdentField, Template
from .text import OCREngine, clean_value, find_anchor, merge_lines, norm_text
from .types import Box, NumericField, TextField, Word


# ----------------------------------------------------------------------------- identificación

def _line_words(words: list[Word], ref: Box, tol: float = 0.6) -> list[Word]:
    out = []
    for w in words:
        ov = w.box.y_overlap(ref)
        if ov >= tol * min(w.box.h, ref.h):
            out.append(w)
    return sorted(out, key=lambda w: w.box.x0)


def extract_ident(words: list[Word], spec: IdentField, other_anchors: list[str],
                  value_source: Optional[list[Word]] = None) -> TextField:
    """words: palabras + líneas (para encontrar la etiqueta); value_source: palabras individuales
    (para tomar el valor sin duplicados)."""
    roi = Box.from_list(spec.roi)
    in_roi_all = [w for w in words if roi.contains_pt(w.box.cx, w.box.cy)]
    anchor = find_anchor(in_roi_all, spec.anchors)
    in_roi = [w for w in (value_source if value_source is not None else words)
              if roi.contains_pt(w.box.cx, w.box.cy) and not (anchor is not None and w.box.x1 <= anchor.box.x1 + 1e-4
                                                              and w.box.y_overlap(anchor.box) > 0.5 * min(w.box.h, anchor.box.h)
                                                              and w.box.x0 >= anchor.box.x0 - 1e-4)]
    if anchor is None:
        return TextField(spec.key, None, None, 0.0, None, "", ["ancla_no_encontrada"])
    na = norm_text(anchor.text)
    value_words: list[Word] = []
    # caso OCR: etiqueta y valor en el mismo token ("PARROQUIA:IÑAQUITO")
    for a in spec.anchors:
        nanc = norm_text(a)
        if na.startswith(nanc) and len(na) > len(nanc) + 1:
            txt = anchor.text
            # cortar por ':' si existe; si no, por longitud aproximada
            rest = txt.split(":", 1)[1] if ":" in txt else txt[len(a):]
            if rest.strip():
                value_words.append(Word(rest.strip(), anchor.box, anchor.conf, anchor.source))
            break
    if not value_words:
        if spec.direction == "right":
            cands = [w for w in _line_words(in_roi, anchor.box) if w.box.x0 >= anchor.box.x1 - 0.005
                     and w is not anchor]
            last_x = anchor.box.x1
            for w in cands:
                nw = norm_text(w.text)
                if any(nw.startswith(norm_text(o)) for o in other_anchors if len(norm_text(o)) >= 3):
                    break
                # primer valor: hasta max_gap de la etiqueta; siguientes palabras: separación de palabra
                if w.box.x0 - last_x > (spec.max_gap if not value_words else 0.05):
                    break
                value_words.append(w)
                last_x = w.box.x1
        else:
            below = [w for w in in_roi if w.box.y0 >= anchor.box.y1 - 0.002 and w.box.y0 - anchor.box.y1 < spec.max_gap
                     and w.box.x_overlap(anchor.box) > 0]
            below.sort(key=lambda w: w.box.y0)
            if below:
                first = below[0]
                value_words = _line_words(below, first.box)
    if not value_words:
        return TextField(spec.key, None, None, 0.0, anchor.box, anchor.source, ["valor_no_encontrado"])
    value = clean_value(" ".join(w.text for w in value_words))
    box = Box(min(w.box.x0 for w in value_words), min(w.box.y0 for w in value_words),
              max(w.box.x1 for w in value_words), max(w.box.y1 for w in value_words))
    flags = []
    if spec.pattern and not re.search(spec.pattern, value, flags=re.IGNORECASE):
        flags.append("formato_inesperado")
    return TextField(spec.key, value, norm_text(value), min(w.conf for w in value_words), box,
                     value_words[0].source, flags)


def parse_junta(value: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    if not value:
        return None, None
    m = re.search(r"(\d{1,4})", value)
    num = m.group(1).zfill(3) if m else None
    nv = norm_text(value)
    gen = None
    if "FEMENIN" in nv or nv.endswith("F"):
        gen = "F"
    elif "MASCULIN" in nv or nv.endswith("M"):
        gen = "M"
    elif "MIXT" in nv:
        gen = "X"
    return num, gen


def parse_page(value: Optional[str]) -> tuple[Optional[int], Optional[int], list[str]]:
    if not value:
        return None, None, ["paginacion_no_encontrada"]
    m = re.search(r"P[AÁ]GINA\s*(\w+)\s*DE\s*(\w+)", value.upper())
    if not m:
        m = re.search(r"(\w+)\s*DE\s*(\w+)", value.upper())
    if not m:
        return None, None, ["paginacion_no_encontrada"]
    a, b = m.group(1), m.group(2)
    if a.isdigit() and b.isdigit():
        return int(a), int(b), []
    return None, None, ["paginacion_no_numerica"]


# ----------------------------------------------------------------------------- asignación

def _assign_anchored(spec: AnchoredNumeric, fields: list[NumericBoxes], used: set[int], words: list[Word],
                     W: int, H: int, x_limits: Optional[tuple[float, float]] = None) -> tuple[Optional[int], str, list[str]]:
    roi = Box.from_list(spec.roi)
    flags: list[str] = []
    anchor = find_anchor(words, spec.anchors, roi)
    cand = []
    for i, f in enumerate(fields):
        if i in used:
            continue
        b = f.box.scale(1 / W, 1 / H)
        if x_limits and not (x_limits[0] <= b.cx <= x_limits[1]):
            continue
        cand.append((i, b))
    if anchor is not None:
        best = None
        for i, b in cand:
            if b.x0 < anchor.box.x0:
                continue
            dy = abs(b.cy - anchor.box.cy)
            if dy > 0.75 * b.h:
                continue
            score = dy + 0.1 * abs(b.x0 - anchor.box.x1)
            if best is None or score < best[0]:
                best = (score, i)
        if best is not None:
            return best[1], "ancla", flags
        flags.append("ancla_sin_casillas")
    inside = [i for i, b in cand if roi.contains_pt(b.cx, b.cy)]
    if len(inside) == 1:
        return inside[0], "region", flags + (["ancla_no_encontrada"] if anchor is None else [])
    if len(inside) > 1:
        flags.append("region_ambigua")
        i = min(inside, key=lambda k: abs(fields[k].box.cy / H - roi.cy))
        return i, "region", flags
    return None, "", flags + ["campo_no_encontrado"]


def _row_fallback(template: Template, img: np.ndarray, spec: AnchoredNumeric, words: list[Word]) -> Optional[NumericBoxes]:
    from .tables import fields_from_row_band

    H, W = img.shape[:2]
    roi = Box.from_list(spec.roi)
    anchor = find_anchor(words, spec.anchors, roi)
    if anchor is None:
        return None
    fmt = template.numeric_format
    return fields_from_row_band(img, anchor.box.cy * H, (anchor.box.x1 * W, roi.x1 * W), fmt.digits,
                                (fmt.cell_w[0] * W, fmt.cell_w[1] * W), (fmt.cell_h[0] * H, fmt.cell_h[1] * H))


def _label_sequence(group: Group, i: int) -> str:
    seq = group.candidates.label_sequence
    if seq == "letters":
        letters = string.ascii_uppercase
        return letters[i] if i < 26 else letters[i // 26 - 1] + letters[i % 26]
    if seq == "prefixed_numbers":
        return f"{group.candidates.label_prefix}{i + 1}"
    return str(i + 1)


def _row_label(words: list[Word], row: Box, x_range: tuple[float, float], regex: str) -> Optional[Word]:
    pat = re.compile(regex)
    for w in _line_words(words, row, 0.4):
        if not (x_range[0] - 0.01 <= w.box.cx <= x_range[1]):
            continue
        t = re.sub(r"[^A-Z0-9]", "", norm_text(w.text))
        if pat.match(t):
            return Word(t, w.box, w.conf, w.source)
    return None


def _row_name(words: list[Word], row: Box, x_range: tuple[float, float], label: Optional[Word]) -> Optional[str]:
    ws = [w for w in _line_words(words, row, 0.4) if x_range[0] <= w.box.cx <= x_range[1] and
          (label is None or w.box.x0 > label.box.x1 - 0.002)]
    txt = clean_value(" ".join(w.text for w in ws))
    return txt or None


# ----------------------------------------------------------------------------- lectura de campos

def region_ink_image(img: np.ndarray, nb: NumericBoxes, height: int = 48) -> np.ndarray:
    """Imagen de la región numérica completa con solo la tinta (sin líneas de la tabla),
    para el método de reconocimiento por región."""
    parts = []
    for c in nb.cells:
        b = c.box
        dx, dy = 0.07 * b.w, 0.07 * b.h
        crop = img[int(b.y0 + dy):int(b.y1 - dy), int(b.x0 + dx):int(b.x1 - dx)]
        parts.append(clean_mask(ink_mask(crop)) if crop.size else np.zeros((10, 10), np.uint8))
    h = max(p.shape[0] for p in parts)
    parts = [cv2.copyMakeBorder(p, 0, h - p.shape[0], 0, 0, cv2.BORDER_CONSTANT, value=0) for p in parts]
    strip = 255 - np.hstack(parts)
    strip = cv2.copyMakeBorder(strip, 8, 8, 12, 12, cv2.BORDER_CONSTANT, value=255)
    s = height / strip.shape[0]
    strip = cv2.resize(strip, (max(8, int(strip.shape[1] * s)), height), interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(strip, cv2.COLOR_GRAY2BGR)


class FieldReader:
    def __init__(self, template: Template, digits: DigitRecognizer, ocr: Optional[OCREngine]):
        self.t = template
        self.digits = digits
        self.ocr = ocr

    def read(self, img: np.ndarray, nb: NumericBoxes, key: str, kind: str, group: Optional[str],
             label: Optional[str], label_source: str) -> NumericField:
        H, W = img.shape[:2]
        fmt = self.t.numeric_format
        dres, _ = self.digits.read_cells(img, [c.box for c in nb.cells], fmt.positions, fmt.min_ink_ratio,
                                         fmt.doubtful_ink_ratio)
        raw, val, sug, conf, flags = compose_value(dres, fmt.weights)
        flags = list(nb.flags) + flags
        nf = NumericField(key=key, kind=kind, group=group, label=label, label_source=label_source, box_px=nb.box,
                          box_norm=nb.box.scale(1 / W, 1 / H), digits=dres, raw=raw, value=val, suggested_value=sug,
                          conf=conf, flags=flags)
        if any(d.state == "digito" and d.conf < 0.90 for d in dres):
            nf.flags.append("baja_confianza")
        # método alternativo: reconocimiento de la región numérica completa
        if self.ocr is not None and "campo_vacio" not in flags:
            try:
                txt, c = self.ocr.read_line(region_ink_image(img, nb))
                nf.region_text = normalize_region_text(txt, fmt.digits)
                nf.region_conf = round(float(c), 4)
            except Exception:  # noqa: BLE001
                nf.region_text = None
            if nf.region_text is not None and "?" not in raw and "_" not in raw:
                nf.consensus = nf.region_text.zfill(fmt.digits) == raw
                if not nf.consensus:
                    nf.flags.append("discrepancia_metodos")
        return nf


# ----------------------------------------------------------------------------- extracción completa

def extract(template: Template, img: np.ndarray, words: list[Word], fields: list[NumericBoxes],
            reader: FieldReader) -> dict:
    H, W = img.shape[:2]
    lines = merge_lines(words)
    search_words = words + [l for l in lines if l.text not in {w.text for w in words}]
    result: dict = {"template_id": template.id, "template_version": template.version,
                    "dignidad": template.dignidad, "ident": {}, "numeric": [], "issues": []}

    # identificación
    all_anchors = [a for f in template.identification for a in f.anchors]
    for spec in template.identification:
        tf = extract_ident(search_words, spec, [a for a in all_anchors if a not in spec.anchors], words)
        if spec.required and tf.value is None:
            result["issues"].append({"code": "identificacion_incompleta", "field": spec.key, "severity": "warning"})
        result["ident"][spec.key] = tf
    if template.page_number:
        tf = extract_ident(search_words, template.page_number, [], words)
        anc = find_anchor(search_words, template.page_number.anchors, Box.from_list(template.page_number.roi))
        text = anc.text if anc is not None else None
        if tf.value and anc is not None and tf.value not in anc.text:
            text = f"{anc.text} {tf.value}"
        p, tot, fl = parse_page(text)
        result["page"] = {"text": text, "page": p, "total": tot, "flags": fl}
    if template.acta_code:
        codes = []
        spec = template.acta_code
        roi = Box.from_list(spec.roi)
        for w in search_words:
            if any(norm_text(a) in norm_text(w.text) for a in spec.anchors) and roi.contains_pt(w.box.cx, w.box.cy):
                sub = IdentField(key=spec.key, anchors=spec.anchors, roi=[w.box.x0 - 0.05, w.box.y0 - 0.005,
                                                                           w.box.x1 + 0.05, w.box.y1 + spec.max_gap],
                                 direction="below", max_gap=spec.max_gap, pattern=spec.pattern)
                tf = extract_ident(search_words, sub, [], words)
                if tf.value and (not spec.pattern or re.search(spec.pattern, tf.value)):
                    codes.append(tf)
        uniq = sorted({c.value for c in codes})
        result["acta_codes"] = codes
        result["acta_code"] = uniq[0] if len(uniq) == 1 else (None if not uniq else uniq[0])
        if len(uniq) > 1:
            result["issues"].append({"code": "codigos_acta_distintos", "severity": "warning", "values": uniq})

    used: set[int] = set()
    numeric: list[NumericField] = []

    # campos comunes (total de sufragantes)
    for spec in template.common_fields:
        idx, method, fl = _assign_anchored(spec, fields, used, search_words, W, H)
        if idx is None:
            nb = _row_fallback(template, img, spec, search_words)
            if nb is not None:
                fields.append(nb)
                idx, method, fl = len(fields) - 1, "fila_ancla", ["ubicado_por_fila_ancla"]
        if idx is None:
            result["issues"].append({"code": "campo_no_encontrado", "field": spec.key, "severity": "error"})
            continue
        used.add(idx)
        nf = reader.read(img, fields[idx], spec.key, spec.kind, None, None, method)
        nf.flags += fl
        numeric.append(nf)

    # grupos: asignar columnas detectadas dinámicamente a cada grupo
    rest = [i for i in range(len(fields)) if i not in used]
    cols = cluster_columns([fields[i].cells for i in rest], min_gap_px=0.06 * W)
    col_groups: dict[str, list[int]] = {g.code: [] for g in template.groups}
    for col in cols:
        idxs = [rest[k] for k in col]
        cx = float(np.mean([fields[i].box.cx for i in idxs])) / W
        best = None
        for g in template.groups:
            r = Box.from_list(g.column_roi)
            d = 0.0 if r.x0 <= cx <= r.x1 else min(abs(cx - r.x0), abs(cx - r.x1))
            if best is None or d < best[0]:
                best = (d, g.code)
        if best is not None and best[0] < 0.08:
            col_groups[best[1]].extend(idxs)
        else:
            result["issues"].append({"code": "columna_sin_grupo", "severity": "warning", "x": round(cx, 3)})

    for g in template.groups:
        gidx = sorted(col_groups[g.code], key=lambda i: fields[i].box.y0)
        gused: set[int] = set(used)
        if gidx:
            xr = (min(fields[i].box.x0 for i in gidx) / W - 0.02, max(fields[i].box.x1 for i in gidx) / W + 0.02)
        else:
            r = Box.from_list(g.column_roi)
            xr = (r.x0, r.x1)
        sub_fields = {i: fields[i] for i in gidx}
        for spec in g.summary:
            local = [fields[i] if i in sub_fields else None for i in range(len(fields))]
            idx, method, fl = _assign_anchored(spec, [f if f is not None else _EMPTY for f in local],
                                               gused | {i for i in range(len(fields)) if i not in sub_fields},
                                               search_words, W, H)
            if idx is None:
                result["issues"].append({"code": "campo_no_encontrado", "field": f"{g.code}.{spec.kind}",
                                         "severity": "error"})
                continue
            gused.add(idx)
            nf = reader.read(img, fields[idx], f"{g.code}.{spec.kind}", spec.kind, g.code, None, method)
            nf.flags += fl
            numeric.append(nf)
        # filas de candidatos (cantidad dinámica)
        col_r = Box.from_list(g.column_roi)
        header = find_anchor(search_words, g.candidates.header_anchors or g.header_anchors,
                             Box(min(col_r.x0, xr[0]) - 0.02, col_r.y0, max(col_r.x1, xr[1]) + 0.02, col_r.y1)) if (
            g.candidates.header_anchors or g.header_anchors) else None
        y_start = header.box.y1 if header is not None else max(
            [fields[i].box.y1 / H for i in gused if i in sub_fields] or [col_r.y0])
        cand_idx = [i for i in gidx if i not in gused and fields[i].box.cy / H > y_start]
        if header is None and g.candidates.header_anchors:
            result["issues"].append({"code": "encabezado_grupo_no_encontrado", "group": g.code, "severity": "warning"})
        labels: list[Optional[Word]] = []
        for i in cand_idx:
            rb = fields[i].box.scale(1 / W, 1 / H)
            lab_x = (xr[0] - (col_r.x1 - col_r.x0), rb.x0)
            labels.append(_row_label(search_words, rb, (max(col_r.x0 - 0.02, lab_x[0]), rb.x0), g.candidates.label_regex))
        # completar etiquetas faltantes por secuencia/ordinal
        resolved: list[tuple[str, str]] = []
        for k, i in enumerate(cand_idx):
            if labels[k] is not None:
                resolved.append((labels[k].text, "ocr"))
                continue
            prev = next(((resolved[j][0], k - j) for j in range(k - 1, -1, -1) if resolved[j][1] == "ocr"), None)
            if prev is not None:
                pos = _sequence_index(g, prev[0])
                lab = _label_sequence(g, pos + prev[1]) if pos is not None else _label_sequence(g, k)
                resolved.append((lab, "secuencia"))
            else:
                resolved.append((_label_sequence(g, k), "ordinal"))
        seen = set()
        names = [_row_name(words, fields[i].box.scale(1 / W, 1 / H), (col_r.x0 - 0.02, fields[i].box.x0 / W), labels[k])
                 for k, i in enumerate(cand_idx)]
        by_name = False
        if g.candidates.key_by == "auto" and names:
            from .freeform import candidate_key
            keys = [candidate_key(n, None) if n else None for n in names]
            by_name = all(k and k != "SIN_ETIQUETA" and "APELLIDOSYNOMBRES" not in k for k in keys) and len(set(keys)) == len(keys)
        for k, i in enumerate(cand_idx):
            lab, src = resolved[k]
            rb = fields[i].box.scale(1 / W, 1 / H)
            if by_name:
                lista = labels[k].text if labels[k] is not None else None
                lab, src = keys[k], "nombre_impreso"
            nf = reader.read(img, fields[i], f"{g.code}.cand.{lab}", "candidato", g.code, lab, src)
            nf.candidate_name = names[k] if not by_name else " · ".join(x for x in (lista, names[k]) if x)
            if lab in seen:
                nf.flags.append("etiqueta_duplicada")
            seen.add(lab)
            if src != "ocr":
                nf.flags.append("etiqueta_no_verificada")
            numeric.append(nf)
        if len(cand_idx) < g.min_candidates:
            result["issues"].append({"code": "candidatos_insuficientes", "group": g.code, "severity": "error",
                                     "found": len(cand_idx), "min": g.min_candidates})
        result.setdefault("groups", {})[g.code] = {"candidatos_detectados": len(cand_idx),
                                                   "encabezado": header.text if header is not None else None}
    result["numeric"] = numeric
    return result


def _sequence_index(g: Group, label: str) -> Optional[int]:
    seq = g.candidates.label_sequence
    if seq == "letters":
        if len(label) == 1 and label.isalpha():
            return ord(label) - 65
        if len(label) == 2 and label.isalpha():
            return (ord(label[0]) - 64) * 26 + ord(label[1]) - 65
        return None
    m = re.search(r"(\d+)$", label)
    return int(m.group(1)) - 1 if m else None


class _Empty:
    box = Box(-10, -10, -9, -9)
    cells: list = []
    flags: list = []


_EMPTY = _Empty()
