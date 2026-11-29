"""Prueba del motor OCR sobre el documento de referencia (actas.pdf) contra su transcripción manual."""
import json
from pathlib import Path

import pytest

from ocr.pipeline import Pipeline, PipelineConfig

ROOT = Path(__file__).resolve().parents[2]
REF = ROOT / "docs/fase1/referencia"


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    p = Pipeline(PipelineConfig(templates_dir=ROOT / "backend/templates", digit_model=ROOT / "models/digits/digits_cnn.onnx",
                                ocr_engine="none", region_method=False, incluir_inactivas=True))
    return [r.data for r in p.process_file(REF / "actas.pdf", tmp_path_factory.mktemp("ref"))]


def test_dos_actas_detectadas_y_clasificadas(results):
    assert sorted(r["template"]["dignidad"] for r in results) == ["ALCALDE", "CPCCS"]


def test_valores_coinciden_con_transcripcion(results):
    truth = {a["dignidad"]: a for a in json.loads((REF / "ground_truth.json").read_text(encoding="utf-8"))["actas"]}
    for r in results:
        gt = truth[r["template"]["dignidad"]]
        got = {n["key"]: n for n in r["numeric"]}
        for key, exp in gt["valores"].items():
            n = got[key]
            if exp is None:
                assert n["value"] is None and "campo_vacio" in n["flags"], key  # vacío nunca se convierte en 0
            else:
                assert n["raw"] == exp and n["value"] == int(exp), key
        for k, exp in gt["ident"].items():
            val = r["acta_code"] if k == "codigo_acta" else r["ident"][k]["value"]
            assert val == exp, k


def test_alcalde_cuadra_y_cpccs_no_usa_formula_unipersonal(results):
    by = {r["template"]["dignidad"]: r for r in results}
    alc = {f["rule_id"]: f for f in by["ALCALDE"]["validation"]}
    assert alc["ALC_SUMA"]["status"] == "ok"
    cp = {f["rule_id"]: f for f in by["CPCCS"]["validation"]}
    # hasta 3 marcas: 289 papeletas válidas (300-5-6) <= 557 votos <= 867
    assert cp["CPC_VOTOS_M"]["status"] == "ok"
    assert cp["CPC_VOTOS_M"]["detail"]["validas"] == 289 and cp["CPC_VOTOS_M"]["detail"]["suma"] == 557
    assert cp["CPC_VOTOS_H"]["status"] == "no_evaluable"  # grupo H vacío en el modelo: no se asume 0
    assert cp["CPC_CAND_M"]["status"] == "ok"
