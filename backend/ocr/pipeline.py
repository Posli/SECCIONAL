"""Pipeline documental completo (etapas 1-13; la revisión humana y la consolidación
se realizan en la aplicación web).

 1 carga  2 renderizado  3 detección de múltiples actas  4 separación  5 orientación
 6 perspectiva/inclinación  7 normalización  8 identificación de plantilla
 9 filas/columnas/casillas  10 regiones de interés  11 texto impreso
 12 dígitos manuscritos  13 validación
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import cv2
import numpy as np

from .diagnostics import acta_overlay, page_overlay
from .digits import DigitRecognizer
from .extract import FieldReader, extract, parse_junta
from .align import align_by_text
from .freeform import detect_fiducials, extract_free
from .geometry import detect_acta_quads, find_quad_in_crop, map_points, normalize_acta, order_quad
from .loader import file_sha256, imwrite_unicode, load_pages, render_pdf_clip
from .tables import cluster_columns, detect_numeric_fields
from .template_engine import Template, TemplateRegistry
from .text import OCREngine, get_ocr_engine, norm_text, words_from_ocr
from .types import Box, Word, to_jsonable
from .validation import evaluate, summarize

log = logging.getLogger(__name__)
# Las imágenes de trabajo se guardan en JPG (≈8 veces menos espacio que PNG). El documento subido
# por el usuario se conserva sin modificar en data/originales.
JPG_WORK = [cv2.IMWRITE_JPEG_QUALITY, 92]
JPG_DIAG = [cv2.IMWRITE_JPEG_QUALITY, 80]


def _fuzzy_contains(text: str, kw: str, min_ratio: float = 0.86) -> bool:
    """¿Aparece kw dentro de text tolerando errores de OCR? (p. ej. 'ALCALDESAIALCALDE')."""
    import difflib
    if not kw or len(text) < len(kw) - 2:
        return False
    n = len(kw)
    for i in range(0, max(1, len(text) - n + 2)):
        for L in (n - 1, n, n + 1):
            if difflib.SequenceMatcher(None, text[i:i + L], kw).ratio() >= min_ratio:
                return True
    return False


@dataclass
class PipelineConfig:
    templates_dir: Path
    digit_model: Path
    ocr_engine: str = "auto"  # auto | paddleocr | rapidocr | none
    ocr_model_dir: Optional[Path] = None
    detect_dpi: float = 200
    work_width_px: int = 1900  # ancho de renderizado del acta antes de normalizar
    region_method: bool = True  # leer también la región numérica completa (comparación de métodos)
    use_pdf_text_layer: bool = True
    incluir_inactivas: bool = False  # pruebas con el documento de referencia
    # actas de estas dignidades se reconocen por su título y se IGNORAN (no se suman ni se revisan)
    ignorar_dignidades: tuple = ("CONSEJERAS", "CONSEJEROS", "PREFECT", "VICEPREFECT", "VOCAL", "JUNTA PARROQUIAL", "REPRESENTANT",
                                 "ASAMBLEIST", "PARLAMENT")


@dataclass
class ActaResult:
    data: dict
    images: dict[str, str] = field(default_factory=dict)


class Pipeline:
    def __init__(self, cfg: PipelineConfig):
        self.cfg = cfg
        self.registry = TemplateRegistry(cfg.templates_dir)
        self.digits = DigitRecognizer(cfg.digit_model)
        self._ocr: Optional[OCREngine] = None
        self._ocr_loaded = False

    @property
    def ocr(self) -> Optional[OCREngine]:
        if not self._ocr_loaded:
            self._ocr = get_ocr_engine(self.cfg.ocr_engine, str(self.cfg.ocr_model_dir) if self.cfg.ocr_model_dir else None)
            self._ocr_loaded = True
        return self._ocr

    def templates(self):
        return self.registry.all() if self.cfg.incluir_inactivas else self.registry.active()

    # ------------------------------------------------------------------ clasificación
    def classify(self, words: list[Word], n_columns: int, visual: dict[str, float]) -> list[dict]:
        ranking = []
        for t in self.templates():
            roi = Box.from_list(t.classifier_roi)
            title = " ".join(w.text for w in words if roi.contains_pt(w.box.cx, w.box.cy))
            nt = norm_text(title)
            kw = 1.0 if any(norm_text(k) in nt or _fuzzy_contains(nt, norm_text(k)) for k in t.classifier_keywords) else 0.0
            excl = any(norm_text(k) in nt for k in t.exclusion_keywords if norm_text(k))
            exp_cols = t.structure_signature.get("numeric_columns")
            struct = 1.0 if exp_cols is None else max(0.0, 1.0 - abs(n_columns - exp_cols) / max(1, exp_cols))
            vis = max([v for k, v in visual.items() if k.startswith(t.id + "@")] or [0.0])
            if words:
                score = 0.6 * kw + 0.25 * struct + 0.15 * vis
            else:  # sin texto: solo estructura y elementos visuales
                score = 0.7 * struct + 0.3 * vis
            if excl:
                score *= 0.3
            ranking.append({"template_id": t.id, "score": round(score, 4), "keyword": kw, "structure": round(struct, 3),
                            "visual": round(vis, 3), "excluded": excl, "title_text": title[:120]})
        ranking.sort(key=lambda r: -r["score"])
        return ranking

    # ------------------------------------------------------------------ proceso
    def process_file(self, path: Path, out_dir: Path, progress: Optional[Callable[[str, float], None]] = None) -> list[ActaResult]:
        path = Path(path)
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        sha = file_sha256(path)
        results: list[ActaResult] = []
        templates = self.templates()
        aspect = (min(t.aspect_ratio[0] for t in templates) - 0.1, max(t.aspect_ratio[1] for t in templates) + 0.25)
        pages = list(load_pages(path, dpi=self.cfg.detect_dpi))
        for page in pages:
            if progress:
                progress(f"página {page.page_index + 1}/{len(pages)}", page.page_index / max(1, len(pages)))
            page_flags = []
            fid = detect_fiducials(page.image) if any(t.fiducials for t in templates) else None
            if fid is not None:  # formato real: página completa con 4 cuadrados de referencia
                quads = [fid]
                page_flags.append("fiduciales")
            else:
                quads = detect_acta_quads(page.image, aspect=aspect)
            if not quads:
                page_flags.append("borde_no_detectado")
                h, w = page.image.shape[:2]
                quads = [np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], np.float32)]
            stem = f"p{page.page_index + 1:03d}"
            ov = page_overlay(page.image, quads)
            sc = min(1.0, 1600 / max(ov.shape[:2]))
            if sc < 1:
                ov = cv2.resize(ov, None, fx=sc, fy=sc, interpolation=cv2.INTER_AREA)
            imwrite_unicode(out_dir / f"{stem}_deteccion.jpg", ov, ".jpg", JPG_DIAG)
            for k, q in enumerate(quads):
                t0 = time.time()
                try:
                    res = self._process_acta(path, sha, page, k, q, page_flags, out_dir, f"{stem}_a{k + 1}")
                except Exception as e:  # noqa: BLE001 - una falla no detiene el lote
                    log.exception("error procesando acta")
                    res = ActaResult({"source_file": path.name, "file_sha256": sha, "page_index": page.page_index,
                                      "sub_index": k, "status": "error", "error": f"{type(e).__name__}: {e}"})
                res.data["timing_s"] = round(time.time() - t0, 2)
                results.append(res)
        if progress:
            progress("terminado", 1.0)
        return results

    def _process_acta(self, path: Path, sha: str, page, k: int, q: np.ndarray, page_flags: list[str],
                      out_dir: Path, stem: str) -> ActaResult:
        templates = self.templates()
        aspect = (1.1, 1.8)
        text_px: list[tuple[str, float, float, float, float]] = []
        if page.pdf_path:
            z = page.dpi / 72.0
            x0, y0 = q[:, 0].min() / z, q[:, 1].min() / z
            x1, y1 = q[:, 0].max() / z, q[:, 1].max() / z
            m = 0.03 * (x1 - x0)
            pw, ph = page.page_rect_pt
            clip = (max(0, x0 - m), max(0, y0 - m), min(pw, x1 + m), min(ph, y1 + m))
            crop, _, text_px = render_pdf_clip(page.pdf_path, page.page_index, clip, self.cfg.work_width_px)
            if "borde_no_detectado" in page_flags:
                quad = None
            elif "fiduciales" in page_flags:
                quad = detect_fiducials(crop)
            else:
                quad = find_quad_in_crop(crop, aspect)
        else:
            h, w = page.image.shape[:2]
            bx0, by0 = int(max(0, q[:, 0].min() - 0.03 * w)), int(max(0, q[:, 1].min() - 0.03 * h))
            bx1, by1 = int(min(w, q[:, 0].max() + 0.03 * w)), int(min(h, q[:, 1].max() + 0.03 * h))
            crop = page.image[by0:by1, bx0:bx1].copy()
            quad = None if "borde_no_detectado" in page_flags else q - np.array([bx0, by0], np.float32)
        imgs = {}
        p_orig = out_dir / f"{stem}_original.jpg"  # recorte de trabajo; el archivo subido se conserva intacto
        imwrite_unicode(p_orig, crop, ".jpg", JPG_WORK)
        imgs["original"] = str(p_orig)

        fid_mode = "fiduciales" in page_flags
        # formato con cuadrados de referencia (copia del coordinador) vs. formato con casillas (copia pública)
        cand_templates = [t for t in templates if t.fiducials == fid_mode] or templates
        aligned = None
        if not fid_mode and quad is None and self.ocr is not None:
            # foto sin borde visible: enderezar con el texto impreso como referencia
            for t in [t for t in cand_templates if t.alignment_anchors]:
                r = align_by_text(crop, t.alignment_anchors, self.ocr, tuple(t.reference_size))
                if r is not None and (aligned is None or r["inliers"] > aligned["inliers"]):
                    aligned = r
        if aligned is not None:
            norm = {"image": aligned["image"], "rotation": aligned["rotation"], "homography": aligned["homography"],
                    "quad": None, "visual_scores": {}, "orientation_margin": None,
                    "alineacion": {"anclas": aligned["anchors"], "coincidencias": aligned["inliers"]}}
            page_flags = [f for f in page_flags if f != "borde_no_detectado"] + ["alineado_por_texto"]
        else:
            norm = normalize_acta(crop, quad, cand_templates)
        nimg = norm["image"]
        H, W = nimg.shape[:2]
        p_norm = out_dir / f"{stem}_normalizada.jpg"
        imwrite_unicode(p_norm, nimg, ".jpg", JPG_WORK)
        imgs["normalized"] = str(p_norm)

        # texto impreso
        words: list[Word] = []
        text_source = "ninguno"
        if self.cfg.use_pdf_text_layer and text_px and quad is not None:
            qd = order_quad(quad)
            M = norm["homography"]
            rot = norm["rotation"]
            ws = (W, H) if rot in (0, 180) else (H, W)
            for t, a, b, c, d in text_px:
                pts = map_points(np.array([[a, b], [c, d], [a, d], [c, b]], np.float32), M, rot, ws)
                xs, ys = pts[:, 0] / W, pts[:, 1] / H
                bx = Box(float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max()))
                if 0 <= bx.cx <= 1 and 0 <= bx.cy <= 1:
                    words.append(Word(t, bx, 1.0, "pdf_text_layer"))
            text_source = "pdf_text_layer"
        if not words and self.ocr is not None:
            words = words_from_ocr(self.ocr, nimg)
            text_source = self.ocr.name

        # casillas (solo formato con cuadrículas)
        fmt = cand_templates[0].numeric_format
        roi_union = Box(min(t.results_roi[0] for t in cand_templates), min(t.results_roi[1] for t in cand_templates),
                        max(t.results_roi[2] for t in cand_templates), max(t.results_roi[3] for t in cand_templates))
        if fid_mode:
            fields, dbg, ncols = [], {"cells": []}, 0
        else:
            fields, dbg = detect_numeric_fields(nimg, fmt.digits, fmt.cell_w, fmt.cell_h, roi_union)
            ncols = len(cluster_columns([f.cells for f in fields], 0.06 * W))
        ranking = [r for r in self.classify(words, ncols, norm["visual_scores"])
                   if r["template_id"] in {t.id for t in cand_templates}]
        title = " ".join(w.text for w in words if w.box.cy < 0.12)
        ntitle = norm_text(title)
        if words and ranking[0]["keyword"] == 0:
            hit = next((k for k in self.cfg.ignorar_dignidades if norm_text(k) in ntitle), None)
            if hit:  # acta de una dignidad que no se procesa (p. ej. prefecto): se registra como ignorada
                return ActaResult(to_jsonable({
                    "source_file": path.name, "file_sha256": sha, "page_index": page.page_index, "sub_index": k,
                    "status": "ignorada", "motivo": "Acta de otra dignidad (" + {"CONSEJERAS": "CPCCS", "CONSEJEROS": "CPCCS", "PREFECT": "prefectura", "VICEPREFECT": "viceprefectura", "CONCEJAL": "concejales",
                                                           "VOCAL": "vocales", "JUNTA PARROQUIAL": "junta parroquial",
                                                           "REPRESENTANT": "representantes", "ASAMBLEIST": "asambleístas",
                                                           "PARLAMENT": "parlamentarios"}.get(hit, hit.lower()) + "): no se procesa",
                    "titulo": title[:200], "rotation": norm["rotation"], "images": imgs}), imgs)
        if fid_mode and ranking[0]["keyword"] == 0:
            # formato real con un título que no corresponde a ninguna plantilla configurada (p. ej. CPCCS o
            # concejales reales): NUNCA se asigna a otra dignidad; queda registrada para revisión manual.
            return ActaResult(to_jsonable({
                "source_file": path.name, "file_sha256": sha, "page_index": page.page_index, "sub_index": k,
                "status": "no_soportada", "motivo": "Formato de acta sin plantilla configurada (título: "
                + (title[:80] or "ilegible") + "): no se suma. Envíe una muestra para configurarla.",
                "titulo": title[:200], "rotation": norm["rotation"], "images": imgs}), imgs)
        tpl = self.registry.get(ranking[0]["template_id"])
        flags = [f for f in page_flags if f != "fiduciales"]
        if words and ranking[0]["keyword"] == 0:
            flags.append("titulo_no_reconocido")
        if len(ranking) > 1 and ranking[0]["score"] - ranking[1]["score"] < 0.15:
            flags.append("plantilla_ambigua")
        if ranking[0]["score"] < 0.5:
            flags.append("plantilla_baja_confianza")
        if norm.get("orientation_margin") is not None and norm["orientation_margin"] < 0.05:
            flags.append("orientacion_dudosa")
        if tpl.layout == "free" or (aligned is not None and tpl.free is not None):
            # formato a mano libre, o FOTO de la copia con casillas: filas por texto impreso + tinta por columnas
            ext = extract_free(tpl, nimg, words, self.digits, self.ocr)
        else:
            if tpl.numeric_format != fmt or tpl.results_roi != list(roi_union.to_list()):
                fields, dbg = detect_numeric_fields(nimg, tpl.numeric_format.digits, tpl.numeric_format.cell_w,
                                                    tpl.numeric_format.cell_h, Box.from_list(tpl.results_roi))
            reader = FieldReader(tpl, self.digits, self.ocr if self.cfg.region_method else None)
            ext = extract(tpl, nimg, words, fields, reader)

        # recortes de campos (para revisión humana y para dataset de afinamiento)
        crops_dir = out_dir / f"{stem}_recortes"
        for nf in ext["numeric"]:
            b = nf.box_px
            pad = 0.15 * b.h
            c = nimg[int(max(0, b.y0 - pad)):int(min(H, b.y1 + pad)), int(max(0, b.x0 - pad)):int(min(W, b.x1 + pad))]
            p = crops_dir / f"{nf.key}.png"
            imwrite_unicode(p, c)
            nf.crop_path = str(p)

        values = {nf.key: nf.value for nf in ext["numeric"]}
        digits_info = {nf.key: [{"state": d.state, "digit": d.digit, "conf": d.conf, "top3": d.top3} for d in nf.digits]
                       for nf in ext["numeric"]}
        findings = evaluate(tpl.rules, values, digits_info=digits_info)
        status = summarize(findings)
        low = [nf.key for nf in ext["numeric"] if nf.flags and set(nf.flags) - {"celda_inferida"}]
        if status == "procesada" and (low or flags or ext["issues"]):
            status = "requiere_revision"

        ident = ext["ident"]
        junta_num, genero = parse_junta(ident.get("junta").value if ident.get("junta") else None)
        diag = acta_overlay(nimg, tpl, ext["numeric"], ident, dbg["cells"], [])
        p_diag = out_dir / f"{stem}_diagnostico.jpg"
        imwrite_unicode(p_diag, diag, ".jpg", JPG_DIAG)
        imgs["diagnostic"] = str(p_diag)

        data = {
            "source_file": path.name,
            "file_sha256": sha,
            "page_index": page.page_index,
            "sub_index": k,
            "quad_px": norm["quad"],
            "alineacion": norm.get("alineacion"),
            "rotation": norm["rotation"],
            "orientation_margin": norm.get("orientation_margin"),
            "visual_scores": norm["visual_scores"],
            "text_source": text_source,
            "template": {"id": tpl.id, "version": tpl.version, "dignidad": tpl.dignidad, "ranking": ranking},
            "ident": ident,
            "junta_numero": junta_num,
            "genero": genero,
            "page": ext.get("page"),
            "acta_code": ext.get("acta_code"),
            "acta_codes": [c.value for c in ext.get("acta_codes", [])],
            "groups": ext.get("groups"),
            "numeric": ext["numeric"],
            "detected_numeric_boxes": len(fields),
            "issues": ext["issues"],
            "flags": flags,
            "validation": findings,
            "status": status,
            "digit_model": {"file": self.digits.model_path.name, "sha256": self.digits.card.get("sha256"),
                            "validation": self.digits.card.get("estado_validacion")},
            "images": imgs,
        }
        return ActaResult(to_jsonable(data), imgs)


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")
