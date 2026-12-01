"""Pruebas de la lógica de agrupación multipágina, duplicados y consolidación.

Usan resultados estructurados (como los que entrega el pipeline) para ejercitar la lógica de
negocio de forma determinista. NO son evidencia de precisión del OCR: esa se mide con
tools/phase1_diagnostics.py sobre documentos.
"""
import os
import tempfile

os.environ["SECCIONAL_DATA_DIR"] = tempfile.mkdtemp(prefix="seccional_test_")

import pytest  # noqa: E402

from app.db import SessionLocal, init_db  # noqa: E402
from app.models import Acta, Documento, Proceso  # noqa: E402
from app.services import actas as svc  # noqa: E402
from app.services.data_io import dashboard, import_juntas  # noqa: E402


def num(key, kind, value, group=None, label=None):
    return {"key": key, "kind": kind, "group": group, "label": label, "label_source": "ocr", "raw": f"{value:03d}" if value is not None else "___",
            "value": value, "suggested_value": value, "conf": 0.99, "digits": [], "box_norm": [0, 0, 0.1, 0.1], "flags": []}


def result(dignidad, tpl, junta="001", page=None, total=None, numeric=(), sub=0):
    return {"status": "procesada", "page_index": 0, "sub_index": sub, "images": {}, "rotation": 0, "flags": [],
            "template": {"id": tpl, "dignidad": dignidad, "ranking": [{"score": 0.97}]},
            "ident": {"provincia": {"value": "PICHINCHA"}, "canton": {"value": "QUITO"}, "parroquia": {"value": "IÑAQUITO"},
                      "zona": {"value": "LA CAROLINA"}, "circunscripcion": {"value": "CIRCUNSCRIPCION 1 NORTE"}},
            "junta_numero": junta, "genero": "F", "page": {"page": page, "total": total}, "acta_code": "012345678",
            "numeric": list(numeric)}


@pytest.fixture()
def db():
    init_db()
    s = SessionLocal()
    p = Proceso(nombre="test", activo=True)
    s.add(p)
    s.flush()
    import_juntas(s, p.id, [{"provincia": "PICHINCHA", "canton": "QUITO", "parroquia": "IÑAQUITO", "zona": "LA CAROLINA",
                             "junta": "1", "genero": "F", "electores": "350", "dignidades": "ALCALDE,CPCCS"}])
    s.info["pid"] = p.id
    yield s
    s.rollback()
    s.close()


_n = [0]


def doc(db, name="d.pdf"):
    _n[0] += 1
    d = Documento(proceso_id=db.info["pid"], nombre_archivo=name, sha256=f"{_n[0]:064d}", ruta="/x")
    db.add(d)
    db.flush()
    return d


def cpccs_page(page, total, cands, total_sufr=20, blancos=5):  # 20 votantes: 9 papeletas válidas (coherente)
    nums = [num("total_sufragantes", "total_sufragantes", total_sufr), num("M.blancos", "blancos", blancos, "M"),
            num("M.nulos", "nulos", 6, "M")]
    nums += [num(f"M.cand.{lab}", "candidato", v, "M", lab) for lab, v in cands]
    return result("CPCCS", "cpccs_2027_v1", page=page, total=total, numeric=nums)


def test_paginas_en_desorden_se_consolidan(db):
    svc.register_result(db, doc(db), cpccs_page(2, 2, [("M7", 10), ("M8", 20)]))
    acta = db.query(Acta).one()
    assert any(i["code"] == "paginas_faltantes" for i in acta.incidencias)
    svc.register_result(db, doc(db), cpccs_page(1, 2, [("M1", 23), ("M2", 117)]))
    db.refresh(acta)
    assert db.query(Acta).count() == 1
    assert not any(i["code"] == "paginas_faltantes" for i in acta.incidencias)
    vals, rep = svc.values_of(acta, confirmed_only=False)
    assert vals["total_sufragantes"] == 20  # repetido en ambas páginas: se toma UNA vez
    assert set(k for k in vals if ".cand." in k) == {"M.cand.M1", "M.cand.M2", "M.cand.M7", "M.cand.M8"}
    assert rep["total_sufragantes"] == [20, 20]


def test_pagina_faltante_impide_confirmar(db):
    svc.register_result(db, doc(db), cpccs_page(1, 3, [("M1", 1)]))
    acta = db.query(Acta).one()
    acta.dignidad.reglas_verificadas = True
    for c in acta.campos:
        svc.update_campo(db, c, "confirmar", None, None, "t")
    with pytest.raises(svc.ReviewError, match="paginas_faltantes"):
        svc.confirm_acta(db, acta, "t", None)


def test_pagina_duplicada_no_se_cuenta_dos_veces(db):
    svc.register_result(db, doc(db), cpccs_page(1, 1, [("M1", 23)]))
    svc.register_result(db, doc(db, "copia.pdf"), cpccs_page(1, 1, [("M1", 23)]))
    acta = db.query(Acta).one()
    estados = sorted(p.estado for p in acta.paginas)
    assert estados == ["duplicada", "procesada"]
    assert len(svc.active_campos(acta)) == 4


def test_duplicada_con_diferencias_requiere_revision(db):
    svc.register_result(db, doc(db), cpccs_page(1, 1, [("M1", 15)]))
    svc.register_result(db, doc(db, "otra.jpg"), cpccs_page(1, 1, [("M1", 18)]))
    acta = db.query(Acta).one()
    assert any(i["code"] == "pagina_duplicada_con_diferencias" for i in acta.incidencias)
    assert acta.estado == "requiere_revision"


def test_valores_repetidos_distintos_se_detectan(db):
    svc.register_result(db, doc(db), cpccs_page(1, 2, [("M1", 1)], total_sufr=300))
    svc.register_result(db, doc(db), cpccs_page(2, 2, [("M2", 2)], total_sufr=310))
    acta = db.query(Acta).one()
    vals, _ = svc.values_of(acta, confirmed_only=False)
    assert vals["total_sufragantes"] is None  # no se elige un valor arbitrario
    assert any(i["code"] == "valores_repetidos_distintos" for i in acta.incidencias)


def test_dignidades_de_una_misma_junta_no_se_mezclan(db):
    svc.register_result(db, doc(db), cpccs_page(1, 1, [("M1", 23)]))
    alc = [num("total_sufragantes", "total_sufragantes", 300), num("UNICO.blancos", "blancos", 7, "UNICO"),
           num("UNICO.nulos", "nulos", 8, "UNICO")] + [num(f"UNICO.cand.{l}", "candidato", v, "UNICO", l)
                                                       for l, v in zip("ABCDEF", (84, 10, 16, 45, 42, 88))]
    svc.register_result(db, doc(db), result("ALCALDE", "alcalde_2027_v1", numeric=alc))
    actas = db.query(Acta).order_by(Acta.dignidad_codigo).all()
    assert [a.dignidad_codigo for a in actas] == ["ALCALDE", "CPCCS"]
    assert all(a.junta_id is not None for a in actas)  # ambas vinculadas a la misma junta del padrón
    a = actas[0]
    assert next(f for f in a.validacion if f["rule_id"] == "ALC_SUMA")["status"] == "ok"


def test_vacios_no_son_ceros_y_solo_confirmadas_consolidan(db):
    nums = [num("total_sufragantes", "total_sufragantes", 300), num("UNICO.blancos", "blancos", None, "UNICO"),
            num("UNICO.nulos", "nulos", 8, "UNICO"), num("UNICO.cand.A", "candidato", 292, "UNICO", "A")]
    svc.register_result(db, doc(db), result("ALCALDE", "alcalde_2027_v1", numeric=nums))
    acta = db.query(Acta).one()
    f = next(f for f in acta.validacion if f["rule_id"] == "ALC_SUMA")
    assert f["status"] == "no_evaluable"  # el vacío no se asume 0
    d = dashboard(db, db.info["pid"])
    alc = next(x for x in d["dignidades"] if x["codigo"] == "ALCALDE")
    assert alc["sufragantes"] == 0 and alc["actas_confirmadas"] == 0  # nada sin confirmar entra al consolidado


def test_sufragantes_no_se_suman_entre_dignidades(db):
    for dig, tpl, nums in (
        ("ALCALDE", "alcalde_2027_v1", [num("total_sufragantes", "total_sufragantes", 300), num("UNICO.blancos", "blancos", 7, "UNICO"),
                                        num("UNICO.nulos", "nulos", 8, "UNICO"), num("UNICO.cand.A", "candidato", 285, "UNICO", "A")]),
    ):
        svc.register_result(db, doc(db), result(dig, tpl, numeric=nums))
    svc.register_result(db, doc(db), cpccs_page(1, 1, [("M1", 23)]))
    for a in db.query(Acta).all():
        a.dignidad.reglas_verificadas = True
        for c in svc.active_campos(a):
            svc.update_campo(db, c, "confirmar", None, None, "t")
        svc.confirm_acta(db, a, "t", "prueba" if a.dignidad_codigo == "CPCCS" else None)
    d = {x["codigo"]: x for x in dashboard(db, db.info["pid"])["dignidades"]}
    assert d["ALCALDE"]["sufragantes"] == 300 and d["CPCCS"]["sufragantes"] == 20  # por dignidad, nunca 320


def test_diagnostico_sugiere_casilla_mal_leida():
    from ocr.validation import diagnose_sum
    vals = {"A": 34, "B": 10, "C": 16, "D": 45, "E": 42, "F": 88, "bl": 7, "nu": 8, "T": 300}  # A real = 084
    info = {"A": [{"state": "digito", "conf": 0.99, "top3": [[0, 0.99]]},
                  {"state": "digito", "conf": 0.55, "top3": [[3, 0.55], [8, 0.40]]},
                  {"state": "digito", "conf": 0.98, "top3": [[4, 0.98]]}]}
    d = diagnose_sum(list("ABCDEF") + ["bl", "nu"], "T", vals, info)
    assert d["diferencia"] == -50
    assert d["sugerencias"][0]["campo"] == "A" and d["sugerencias"][0]["valor_sugerido"] == 84
    vals["nu"] = None
    vals["A"] = 84
    assert diagnose_sum(list("ABCDEF") + ["bl", "nu"], "T", vals)["valor_deducido"]["valor"] == 8


def test_mismos_votos_en_otra_mesa_se_marca_como_posible_duplicado(db):
    nums = [num("total_sufragantes", "total_sufragantes", 300), num("UNICO.blancos", "blancos", 7, "UNICO"),
            num("UNICO.nulos", "nulos", 8, "UNICO"), num("UNICO.cand.A", "candidato", 285, "UNICO", "A")]
    svc.register_result(db, doc(db), result("ALCALDE", "alcalde_2027_v1", junta="001", numeric=nums))
    svc.register_result(db, doc(db), result("ALCALDE", "alcalde_2027_v1", junta="007", numeric=nums))  # mesa mal leída
    actas = db.query(Acta).order_by(Acta.id).all()
    assert len(actas) == 2
    assert all(any(i["code"] == "mismos_votos_que_otra_acta" for i in a.incidencias) for a in actas)
    a = actas[1]
    a.dignidad.reglas_verificadas = True
    for c in svc.active_campos(a):
        svc.update_campo(db, c, "confirmar", None, None, "t")
    with pytest.raises(svc.ReviewError, match="mismos votos"):
        svc.confirm_acta(db, a, "t", None)


def test_grupo_p_de_cpccs_se_ignora(db):
    nums = [num("total_sufragantes", "total_sufragantes", 110)]  # 110-5-6 = 99 válidas <= 100 votos <= 297
    for g in "MH":
        nums += [num(f"{g}.blancos", "blancos", 5, g), num(f"{g}.nulos", "nulos", 6, g),
                 num(f"{g}.cand.{g}1", "candidato", 100, g, f"{g}1")]
    nums += [num("P.blancos", "blancos", None, "P"), num("P.cand.P1", "candidato", None, "P", "P1")]  # P vacío
    svc.register_result(db, doc(db), result("CPCCS", "cpccs_2027_v1", numeric=nums))
    a = db.query(Acta).one()
    assert all(c.grupo != "P" for c in svc.active_campos(a))  # guardado pero no se pide
    assert any(c.grupo == "P" for c in a.campos)
    assert not any(f["rule_id"].endswith("_P") for f in a.validacion)
    a.dignidad.reglas_verificadas = True
    for c in svc.active_campos(a):
        svc.update_campo(db, c, "confirmar", None, None, "t")
    svc.confirm_acta(db, a, "t", None)
    g = {x["codigo"]: x for x in dashboard(db, db.info["pid"])["dignidades"]}["CPCCS"]
    assert {x["grupo"] for x in g["grupos"]} == {"M", "H"}


def test_votos_multiples_cpccs_hasta_3_marcas():
    from ocr.template_engine import ValidationRule
    from ocr.validation import evaluate
    r = ValidationRule(id="V", description="d", type="votos_multiples", terms=["M.cand.*"], target="T",
                       blancos="M.b", nulos="M.n", factor=3)
    base = {"T": 300, "M.b": 5, "M.n": 6}
    ok = evaluate([r], {**base, "M.cand.M1": 300, "M.cand.M2": 257})[0]
    assert ok["status"] == "ok"
    demasiados = evaluate([r], {**base, "M.cand.M1": 900})[0]  # 900 > 3 x 289
    assert demasiados["status"] == "falla" and "sobran" in demasiados["detail"]["mensaje"]
    pocos = evaluate([r], {**base, "M.cand.M1": 100})[0]  # 100 < 289 papeletas válidas
    assert pocos["status"] == "falla" and "faltan" in pocos["detail"]["mensaje"]


def test_paginas_sin_numero_con_distintas_filas_no_son_duplicadas(db):
    """Si el escaneo cortó 'Página X de Y', una página con otras candidaturas no debe tratarse como duplicada."""
    p1 = [num("total_sufragantes", "total_sufragantes", 116), num("UNICO.blancos", "blancos", 2, "UNICO"),
          num("UNICO.nulos", "nulos", 5, "UNICO"), num("UNICO.cand.JIMMYGARCES", "candidato", 43, "UNICO", "JIMMYGARCES")]
    p2 = [num("UNICO.cand.JAIMEGUEVARA", "candidato", 66, "UNICO", "JAIMEGUEVARA")]
    svc.register_result(db, doc(db), result("ALCALDE", "alcalde_2027_real_v1", numeric=p1))
    svc.register_result(db, doc(db), result("ALCALDE", "alcalde_2027_real_v1", numeric=p2))
    svc.register_result(db, doc(db), result("ALCALDE", "alcalde_2027_real_v1", numeric=[]))  # página de firmas
    acta = db.query(Acta).one()
    assert sorted(p.estado for p in acta.paginas) == ["procesada"] * 3
    vals, _ = svc.values_of(acta, confirmed_only=False)
    assert vals["UNICO.cand.JAIMEGUEVARA"] == 66 and vals["total_sufragantes"] == 116
    assert next(f for f in acta.validacion if f["rule_id"] == "ALC_SUMA")["status"] == "ok"


def test_identificacion_por_junta_y_genero(db):
    """El acta se identifica por junta + género; la parroquia solo separa parroquias claramente distintas."""
    def res_parr(parr, junta, gen, nums, codigo):
        r = result("ALCALDE", "alcalde_2027_real_v1", junta=junta, numeric=nums)
        r["ident"]["parroquia"] = {"value": parr}
        r["genero"] = gen
        r["acta_code"] = codigo
        return r
    a = [num("total_sufragantes", "total_sufragantes", 10), num("UNICO.blancos", "blancos", 1, "UNICO"),
         num("UNICO.nulos", "nulos", 1, "UNICO"), num("UNICO.cand.ANA", "candidato", 8, "UNICO", "ANA")]
    b = [num("UNICO.cand.LUIS", "candidato", 0, "UNICO", "LUIS")]
    svc.register_result(db, doc(db), res_parr("SAN SEBASTIAN", "0001", "M", a, "30324"))
    svc.register_result(db, doc(db), res_parr("SANSEBASTlAN", "1", "M", b, None))      # OCR distinto, misma junta
    svc.register_result(db, doc(db), res_parr("SAN JACINTO", "0001", "M", a[:1], "41111"))  # otra parroquia
    svc.register_result(db, doc(db), res_parr("SAN SEBASTIAN", "0001", "F", a[:1], "52222"))  # mismo número, femenina
    actas = db.query(Acta).order_by(Acta.id).all()
    assert len(actas) == 3
    assert {c.clave for c in actas[0].campos} >= {"UNICO.cand.ANA", "UNICO.cand.LUIS"}
    assert [(x.junta_numero, x.genero) for x in actas] == [("1", "M"), ("1", "M"), ("1", "F")]


def test_misma_junta_en_distintas_zonas_son_actas_distintas(db):
    """Ciudad grande: la 'junta 1 masculina' existe en cada zona; no se deben mezclar."""
    def r(zona, codigo, nums, parr="TARQUI"):
        x = result("ALCALDE", "alcalde_2027_real_v1", junta="0001", numeric=nums)
        x["ident"]["parroquia"] = {"value": parr}
        x["ident"]["zona"] = {"value": zona}
        x["genero"] = "M"
        x["acta_code"] = codigo
        return x
    a = [num("total_sufragantes", "total_sufragantes", 10), num("UNICO.blancos", "blancos", 1, "UNICO"),
         num("UNICO.nulos", "nulos", 1, "UNICO"), num("UNICO.cand.ANA", "candidato", 8, "UNICO", "ANA")]
    b = [num("UNICO.cand.LUIS", "candidato", 0, "UNICO", "LUIS")]
    svc.register_result(db, doc(db), r("ZONA 1", "110001", a))
    svc.register_result(db, doc(db), r("ZONA 2", "220001", a))        # misma junta, otra zona
    svc.register_result(db, doc(db), r("Z0NA 1", "10001", b))         # pág. 2 de la zona 1: OCR y código cortados
    svc.register_result(db, doc(db), r("ZONA 3", "330001", a))        # otra zona, mismos últimos 4 dígitos
    actas = db.query(Acta).order_by(Acta.id).all()
    assert len(actas) == 3
    assert {c.clave for c in actas[0].campos} >= {"UNICO.cand.ANA", "UNICO.cand.LUIS"}
    assert [x.zona for x in actas] == ["ZONA 1", "ZONA 2", "ZONA 3"]


def test_otra_copia_de_la_misma_acta_no_se_suma(db):
    """Copia del coordinador (3 páginas) y copia pública (1 página) de la misma junta: se cuenta una sola vez."""
    p1 = [num("total_sufragantes", "total_sufragantes", 10), num("UNICO.blancos", "blancos", 1, "UNICO"),
          num("UNICO.nulos", "nulos", 1, "UNICO"), num("UNICO.cand.ANA", "candidato", 5, "UNICO", "ANA")]
    p2 = [num("UNICO.cand.LUIS", "candidato", 3, "UNICO", "LUIS")]
    coord1 = result("ALCALDE", "alcalde_2027_real_v1", page=1, total=2, numeric=p1)
    coord2 = result("ALCALDE", "alcalde_2027_real_v1", page=2, total=2, numeric=p2)
    publica = result("ALCALDE", "alcalde_2027_v1", page=1, total=1, numeric=p1 + p2)
    for r in (coord1, coord2, publica):
        svc.register_result(db, doc(db), r)
    acta = db.query(Acta).one()
    assert sorted(p.estado for p in acta.paginas) == ["duplicada", "procesada", "procesada"]
    vals, _ = svc.values_of(acta, confirmed_only=False)
    assert vals["UNICO.cand.ANA"] == 5 and vals["UNICO.cand.LUIS"] == 3
    assert not any(i["code"] == "pagina_duplicada_con_diferencias" for i in acta.incidencias)
    publica2 = result("ALCALDE", "alcalde_2027_v1", page=1, total=1, numeric=p1[:3] + [num("UNICO.cand.ANA", "candidato", 6, "UNICO", "ANA")])
    svc.register_result(db, doc(db), publica2)
    db.refresh(acta)
    assert any(i["code"] == "pagina_duplicada_con_diferencias" for i in acta.incidencias)


def test_sugerencia_dos_casillas_corrige_la_suma():
    """Dos '3' leídos como '5' (sobran 4): el diagnóstico debe proponer ambos cambios a la vez, no empeorar la suma."""
    from ocr.validation import diagnose_sum
    vals = {"total": 10, "a": 5, "b": 5, "c": 4}
    info = {"total": [{"state": "digito", "conf": .99, "top3": [(0, .99)]}] * 2 + [{"state": "digito", "conf": .99, "top3": [(0, .99)]}],
            "a": [{"state": "digito", "conf": .99, "top3": [(0, .99)]}] * 2 + [{"state": "digito", "conf": .6, "top3": [(5, .6), (3, .3)]}],
            "b": [{"state": "digito", "conf": .99, "top3": [(0, .99)]}] * 2 + [{"state": "digito", "conf": .7, "top3": [(5, .7), (3, .2)]}],
            "c": [{"state": "digito", "conf": .99, "top3": [(0, .99)]}] * 3}
    out = diagnose_sum(["a", "b", "c"], "total", vals, info)
    pares = [s for s in out["sugerencias"] if "campos" in s]
    assert pares and sorted(pares[0]["campos"]) == ["a", "b"]
    for s in pares:  # toda sugerencia de pares debe hacer cuadrar la cuenta
        nuevo = dict(vals); nuevo[s["campo"]] = s["valor_sugerido"]; nuevo[s["segundo"]["campo"]] = s["segundo"]["valor_sugerido"]
        assert nuevo["a"] + nuevo["b"] + nuevo["c"] == nuevo["total"]


def _alcalde_mal_leida(db):
    """Fila con nombre ilegible ('XXX'), una candidatura que no se leyó y una fila basura."""
    nums = [num("total_sufragantes", "total_sufragantes", 100), num("UNICO.blancos", "blancos", 5, "UNICO"),
            num("UNICO.nulos", "nulos", 5, "UNICO"), num("UNICO.cand.ANA", "candidato", 60, "UNICO", "ANA"),
            num("UNICO.cand.XXX", "candidato", 10, "UNICO", "XXX"), num("UNICO.cand.SELLO", "candidato", 7, "UNICO", "SELLO")]
    svc.register_result(db, doc(db), result("ALCALDE", "alcalde_2027_v1", page=1, total=1, numeric=nums))
    return db.query(Acta).one()


def test_filas_manuales_asignar_agregar_descartar(db):
    acta = _alcalde_mal_leida(db)
    camp = {c.etiqueta: c for c in acta.campos if c.tipo == "candidato"}
    # la fila ilegible es en realidad de BETO; no se puede asignar a ANA (ya existe: se contaría dos veces)
    with pytest.raises(svc.ReviewError):
        svc.assign_candidate(db, camp["XXX"], "UNICO", "ANA", "ANA", "t")
    svc.assign_candidate(db, camp["XXX"], "UNICO", "BETO", "BETO", "t")
    assert camp["XXX"].clave == "UNICO.cand.BETO" and camp["XXX"].valor_reconocido == 10  # el valor no cambia
    # el resto de sello no es una candidatura: se descarta (no se borra) y deja de contar
    svc.discard_row(db, camp["SELLO"], "sello", "t")
    vals, _ = svc.values_of(acta, confirmed_only=False)
    assert "UNICO.cand.SELLO" not in vals and db.get(type(camp["SELLO"]), camp["SELLO"].id) is not None
    # CARLA no se leyó: se agrega a mano con lo escrito en el acta
    c = svc.add_row(db, acta, "candidato", "UNICO", None, "CARLA", 20, "t")
    assert c.clave == "UNICO.cand.CARLA" and c.valor_confirmado == 20 and c.valor_reconocido is None
    with pytest.raises(svc.ReviewError):  # no se puede agregar dos veces
        svc.add_row(db, acta, "candidato", "UNICO", "CARLA", "CARLA", 20, "t")
    vals, _ = svc.values_of(acta, confirmed_only=False)
    assert sum(v for k, v in vals.items() if ".cand." in k) + 10 == 100
    assert next(f for f in acta.validacion if f["rule_id"] == "ALC_SUMA")["status"] == "ok"
    # restaurar el descartado vuelve a contarlo; eliminar la fila manual la quita
    svc.discard_row(db, camp["SELLO"], None, "t", restaurar=True)
    assert "UNICO.cand.SELLO" in svc.values_of(acta, confirmed_only=False)[0]
    svc.discard_row(db, c, None, "t")
    db.refresh(acta)
    assert "UNICO.cand.CARLA" not in svc.values_of(acta, confirmed_only=False)[0]
    opts = {o["etiqueta"] for o in svc.candidate_options(db, acta)}
    assert {"BETO"} <= opts


def test_vaciar_y_eliminar_proceso(db):
    from app.models import Candidato, Campo, Junta, Pagina
    from app.services import procesos
    pid = db.info["pid"]
    _alcalde_mal_leida(db)
    p = db.get(Proceso, pid)
    p.nombre = "Colimes 2027"
    acta = db.query(Acta).one()
    db.add(Candidato(proceso_id=pid, dignidad_id=acta.dignidad_id, etiqueta="ANA", nombre="ANA"))
    db.flush()
    with pytest.raises(procesos.ProcesoError):  # hay que escribir el nombre
        procesos.vaciar(db, p, "otro", True, "t")
    r = procesos.vaciar(db, p, "colimes 2027", True, "t")  # volver a leer: quedan los documentos, pendientes
    assert r["actas_borradas"] == 1
    assert db.query(Acta).count() == 0 and db.query(Campo).count() == 0 and db.query(Pagina).count() == 0
    assert [d.estado for d in db.query(Documento).filter_by(proceso_id=pid)] == ["pendiente"]
    assert db.query(Candidato).filter_by(proceso_id=pid).count() == 1 and db.query(Junta).filter_by(proceso_id=pid).count() == 1
    procesos.vaciar(db, p, "Colimes 2027", False, "t")  # borrar: también los documentos
    assert db.query(Documento).filter_by(proceso_id=pid).count() == 0
    _alcalde_mal_leida(db)
    procesos.eliminar(db, p, "Colimes 2027", "t")
    db.flush()
    assert db.get(Proceso, pid) is None and db.query(Acta).count() == 0 and db.query(Candidato).count() == 0


def test_segmentar_por_parroquia_y_genero(db):
    """Colimes: 'junta 7 F' existe en la parroquia COLIMES y en SAN JACINTO (son actas distintas); un nombre leído
    con error de OCR ('C0LIMES') se unifica; el dashboard se puede filtrar y desglosa por parroquia y género."""
    def alc(parroquia, genero, a, b):
        r = result("ALCALDE", "alcalde_2027_v1", junta="7", page=1, total=1, numeric=[
            num("total_sufragantes", "total_sufragantes", a + b + 2), num("UNICO.blancos", "blancos", 1, "UNICO"),
            num("UNICO.nulos", "nulos", 1, "UNICO"), num("UNICO.cand.ANA", "candidato", a, "UNICO", "ANA"),
            num("UNICO.cand.BETO", "candidato", b, "UNICO", "BETO")])
        r["ident"] = {"provincia": {"value": "GUAYAS"}, "canton": {"value": "COLIMES"}, "parroquia": {"value": parroquia},
                      "zona": {"value": parroquia}}
        r["genero"], r["acta_code"] = genero, None
        svc.register_result(db, doc(db), r)
    alc("COLIMES", "F", 10, 20)
    alc("SAN JACINTO", "F", 30, 5)
    alc("C0LIMES", "M", 1, 2)  # error de OCR: es la parroquia COLIMES
    actas = db.query(Acta).all()
    assert len(actas) == 3 and sorted({a.parroquia for a in actas}) == ["COLIMES", "SAN JACINTO"]
    for a in actas:
        a.dignidad.reglas_verificadas = True
        for c in svc.active_campos(a):
            svc.update_campo(db, c, "confirmar", None, None, "t")
        svc.confirm_acta(db, a, "t", None)
    d = dashboard(db, db.info["pid"], filtros={"parroquia": "COLIMES"})
    alc_d = next(x for x in d["dignidades"] if x["codigo"] == "ALCALDE")
    assert alc_d["actas_confirmadas"] == 2 and {r["clave"]: r["votos"] for r in alc_d["resultados"]} == {"UNICO.cand.ANA": 11, "UNICO.cand.BETO": 22}
    d = dashboard(db, db.info["pid"], filtros={"genero": "F"})
    alc_d = next(x for x in d["dignidades"] if x["codigo"] == "ALCALDE")
    assert alc_d["actas_confirmadas"] == 2
    d = dashboard(db, db.info["pid"])
    segs = {(s["tipo"], s["valor"]): s for s in next(x for x in d["dignidades"] if x["codigo"] == "ALCALDE")["segmentos"]}
    assert segs[("parroquia", "SAN JACINTO")]["candidatos"]["UNICO.cand.ANA"] == 30
    assert segs[("genero", "M")]["actas"] == 1 and segs[("genero", "F")]["sufragantes"] == 32 + 37


@pytest.mark.parametrize("con_catalogo", [True, False])
def test_variantes_del_nombre_se_unifican(db, con_catalogo):
    """El nombre impreso leído con errores en distintas actas ("IWASHINGTONMENDOZA", "WASHINGT0NMENDOZA",
    "WASHINGTONMENDOZ") es la MISMA candidatura: una sola fila en resultados. Un nombre cortado ambiguo
    ("GUERRERO": Diana o Vicente) no se une a ninguno."""
    from app.models import Candidato, Dignidad
    pid = db.info["pid"]
    if con_catalogo:
        from app.services.actas import ensure_dignidad
        d = ensure_dignidad(db, pid, "ALCALDE")
        for i, n in [(1, "WASHINGTON MENDOZA"), (7, "DIANA GUERRERO"), (21, "VICENTE GUERRERO")]:
            db.add(Candidato(proceso_id=pid, dignidad_id=d.id, etiqueta=n.replace(" ", ""), nombre=f"{n} (lista {i})"))
        db.flush()

    def alc(junta, labels):
        nums = [num("total_sufragantes", "total_sufragantes", 10 * len(labels) + 2), num("UNICO.blancos", "blancos", 1, "UNICO"),
                num("UNICO.nulos", "nulos", 1, "UNICO")]
        for lab, printed in labels:
            n = num(f"UNICO.cand.{lab}", "candidato", 10, "UNICO", lab)
            n["label_source"], n["candidate_name"] = "nombre_impreso", printed
            nums.append(n)
        svc.register_result(db, doc(db), result("ALCALDE", "alcalde_2027_v1", junta=junta, page=1, total=1, numeric=nums))
    alc("11", [("WASHINGTONMENDOZA", "WASHINGTON MENDOZA"), ("DIANAGUERRERO", "DIANA GUERRERO"), ("VICENTEGUERRERO", "VICENTE GUERRERO")])
    alc("12", [("IWASHINGTONMENDOZA", "IWASHINGTON MENDOZA"), ("DIANAGUERRER0", "DIANA GUERRER0")])
    alc("13", [("WASHINGT0NMENDOZA", "WASHINGT0N MENDOZA"), ("VICENTEGUERRERO", "21 · VICENTE GUERRERO")])
    alc("14", [("WASHINGTONMENDOZ", "WASHINGTON MENDOZ"), ("GUERRERO", "GUERRERO")])
    claves = {c.clave for a in db.query(Acta).all() for c in a.campos if c.tipo == "candidato"}
    assert claves == {"UNICO.cand.WASHINGTONMENDOZA", "UNICO.cand.DIANAGUERRERO", "UNICO.cand.VICENTEGUERRERO", "UNICO.cand.GUERRERO"}
    if con_catalogo:
        assert all(c.candidato_id for a in db.query(Acta).all() for c in a.campos if c.tipo == "candidato" and c.etiqueta != "GUERRERO")
        opts = [o["etiqueta"] for o in svc.candidate_options(db, db.query(Acta).first())]
        assert opts.count("WASHINGTONMENDOZA") == 1 and not any("WASHINGT0N" in o or o.startswith("IWASH") for o in opts)


def test_relink_unifica_actas_ya_cargadas(db):
    """Actas cargadas antes con variantes: al cargar el catálogo (o al iniciar) quedan unificadas."""
    from app.models import Candidato
    nums = [num("total_sufragantes", "total_sufragantes", 12), num("UNICO.cand.IWASHINGTONMENDOZA", "candidato", 10, "UNICO", "IWASHINGTONMENDOZA")]
    nums[1]["label_source"] = "nombre_impreso"
    svc.register_result(db, doc(db), result("ALCALDE", "alcalde_2027_v1", junta="15", page=1, total=1, numeric=nums))
    a = db.query(Acta).one()
    assert any(c.clave == "UNICO.cand.IWASHINGTONMENDOZA" for c in a.campos)
    db.add(Candidato(proceso_id=db.info["pid"], dignidad_id=a.dignidad_id, etiqueta="WASHINGTONMENDOZA", nombre="WASHINGTON MENDOZA (lista 1)"))
    db.flush()
    assert svc.relink_acta(db, a) == 1
    assert any(c.clave == "UNICO.cand.WASHINGTONMENDOZA" and c.candidato_id for c in a.campos)


def test_pagina_duplicada_de_acta_confirmada_se_puede_corregir(db, tmp_path):
    """Junta 22 F mal leída como 21 F: queda como duplicada de la 21 (ya confirmada). Con números distintos la
    21 se reabre (no se ocultan votos) y, al corregir la identificación, la página pasa a su propia acta CON
    sus valores (recuperados de la lectura original)."""
    import json
    def alc(a, b):
        return [num("total_sufragantes", "total_sufragantes", a + b + 2), num("UNICO.blancos", "blancos", 1, "UNICO"),
                num("UNICO.nulos", "nulos", 1, "UNICO"), num("UNICO.cand.ANA", "candidato", a, "UNICO", "ANA"),
                num("UNICO.cand.BETO", "candidato", b, "UNICO", "BETO")]
    svc.register_result(db, doc(db), result("ALCALDE", "alcalde_2027_v1", junta="21", page=1, total=1, numeric=alc(10, 20)))
    a21 = db.query(Acta).one()
    a21.dignidad.reglas_verificadas = True
    for c in svc.active_campos(a21):
        svc.update_campo(db, c, "confirmar", None, None, "t")
    svc.confirm_acta(db, a21, "t", None)
    r = result("ALCALDE", "alcalde_2027_v1", junta="21", page=1, total=1, numeric=alc(40, 5))
    jp = tmp_path / "r.json"
    jp.write_text(json.dumps(r))
    r["_json_path"] = str(jp)
    pag = svc.register_result(db, doc(db), r)
    assert pag.estado == "duplicada" and a21.estado == "requiere_revision"  # reabierta: hay números distintos
    nueva = svc.update_pagina_ident(db, pag, {"junta": "22"}, "t")
    assert nueva.id != a21.id and nueva.junta_numero == "22"
    vals, _ = svc.values_of(nueva, confirmed_only=False)
    assert vals["UNICO.cand.ANA"] == 40 and vals["total_sufragantes"] == 47
    db.refresh(a21)
    assert not any(i["code"] == "pagina_duplicada_con_diferencias" for i in a21.incidencias)


def test_reporte_actas_con_suma_que_no_cuadra(db):
    """Reporte de sumas: acta confirmada tal como está escrita (no cuadra), acta pendiente que no cuadra, y acta
    que solo fallaba por la lectura (corregida); la que cuadra desde el inicio no aparece."""
    from app.services.data_io import inconsistencias_suma, report_xlsx
    def alc(junta, total, a, b):
        svc.register_result(db, doc(db), result("ALCALDE", "alcalde_2027_v1", junta=junta, page=1, total=1, numeric=[
            num("total_sufragantes", "total_sufragantes", total), num("UNICO.blancos", "blancos", 1, "UNICO"),
            num("UNICO.nulos", "nulos", 1, "UNICO"), num("UNICO.cand.ANA", "candidato", a, "UNICO", "ANA"),
            num("UNICO.cand.BETO", "candidato", b, "UNICO", "BETO")]))
        return db.query(Acta).filter_by(junta_numero=svc.junta_num(junta)).one()
    def confirmar(acta, motivo=None, corr=None):
        acta.dignidad.reglas_verificadas = True
        for c in svc.active_campos(acta):
            if corr and c.clave in corr:
                svc.update_campo(db, c, "corregir", corr[c.clave], "lectura", "t")
            else:
                svc.update_campo(db, c, "confirmar", None, None, "t")
        svc.confirm_acta(db, acta, "t", motivo)
    confirmar(alc("31", 50, 20, 25), "el acta dice 50 pero suman 47")   # escrita así
    alc("32", 40, 30, 5)                                                   # pendiente
    confirmar(alc("33", 30, 18, 20), corr={"UNICO.cand.BETO": 10})        # leído 20, era 10
    confirmar(alc("34", 22, 10, 10))                                       # cuadra: no aparece
    svc.register_result(db, doc(db), result("ALCALDE", "alcalde_2027_v1", junta="35", page=1, total=1, numeric=[
        num("total_sufragantes", "total_sufragantes", 9), num("UNICO.blancos", "blancos", None, "UNICO"),
        num("UNICO.nulos", "nulos", 1, "UNICO"), num("UNICO.cand.ANA", "candidato", 8, "UNICO", "ANA")]))
    r = {x["junta"]: x for x in inconsistencias_suma(db, db.info["pid"])}
    assert set(r) == {"31", "32", "33", "35"}
    assert r["35"]["tipo"] == "incompleta" and "blancos" in r["35"]["detalle"]
    assert r["31"]["tipo"] == "escrita" and r["31"]["diferencia"] == -3 and "suman 47" in r["31"]["observacion"]
    assert r["32"]["tipo"] == "pendiente" and r["32"]["detalle"] == "faltan 3"
    assert r["33"]["tipo"] == "lectura" and "20 → 10" in r["33"]["correcciones"]
    assert report_xlsx(db, db.info["pid"], "suma")[:2] == b"PK"


def test_numero_de_junta_entero_y_faltantes_por_lugar(db):
    """'0001', '001', '01' y '1' son la misma junta (se guarda '1'). Por parroquia/zona/género se listan las
    juntas que faltan: con padrón generado (N femeninas, M masculinas) o, sin padrón, por huecos en la numeración."""
    from app.services.common import junta_num
    from app.services.data_io import dashboard, generar_padron
    assert {junta_num(x) for x in ("0001", "001", "01", "1", "JUNTA N° 0001")} == {"1"}
    def alc(par, junta, gen):
        nums = [num("total_sufragantes", "total_sufragantes", 4), num("UNICO.blancos", "blancos", 1, "UNICO"),
                num("UNICO.nulos", "nulos", 1, "UNICO"), num("UNICO.cand.ANA", "candidato", 2, "UNICO", "ANA")]
        r = result("ALCALDE", "alcalde_2027_v1", junta=junta, page=1, total=1, numeric=nums)
        r["ident"] = {"provincia": {"value": "GUAYAS"}, "canton": {"value": "COLIMES"}, "parroquia": {"value": par}, "zona": {"value": par}}
        r["genero"], r["acta_code"] = gen, None
        svc.register_result(db, doc(db), r)
    alc("SAN JACINTO", "0001", "F"); alc("SAN JACINTO", "02", "F"); alc("SAN JACINTO", "4", "F")
    alc("SAN JACINTO", "001", "F")  # la misma junta 1 otra vez: duplicada, no otra acta
    alc("COLIMES", "0001", "M")
    assert db.query(Acta).filter_by(parroquia="SAN JACINTO").count() == 3
    lug = {(x["parroquia"], x["genero"]): x for x in dashboard(db, db.info["pid"])["lugares"]}
    sj = lug[("SAN JACINTO", "F")]
    assert sj["fuente"] == "numeracion" and sj["dignidades"]["ALCALDE"]["recibidas"] == ["1", "2", "4"]
    assert sj["dignidades"]["ALCALDE"]["faltan"] == ["3"]
    generar_padron(db, db.info["pid"], "GUAYAS", "COLIMES", "SAN JACINTO", "SAN JACINTO", 5, 0, ["ALCALDE"])
    lug = {(x["parroquia"], x["genero"]): x for x in dashboard(db, db.info["pid"])["lugares"]}
    sj = lug[("SAN JACINTO", "F")]
    assert sj["fuente"] == "padron" and sj["esperadas"] == 5 and sj["dignidades"]["ALCALDE"]["faltan"] == ["3", "5"]
    assert lug[("COLIMES", "M")]["dignidades"]["ALCALDE"]["faltan"] == []


def test_migracion_numeros_de_junta_con_ceros(db):
    svc.register_result(db, doc(db), result("ALCALDE", "alcalde_2027_v1", junta="9", page=1, total=1,
                                            numeric=[num("total_sufragantes", "total_sufragantes", 3)]))
    a = db.query(Acta).one()
    a.junta_numero, a.clave = "009", a.clave.replace("|9|", "|009|")   # como quedaba en bases anteriores
    db.flush()
    assert svc.normalize_junta_numbers(db) >= 1
    assert a.junta_numero == "9" and "|9|" in a.clave
    svc.register_result(db, doc(db), result("ALCALDE", "alcalde_2027_v1", junta="0009", page=1, total=1,
                                            numeric=[num("total_sufragantes", "total_sufragantes", 3)]))
    assert db.query(Acta).count() == 1  # la nueva lectura cae en la misma acta


def test_padron_parcial_no_reemplaza_total_del_proceso(db):
    """Padrón cargado solo para una parroquia (7 juntas) y el proceso espera 51: se usa 51 y se avisa."""
    from app.services.data_io import dashboard, generar_padron
    pid = db.info["pid"]
    db.get(Proceso, pid).juntas_esperadas = 51
    svc.ensure_dignidad(db, pid, "ALCALDE")
    db.query(__import__("app.models", fromlist=["Junta"]).Junta).filter_by(proceso_id=pid).delete()
    generar_padron(db, pid, "GUAYAS", "COLIMES", "SAN JACINTO", "SAN JACINTO", 4, 3, ["ALCALDE"])
    alc = next(x for x in dashboard(db, pid)["dignidades"] if x["codigo"] == "ALCALDE")
    assert alc["actas_esperadas"] == 51 and alc["fuente_esperadas"] == "proceso"
    assert any("faltan parroquias" in a for a in alc["avisos"])
    alc = next(x for x in dashboard(db, pid, filtros={"parroquia": "SAN JACINTO"})["dignidades"] if x["codigo"] == "ALCALDE")
    assert alc["actas_esperadas"] == 7


def test_reporte_candidatos_no_detectados(db):
    from app.models import Candidato
    from app.services.data_io import inconsistencias_suma
    pid = db.info["pid"]
    d = svc.ensure_dignidad(db, pid, "ALCALDE")
    for i, n in [(1, "WASHINGTON MENDOZA"), (6, "ALEX QUINTO"), (7, "DIANA GUERRERO"), (21, "VICENTE GUERRERO")]:
        db.add(Candidato(proceso_id=pid, dignidad_id=d.id, etiqueta=n.replace(" ", ""), nombre=f"{n} (lista {i})"))
    db.flush()
    acta = _alcalde_mal_leida(db)  # filas ANA (no está en el catálogo), XXX (ilegible), SELLO (basura)
    camp = {c.etiqueta: c for c in acta.campos if c.tipo == "candidato"}
    svc.assign_candidate(db, camp["XXX"], "UNICO", "ALEXQUINTO", "ALEX QUINTO (lista 6)", "t")
    svc.discard_row(db, camp["SELLO"], "sello", "t")
    svc.add_row(db, acta, "candidato", "UNICO", "DIANAGUERRERO", "DIANA GUERRERO (lista 7)", 20, "t")
    r = [x for x in inconsistencias_suma(db, pid) if x["tipo"] == "candidatos"]
    assert len(r) == 1
    t = r[0]["detalle"]
    assert "asignados a mano: ALEX QUINTO" in t and "agregados a mano: DIANA GUERRERO (20)" in t
    assert "filas descartadas: SELLO" in t and "sin reconocer: ANA" in t
    assert "sin fila en el acta: WASHINGTON MENDOZA, VICENTE GUERRERO" in t
