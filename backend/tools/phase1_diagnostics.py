"""Fase 1: análisis documental, imágenes de diagnóstico, JSON de resultados e informe de errores.

Uso (desde backend/):
    python -m tools.phase1_diagnostics --input ../docs/fase1/referencia/actas.pdf \
        --truth ../docs/fase1/referencia/ground_truth.json --out ../docs/fase1/resultados --variants

--variants genera versiones DERIVADAS del documento de referencia (escaneo rasterizado,
rotaciones, inclinación/perspectiva, baja calidad, tinta negra) para pruebas de robustez.
Estas variantes NO sustituyen la evaluación con actas reales (Fase 3): solo verifican que
el pipeline tolera esas transformaciones sobre el mismo contenido.

Para Fase 3 (actas reales): coloque los escaneos en una carpeta y un ground_truth.json con la
transcripción manual de cada acta (mismo formato) y ejecute este mismo comando con --input <carpeta>.
"""
from __future__ import annotations

import argparse
import json
import logging
import time
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

from ocr.loader import imwrite_unicode, load_pages
from ocr.pipeline import Pipeline, PipelineConfig, write_json
from ocr.text import norm_text

ROOT = Path(__file__).resolve().parents[2]


# ----------------------------------------------------------------------------- variantes derivadas

def _realistic_scans(pdf: Path) -> list[np.ndarray]:
    """En actas.pdf cada acta ocupa ~15% del ancho de la página. Un escáner real captura el acta
    ocupando toda la hoja: se renderiza cada acta para que mida ~2400 px de ancho (A4 a ~300 dpi)
    y se coloca sobre una hoja blanca con margen."""
    from ocr.geometry import detect_acta_quads
    from ocr.loader import render_pdf_clip

    return [_on_a4(a) for a in _raw_actas(pdf)]


def _raw_actas(pdf: Path) -> list[np.ndarray]:
    from ocr.geometry import detect_acta_quads
    from ocr.loader import render_pdf_clip

    page = next(load_pages(pdf, dpi=200))
    z = page.dpi / 72.0
    out = []
    for q in detect_acta_quads(page.image):
        x0, y0, x1, y1 = q[:, 0].min() / z, q[:, 1].min() / z, q[:, 0].max() / z, q[:, 1].max() / z
        img, _, _ = render_pdf_clip(page.pdf_path, page.page_index, (x0 - 1, y0 - 1, x1 + 1, y1 + 1), 2300)
        out.append(img)
    return out


def _on_a4(img: np.ndarray) -> np.ndarray:
    if True:
        canvas = np.full((3508, 2480, 3), 255, np.uint8)  # A4 a 300 dpi
        h, w = img.shape[:2]
        s = min(2300 / w, 3300 / h)
        img = cv2.resize(img, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
        h, w = img.shape[:2]
        oy, ox = (3508 - h) // 2, (2480 - w) // 2
        canvas[oy:oy + h, ox:ox + w] = img
        return canvas


def make_variants(pdf: Path, out: Path) -> list[tuple[str, Path, str]]:
    """Genera variantes de prueba DERIVADAS del documento de referencia."""
    out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(2027)
    scans = _realistic_scans(pdf)
    variants: list[tuple[str, Path, str]] = []

    def save(name, imgs, desc, ext=".png", params=None):
        if len(imgs) == 1:
            p = out / f"{name}{ext}"
            imwrite_unicode(p, imgs[0], ext, params)
        else:  # varias páginas -> PDF multipágina de imágenes
            import pymupdf
            p = out / f"{name}.pdf"
            doc = pymupdf.open()
            for im in imgs:
                ok, buf = cv2.imencode(ext, im, params or [])
                pg = doc.new_page(width=595, height=842)
                pg.insert_image(pg.rect, stream=buf.tobytes())
            doc.save(str(p))
        variants.append((name, p, desc))

    save("escaneo_300dpi", scans, "Cada acta escaneada en su propia hoja A4 a 300 dpi (sin capa de texto: OCR)")
    for k, code in ((90, cv2.ROTATE_90_CLOCKWISE), (180, cv2.ROTATE_180), (270, cv2.ROTATE_90_COUNTERCLOCKWISE)):
        save(f"rotada_{k}", [cv2.rotate(s, code) for s in scans], f"Hojas rotadas {k}°")

    def incl(img):
        h, w = img.shape[:2]
        M = cv2.getRotationMatrix2D((w / 2, h / 2), 3.5, 1.0)
        return cv2.warpAffine(img, M, (w, h), borderValue=(255, 255, 255))
    save("inclinada_3_5grados", [incl(s) for s in scans], "Inclinación de 3.5°")

    def persp(img):
        h, w = img.shape[:2]
        src = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
        dst = np.float32([[w * 0.05, h * 0.03], [w * 0.96, 0], [w, h], [0, h * 0.97]])
        return cv2.warpPerspective(img, cv2.getPerspectiveTransform(src, dst), (w, h), borderValue=(235, 235, 235))
    save("perspectiva", [persp(s) for s in scans], "Distorsión de perspectiva (fotografía)", ".jpg",
         [cv2.IMWRITE_JPEG_QUALITY, 85])

    def low(img):
        small = cv2.resize(img, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)  # ~150 dpi
        noisy = np.clip(small.astype(np.int16) + rng.normal(0, 12, small.shape), 0, 255).astype(np.uint8)
        return cv2.GaussianBlur(noisy, (3, 3), 0)
    save("baja_calidad", [low(s) for s in scans], "150 dpi + ruido gaussiano + desenfoque + JPEG calidad 35", ".jpg",
         [cv2.IMWRITE_JPEG_QUALITY, 35])

    def black(img):
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        ink = (hsv[..., 1] > 70) & (hsv[..., 2] > 60)
        g = cv2.cvtColor(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
        g[ink] = (40, 40, 40)
        return g
    save("tinta_negra_grises", [black(s) for s in scans], "Escala de grises; dígitos en tinta negra (sin señal de color)")

    # estructuras dinámicas (cantidad de candidaturas distinta a la del modelo)
    raw = _raw_actas(pdf)
    by_kind = {}
    for r in raw:
        by_kind["ALCALDE" if r.shape[0] / r.shape[1] > 1.345 and _is_alcalde(r) else "CPCCS"] = r
    if "ALCALDE" in by_kind:
        a = by_kind["ALCALDE"].copy()
        H, W = a.shape[:2]
        y = lambda v: int(v * H)
        x = lambda v: int(v * W)
        rows = a[y(0.2672):y(0.3574)].copy()  # filas A, B, C con sus líneas superior e inferior
        base = y(0.4442)  # línea inferior de la fila F
        a[base:base + rows.shape[0]] = rows
        rh = rows.shape[0] / 3
        for i, letter in enumerate("GHI"):
            cy = int(base + rh * (i + 0.5))
            cv2.rectangle(a, (x(0.152), cy - int(rh * 0.3)), (x(0.178), cy + int(rh * 0.3)), (255, 255, 255), -1)
            cv2.putText(a, letter, (x(0.156), cy + int(rh * 0.16)), cv2.FONT_HERSHEY_SIMPLEX, rh / 60, (30, 30, 30), 2,
                        cv2.LINE_AA)
        save("alcalde_9_candidaturas", [_on_a4(a)], "Alcalde con 9 candidaturas (filas G, H, I agregadas): la suma ya no cuadra")
        variants[-1] = variants[-1] + ({"ALCALDE": {"UNICO.cand.G": "084", "UNICO.cand.H": "010", "UNICO.cand.I": "016"}},)
    if "CPCCS" in by_kind:
        c = by_kind["CPCCS"].copy()
        H, W = c.shape[:2]
        # borrar filas 5 y 6 de los tres grupos (tabla con 4 candidaturas por grupo)
        c[int(0.3608 * H):int(0.4068 * H), int(0.06 * W):int(0.975 * W)] = 255  # conserva la línea inferior de la fila 4
        save("cpccs_4_por_grupo", [_on_a4(c)], "CPCCS con 4 candidaturas por grupo (en lugar de 6)")
        variants[-1] = variants[-1] + ({"CPCCS": {"M.cand.M5": "__drop__", "M.cand.M6": "__drop__", "H.cand.H5": "__drop__",
                                                  "H.cand.H6": "__drop__", "P.cand.P5": "__drop__", "P.cand.P6": "__drop__"}},)

    # dos actas en una misma hoja (A3 horizontal)
    a, b = scans[0], scans[1]
    two = np.full((3508, 4960, 3), 255, np.uint8)
    two[:, :2480] = a
    two[:, 2480:] = b
    save("dos_actas_una_hoja", [two], "Dos actas en una misma hoja (detección y separación)")
    return variants


def _is_alcalde(img: np.ndarray) -> bool:
    """Distingue el acta de alcalde (una sola columna de casillas) para preparar variantes."""
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    H, W = g.shape
    band = g[int(0.3 * H):int(0.36 * H), int(0.25 * W):int(0.36 * W)]
    hsv = cv2.cvtColor(img[int(0.3 * H):int(0.36 * H), int(0.25 * W):int(0.36 * W)], cv2.COLOR_BGR2HSV)
    return not ((hsv[..., 1] > 70).mean() > 0.02)  # en CPCCS esa zona tiene dígitos azules (grupo M)


# ----------------------------------------------------------------------------- evaluación

def evaluate_against_truth(results: list[dict], truth: dict, override: dict | None = None) -> dict:
    import copy
    by_dig = {a["dignidad"]: copy.deepcopy(a) for a in truth["actas"]}
    for dig, vals in (override or {}).items():
        for k, v in vals.items():
            if v == "__drop__":
                by_dig[dig]["valores"].pop(k, None)
            else:
                by_dig[dig]["valores"][k] = v
    rep = {"campos": [], "digitos": defaultdict(int), "ident": [], "region": defaultdict(int)}
    for r in results:
        if r.get("status") == "error":
            continue
        gt = by_dig.get(r["template"]["dignidad"])
        if gt is None:
            continue
        got = {n["key"]: n for n in r["numeric"]}
        for key, exp in gt["valores"].items():
            n = got.get(key)
            row = {"dignidad": gt["dignidad"], "campo": key, "esperado": exp, "obtenido_raw": n["raw"] if n else None,
                   "obtenido_valor": n["value"] if n else None, "confianza": n["conf"] if n else None,
                   "region": n.get("region_text") if n else None, "flags": n["flags"] if n else ["no_detectado"]}
            if n is None:
                row["resultado"] = "campo_no_detectado"
            elif exp is None:
                row["resultado"] = "ok_vacio" if n["value"] is None and "campo_vacio" in n["flags"] else "error_vacio_leido"
            elif n["value"] is not None and f"{n['value']:03d}" == exp:
                row["resultado"] = "ok"
            elif n["value"] is None:
                row["resultado"] = "sin_valor_revision"
            else:
                row["resultado"] = "error_valor"
            # métricas por dígito
            if n is not None and exp is not None:
                for d, e in zip(n["digits"], exp):
                    rep["digitos"]["total"] += 1
                    if d["state"] == "digito" and str(d["digit"]) == e:
                        rep["digitos"]["ok"] += 1
                    elif d["state"] != "digito":
                        rep["digitos"]["no_leido"] += 1
                    else:
                        rep["digitos"]["error"] += 1
                        rep.setdefault("confusiones", []).append({"campo": key, "esperado": e, "leido": d["digit"],
                                                                  "conf": d["conf"], "top3": d["top3"]})
                # método por región completa
                rep["region"]["total"] += 1
                rt = n.get("region_text")
                if rt is None:
                    rep["region"]["sin_lectura"] += 1
                elif rt.zfill(3) == exp:
                    rep["region"]["ok"] += 1
                else:
                    rep["region"]["error"] += 1
            rep["campos"].append(row)
        for k, exp in gt["ident"].items():
            if k == "codigo_acta":
                obt = r.get("acta_code")
            else:
                obt = (r["ident"].get(k) or {}).get("value")
            rep["ident"].append({"dignidad": gt["dignidad"], "campo": k, "esperado": exp, "obtenido": obt,
                                 "ok": norm_text(obt or "") == norm_text(exp)})
    rep["digitos"] = dict(rep["digitos"])
    rep["region"] = dict(rep["region"])
    return rep


def summarize_eval(name: str, ev: dict, results: list[dict]) -> dict:
    c = ev["campos"]
    tot = len(c)
    ok = sum(1 for x in c if x["resultado"] in ("ok", "ok_vacio"))
    silent_errors = [x for x in c if x["resultado"] in ("error_valor", "error_vacio_leido")]
    flagged_errors = [x for x in silent_errors if set(x["flags"]) - {"celda_inferida"}]
    return {
        "variante": name,
        "actas_detectadas": sum(1 for r in results if r.get("status") != "error"),
        "plantillas": [r["template"]["id"] for r in results if r.get("status") != "error"],
        "rotacion": [r.get("rotation") for r in results if r.get("status") != "error"],
        "fuente_texto": sorted({r.get("text_source") for r in results if r.get("status") != "error"}),
        "campos_evaluados": tot,
        "campos_correctos": ok,
        "exactitud_campos": round(ok / tot, 4) if tot else None,
        "campos_sin_valor_a_revision": sum(1 for x in c if x["resultado"] == "sin_valor_revision"),
        "errores_de_valor": len(silent_errors),
        "errores_no_marcados": len(silent_errors) - len(flagged_errors),
        "digitos": ev["digitos"],
        "metodo_region": ev["region"],
        "ident_correctos": f"{sum(1 for x in ev['ident'] if x['ok'])}/{len(ev['ident'])}",
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default=str(ROOT / "docs/fase1/referencia/actas.pdf"))
    ap.add_argument("--truth", default=str(ROOT / "docs/fase1/referencia/ground_truth.json"))
    ap.add_argument("--out", default=str(ROOT / "docs/fase1/resultados"))
    ap.add_argument("--variants", action="store_true")
    ap.add_argument("--ocr", default="auto")
    args = ap.parse_args()
    logging.basicConfig(level=logging.WARNING)

    out = Path(args.out)
    cfg = PipelineConfig(templates_dir=ROOT / "backend/templates", digit_model=ROOT / "models/digits/digits_cnn.onnx",
                         ocr_engine=args.ocr, ocr_model_dir=ROOT / "models/paddleocr", incluir_inactivas=True)
    pipe = Pipeline(cfg)
    truth = json.loads(Path(args.truth).read_text(encoding="utf-8")) if args.truth and Path(args.truth).exists() else None

    inp = Path(args.input)
    jobs: list[tuple[str, Path, str]] = []
    if inp.is_dir():
        jobs = [(p.stem, p, "documento real") for p in sorted(inp.iterdir()) if p.suffix.lower() in {".pdf", ".png", ".jpg", ".jpeg"}]
    else:
        jobs = [("original", inp, "Documento de referencia (PDF original)")]
        if args.variants:
            jobs += make_variants(inp, out / "_variantes")

    summary = []
    all_errors = []
    for job in jobs:
        name, path, desc = job[:3]
        override = job[3] if len(job) > 3 else None
        t0 = time.time()
        res = [r.data for r in pipe.process_file(path, out / name)]
        for i, r in enumerate(res):
            write_json(out / name / f"acta_{i + 1}_{r.get('template', {}).get('dignidad', 'X')}.json", r)
        row = {"variante": name, "descripcion": desc, "segundos": round(time.time() - t0, 1)}
        if truth:
            ev = evaluate_against_truth(res, truth, override)
            write_json(out / name / "evaluacion.json", ev)
            row.update(summarize_eval(name, ev, res))
            row["estados"] = {r["template"]["dignidad"]: r["status"] for r in res if r.get("status") != "error"}
            row["candidatos_por_grupo"] = {r["template"]["dignidad"]: {g: v["candidatos_detectados"] for g, v in (r.get("groups") or {}).items()} for r in res if r.get("status") != "error"}
            row["reglas_fallidas"] = {r["template"]["dignidad"]: [f["rule_id"] for f in r["validation"] if f["status"] == "falla"] for r in res if r.get("status") != "error"}
            for x in ev["campos"]:
                if x["resultado"] not in ("ok", "ok_vacio"):
                    all_errors.append({"variante": name, **x})
            for x in ev["ident"]:
                if not x["ok"]:
                    all_errors.append({"variante": name, "campo": f"ident.{x['campo']}", "dignidad": x["dignidad"],
                                       "esperado": x["esperado"], "obtenido_raw": x["obtenido"], "resultado": "ident_error",
                                       "flags": []})
        else:
            row["actas_detectadas"] = len(res)
        summary.append(row)
        print(json.dumps(row, ensure_ascii=False))
    write_json(out / "resumen.json", {"resumen": summary, "errores": all_errors,
                                      "modelo_digitos": pipe.digits.card,
                                      "motor_ocr": pipe.ocr.name if pipe.ocr else None})
    write_report(out / "informe_errores.md", summary, all_errors, pipe)


def write_report(path: Path, summary: list[dict], errors: list[dict], pipe: Pipeline) -> None:
    L = ["# Informe de errores de reconocimiento — Fase 1", "",
         f"Generado: {time.strftime('%Y-%m-%d %H:%M:%S')}  ",
         f"Modelo de dígitos: `{pipe.digits.model_path.name}` (sha256 `{(pipe.digits.card.get('sha256') or '')[:16]}…`, "
         f"{pipe.digits.card.get('estado_validacion', 's/d')})  ",
         f"Motor OCR de texto impreso: `{pipe.ocr.name if pipe.ocr else 'ninguno'}`", "",
         "## Resumen por variante", "",
         "| Variante | Descripción | Actas | Rotación | Texto | Campos OK | Exactitud | A revisión | Errores de valor | Errores NO marcados | Dígitos OK | Región OK | Ident OK |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for s in summary:
        d = s.get("digitos", {})
        rg = s.get("metodo_region", {})
        L.append(f"| {s['variante']} | {s['descripcion']} | {s.get('actas_detectadas')} | {s.get('rotacion')} | "
                 f"{','.join(s.get('fuente_texto', []))} | {s.get('campos_correctos')}/{s.get('campos_evaluados')} | "
                 f"{s.get('exactitud_campos')} | {s.get('campos_sin_valor_a_revision')} | {s.get('errores_de_valor')} | "
                 f"{s.get('errores_no_marcados')} | {d.get('ok', 0)}/{d.get('total', 0)} | {rg.get('ok', 0)}/{rg.get('total', 0)} | "
                 f"{s.get('ident_correctos')} |")
    L += ["", "**Errores NO marcados** = valor incorrecto sin ninguna alerta (baja confianza, discrepancia entre métodos, etc.). "
          "Es la métrica crítica: todo error debe llegar marcado a la revisión humana.", "",
          "## Detalle de errores", ""]
    if not errors:
        L.append("Sin errores en los campos evaluados.")
    else:
        L += ["| Variante | Dignidad | Campo | Esperado | Obtenido | Resultado | Alertas |", "|---|---|---|---|---|---|---|"]
        for e in errors:
            L.append(f"| {e['variante']} | {e.get('dignidad')} | {e['campo']} | {e.get('esperado')} | {e.get('obtenido_raw')} | "
                     f"{e['resultado']} | {', '.join(e.get('flags') or [])} |")
    L += ["", "## Comparación de métodos: dígito individual vs. región numérica completa", "",
          "- *Dígito individual*: cada casilla (centena/decena/unidad) se recorta y se clasifica con el modelo ONNX.",
          "- *Región completa*: la tinta de las tres casillas se une en una sola imagen y se lee con el reconocedor de texto (PP-OCR).",
          "- Cuando ambos métodos discrepan el campo se marca `discrepancia_metodos` y pasa a revisión.", "",
          "## Limitaciones", "",
          "- El documento de referencia es un modelo ilustrativo: sus dígitos 'manuscritos' tienen trazos regulares. "
          "La precisión real debe medirse en la Fase 3 con actas escaneadas reales y su transcripción manual.",
          "- Las variantes son transformaciones del mismo documento; no representan la diversidad de caligrafías reales.",
          "- El código de barras y los QR del modelo son ilustrativos: se detectan pero no contienen datos decodificables.",
          "- 'PÁGINA X DE Y' no es numérico en el modelo; la paginación real se leerá cuando el acta traiga números."]
    path.write_text("\n".join(L) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
