"""Acta REAL de alcalde (formato CNE 2027 con dígitos a mano libre): Loja, voto en casa, páginas 1-2."""
import json
from pathlib import Path

import pytest

from ocr.pipeline import Pipeline, PipelineConfig
from ocr.text import norm_text

ROOT = Path(__file__).resolve().parents[2]
REAL = ROOT / "docs/real"


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    p = Pipeline(PipelineConfig(templates_dir=ROOT / "backend/templates", digit_model=ROOT / "models/digits/digits_cnn.onnx",
                                ocr_engine="rapidocr", region_method=False))
    if p.ocr is None:
        pytest.skip("motor OCR no disponible")
    return [r.data for r in p.process_file(REAL / "alcalde_loja_vc_0001M_p1-2.pdf", tmp_path_factory.mktemp("real"))]


def test_formato_real_identificado_y_paginado(results):
    gt = json.loads((REAL / "ground_truth.json").read_text(encoding="utf-8"))
    assert [r["template"]["id"] for r in results] == ["alcalde_2027_real_v1"] * 2
    assert [(r["page"]["page"], r["page"]["total"]) for r in results] == [(1, 3), (2, 3)]
    for r in results:
        assert r["acta_code"] == gt["ident"]["codigo_acta"]
        assert r["junta_numero"] == gt["ident"]["junta"] and r["genero"] == gt["ident"]["genero"]
        assert norm_text(r["ident"]["parroquia"]["value"]) == norm_text(gt["ident"]["parroquia"])


def test_valores_manuscritos_coinciden(results):
    gt = json.loads((REAL / "ground_truth.json").read_text(encoding="utf-8"))["valores"]
    got = {}
    for r in results:
        for n in r["numeric"]:
            k = n["key"] if not n["key"].startswith("UNICO.cand.") else n["label"]
            got[k] = n["value"]
    for k, v in gt.items():
        key = k if k in got else norm_text(k)[:40]
        assert key in got, f"no se encontró la fila {k}"
        assert got[key] == v, f"{k}: leído {got[key]}, esperado {v}"
    assert len(got) == len(gt)
