"""Actas REALES de alcalde (formato CNE 2027 con dígitos a mano libre) contra su transcripción manual."""
import json
from pathlib import Path

import pytest

from ocr.pipeline import Pipeline, PipelineConfig
from ocr.text import norm_text

ROOT = Path(__file__).resolve().parents[2]
REAL = ROOT / "docs/real"
GT = json.loads((REAL / "ground_truth.json").read_text(encoding="utf-8"))["actas"]


@pytest.fixture(scope="module")
def pipe():
    p = Pipeline(PipelineConfig(templates_dir=ROOT / "backend/templates", digit_model=ROOT / "models/digits/digits_cnn.onnx",
                                ocr_engine="rapidocr", region_method=False))
    if p.ocr is None:
        pytest.skip("motor OCR no disponible")
    return p


@pytest.mark.parametrize("acta", GT, ids=[a["documento"] for a in GT])
def test_acta_real(pipe, acta, tmp_path):
    res = [r.data for r in pipe.process_file(REAL / acta["documento"], tmp_path)]
    assert all(r["template"]["id"] == acta["plantilla"] for r in res)
    assert [[r["page"]["page"], r["page"]["total"]] for r in res] == acta["paginas"]
    gi = acta["ident"]
    for r in res:
        assert r["acta_code"].endswith(gi["codigo_acta"][-4:])
        assert r["junta_numero"] == gi["junta"] and r["genero"] == gi["genero"]
        assert norm_text(r["ident"]["parroquia"]["value"]) == norm_text(gi["parroquia"])
    got = {}
    for r in res:
        for n in r["numeric"]:
            got[n["label"] if n["key"].startswith("UNICO.cand.") else n["key"]] = n["value"]
    for k, v in acta["valores"].items():
        key = k if k in got else next((g for g in got if g.startswith(norm_text(k)[:14])), norm_text(k)[:40])
        assert key in got, f"no se encontró la fila {k}"
        assert got[key] == v, f"{k}: leído {got[key]}, esperado {v}"
    assert len(got) == len(acta["valores"])
