"""Lógica central de actas: registro de resultados del OCR, agrupación multipágina,
duplicados, validación, revisión y confirmación.

Reglas de integridad:
- Una página duplicada nunca aporta campos (no se cuenta dos veces).
- Total, blancos y nulos repetidos entre páginas se comparan; si difieren, el acta va a revisión.
- Ningún valor se modifica automáticamente; solo la persona revisora confirma o corrige.
- Solo las actas confirmadas entran al consolidado.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ocr.validation import evaluate, summarize

from ..models import Acta, Campo, Candidato, Dignidad, Documento, GrupoElectoral, HistorialCampo, Junta, Pagina
from .common import audit, compact, genero_code, junta_num, norm, similar
from .engine import template_for

SHARED_KINDS = {"total_sufragantes", "blancos", "nulos"}


# ----------------------------------------------------------------------------- catálogo

def ensure_dignidad(db: Session, proceso_id: int, codigo: str) -> Dignidad:
    d = db.scalar(select(Dignidad).where(Dignidad.proceso_id == proceso_id, Dignidad.codigo == codigo))
    if d:
        return d
    t = template_for(codigo)
    d = Dignidad(proceso_id=proceso_id, codigo=codigo, nombre=t.dignidad_nombre if t else codigo,
                 tipo=t.tipo_eleccion if t else "unipersonal", plantilla_id=t.id if t else None,
                 ambito="nacional" if codigo == "CPCCS" else "canton",
                 orden={"ALCALDE": 0, "CONCEJALES": 1, "CPCCS": 2}.get(codigo, 9))
    db.add(d)
    db.flush()
    for i, g in enumerate(t.groups if t else []):
        db.add(GrupoElectoral(dignidad_id=d.id, codigo=g.code, nombre=g.name, orden=i,
                              ignorar=(codigo == "CPCCS" and g.code == "P")))
    audit(db, "dignidad", d.id, "creada_automaticamente", {"codigo": codigo})
    return d


def find_junta(db: Session, proceso_id: int, ident: dict) -> Optional[Junta]:
    num = junta_num(ident.get("junta"))
    gen = genero_code(ident.get("genero"))
    if not num:
        return None
    q = select(Junta).where(Junta.proceso_id == proceso_id, Junta.numero == num)
    if gen:
        q = q.where(Junta.genero == gen)
    best, score = None, 0.0
    for j in db.scalars(q):
        s = (similar(j.provincia, ident.get("provincia")) + similar(j.canton, ident.get("canton")) +
             2 * similar(j.parroquia, ident.get("parroquia")) +
             (similar(j.zona, ident.get("zona")) if j.zona and ident.get("zona") else 0.8)) / 5
        if s > score:
            best, score = j, s
    return best if score >= 0.85 else None


def match_candidato(db: Session, acta: Acta, grupo: Optional[str], etiqueta: Optional[str]) -> Optional[Candidato]:
    if not etiqueta or not acta.dignidad_id:
        return None
    allc = db.scalars(select(Candidato).where(Candidato.dignidad_id == acta.dignidad_id,
                                              Candidato.grupo_codigo == (grupo or "UNICO"))).all()
    cands = [c for c in allc if c.etiqueta == etiqueta]
    if not cands and len(etiqueta) >= 8:  # nombre impreso leído con algún error de OCR
        scored = sorted(((similar(c.etiqueta, etiqueta), c) for c in allc), key=lambda t: -t[0])
        cands = [c for sc, c in scored if sc >= 0.88][:1]
    for c in cands:  # el ámbito territorial debe coincidir (p. ej. la lista A de Quito no es la de Guayaquil)
        ok = all(not getattr(c, f) or compact(getattr(c, f)) == compact(getattr(acta, f))
                 for f in ("provincia", "canton", "circunscripcion", "parroquia"))
        if ok:
            return c
    return None


# ----------------------------------------------------------------------------- registro

def _acta_key(dig: str, ident: dict) -> Optional[str]:
    """Clave del acta: dignidad + número de junta + género, más parroquia y zona (en ciudades grandes la
    "junta 1 masculina" existe en cada zona/recinto)."""
    if not ident.get("junta") or not ident.get("genero"):
        return None
    return "|".join([dig, ident["junta"], ident["genero"], compact(ident.get("parroquia")), compact(ident.get("zona"))])


def same_place(a: Optional[str], b: Optional[str], min_sim: float = 0.75) -> bool:
    """¿Mismo lugar (parroquia o zona) tolerando errores de OCR? Si alguno no se leyó, no se descarta.
    Los números deben coincidir exactamente: "ZONA 1" y "ZONA 2" son lugares distintos."""
    if not a or not b:
        return True
    # solo números sueltos: en "Z0NA 1" el 0 es una O mal leída, no parte del número de zona
    da, db_ = re.findall(r"(?<![A-Za-z])\d+(?![A-Za-z])", a), re.findall(r"(?<![A-Za-z])\d+(?![A-Za-z])", b)
    if da and db_ and [int(x) for x in da] != [int(x) for x in db_]:
        return False
    return similar(a, b) >= min_sim


def canonical_place(db: Session, proceso_id: int, field: str, value: Optional[str]) -> Optional[str]:
    """Si el lugar leído es casi igual (error de OCR) a uno ya registrado en el proceso, usa el registrado, para
    que los resultados por parroquia/zona no se partan en variantes del mismo nombre. Lugares distintos
    ("COLIMES" y "SAN JACINTO", "ZONA 1" y "ZONA 2") nunca se mezclan."""
    if not value:
        return value
    col = getattr(Acta, field)
    rows = db.execute(select(col, func.count()).where(Acta.proceso_id == proceso_id, col.is_not(None)).group_by(col)).all()
    best, score = None, 0.0
    for v, n in rows:
        if not v or v == value:
            if v == value:
                return value
            continue
        if not same_place(value, v, 0.8):
            continue
        sc = similar(value, v) + min(n, 50) / 1000  # a igual parecido, el más usado
        if sc > score:
            best, score = v, sc
    return best or value


def _find_acta(db: Session, proceso_id: int, dig: str, ident: dict, codigo: Optional[str]) -> Optional[Acta]:
    """Busca el acta de la misma dignidad, junta y género en la misma parroquia y zona.

    - Código de acta idéntico: es la misma acta.
    - Código parcial (escaneo cortado, p. ej. "8682" de "38682"): misma acta solo si el lugar coincide.
    - Sin código: junta + género + parroquia + zona (tolerando errores de lectura)."""
    if not ident.get("junta") or not ident.get("genero"):
        return None
    cands = db.scalars(select(Acta).where(Acta.proceso_id == proceso_id, Acta.dignidad_codigo == dig,
                                          Acta.junta_numero == ident["junta"], Acta.genero == ident["genero"])).all()
    place_ok = [a for a in cands if same_place(ident.get("parroquia"), a.parroquia) and same_place(ident.get("zona"), a.zona)]
    if codigo:
        for a in cands:
            if a.codigo_acta and a.codigo_acta == codigo:
                return a
        for a in place_ok:
            if a.codigo_acta and min(len(codigo), len(a.codigo_acta)) >= 4 and (
                    a.codigo_acta.endswith(codigo) or codigo.endswith(a.codigo_acta)):
                return a
        # códigos completos distintos y legibles: son actas distintas aunque coincidan junta y lugar
        place_ok = [a for a in place_ok if not (a.codigo_acta and len(a.codigo_acta) >= 5 and len(codigo) >= 5)]
    return place_ok[0] if place_ok else None


def _canonical_keys(db: Session, acta: Acta) -> set:
    """Etiquetas de candidaturas (por nombre impreso) ya registradas en la misma dignidad y cantón."""
    rows = db.execute(select(Campo.etiqueta).join(Acta, Campo.acta_id == Acta.id).where(
        Acta.proceso_id == acta.proceso_id, Acta.dignidad_codigo == acta.dignidad_codigo, Acta.canton == acta.canton,
        Campo.tipo == "candidato", Campo.etiqueta_fuente.in_(("nombre_impreso", "manual")))).scalars().all()
    return {r for r in rows if r}


def _label_score(label: str, target: str) -> float:
    """Parecido entre una etiqueta leída y una conocida (ambas compactas): tolera letras mal leídas,
    un carácter pegado ("IWASHINGTONMENDOZA") y nombres cortados ("WASHINGTONMENDOZ", "WASHINGTON")."""
    if not label or not target:
        return 0.0
    if label == target:
        return 1.0
    sc = similar(label, target)
    short, long_ = sorted((label, target), key=len)
    if len(short) >= 6 and short in long_:
        sc = max(sc, 0.9 if len(short) >= 0.5 * len(long_) else 0.86)
    return sc


def _list_number(text: Optional[str]) -> Optional[str]:
    m = re.match(r"\s*(\d{1,3})\b", text or "")
    return str(int(m.group(1))) if m else None


def _cand_list_number(c: Candidato) -> Optional[str]:
    m = re.search(r"lista\s*(\d{1,3})", c.nombre or "", re.I)
    if m:
        return str(int(m.group(1)))
    if c.organizacion and c.organizacion.lista and str(c.organizacion.lista).strip().isdigit():
        return str(int(c.organizacion.lista))
    return None


def _scope_candidates(db: Session, acta: Acta, grupo: Optional[str]) -> list[Candidato]:
    if not acta.dignidad_id:
        return []
    allc = db.scalars(select(Candidato).where(Candidato.dignidad_id == acta.dignidad_id,
                                              Candidato.grupo_codigo == (grupo or "UNICO"))).all()
    return [c for c in allc if all(not getattr(c, f) or compact(getattr(c, f)) == compact(getattr(acta, f))
                                   for f in ("provincia", "canton", "circunscripcion", "parroquia"))]


def resolve_candidate(db: Session, acta: Acta, grupo: Optional[str], label: Optional[str],
                      printed: Optional[str] = None) -> Optional[Candidato]:
    """Candidato del catálogo al que corresponde una fila: por su etiqueta, por el nombre impreso (aunque el
    OCR lo haya leído con errores) o por el número de lista. Solo si la coincidencia es clara y única."""
    cands = _scope_candidates(db, acta, grupo)
    if not cands or not (label or printed):
        return None
    lab = compact(label or "").upper()
    pr = compact(re.sub(r"^\s*\d+\s*[·.\-]?", "", printed or "")).upper()
    lnum = _list_number(printed) or (lab if lab.isdigit() else None)
    scored = []
    for c in cands:
        names = {c.etiqueta.upper(), compact(re.sub(r"\(.*?\)", "", c.nombre or "")).upper()}
        sc = max([_label_score(lab, n) for n in names] + [_label_score(pr, n) for n in names if pr])
        if lnum and _cand_list_number(c) == lnum and (lab.isdigit() or sc >= 0.6):
            sc = max(sc, 0.95)
        scored.append((sc, c))
    scored.sort(key=lambda t: -t[0])
    best_sc, best = scored[0]
    second = scored[1][0] if len(scored) > 1 else 0.0
    return best if best_sc >= 0.85 and best_sc - second >= 0.05 else None


def _canonical_label(label: str, existing: set) -> str:
    """Si el nombre leído es casi igual (OCR) a uno ya registrado, usa el registrado."""
    if label in existing or len(label) < 6:
        return label
    scored = sorted(((_label_score(label, e), len(e), e) for e in existing), reverse=True)
    if not scored or scored[0][0] < 0.86:
        return label
    # debe ser claramente uno solo ("GUERRERO" sirve para DIANA y para VICENTE GUERRERO: no se une)
    rivals = [e for sc, _, e in scored[1:] if sc >= scored[0][0] - 0.05 and not (e in scored[0][2] or scored[0][2] in e)]
    return label if rivals else scored[0][2]


def register_result(db: Session, doc: Documento, data: dict) -> Pagina:
    pag = Pagina(documento_id=doc.id, page_index=data.get("page_index", 0), sub_index=data.get("sub_index", 0))
    db.add(pag)
    if data.get("status") == "error":
        pag.estado, pag.error = "error", data.get("error")
        db.flush()
        return pag
    if data.get("status") in ("ignorada", "no_soportada"):  # otra dignidad o formato sin plantilla: no se suma
        pag.estado, pag.error = data["status"], data.get("motivo")
        pag.imagen_original = (data.get("images") or {}).get("original")
        pag.imagen_normalizada = (data.get("images") or {}).get("normalized")
        db.flush()
        return pag
    imgs = data.get("images", {})
    pag.imagen_original, pag.imagen_normalizada, pag.imagen_diagnostico = (imgs.get("original"), imgs.get("normalized"),
                                                                           imgs.get("diagnostic"))
    pag.resultado_json = data.get("_json_path")
    pag.plantilla_id = data["template"]["id"]
    pag.dignidad_codigo = data["template"]["dignidad"]
    pag.confianza_plantilla = data["template"]["ranking"][0]["score"]
    pag.rotacion = data.get("rotation", 0)
    page = data.get("page") or {}
    pag.flags = data.get("flags", [])
    pag.pagina_num, pag.paginas_total = page.get("page"), page.get("total")
    if pag.pagina_num is None and any(n.get("kind") == "total_sufragantes" for n in data.get("numeric", [])):
        # el número de página no se leyó, pero el total de sufragantes solo está en la página 1
        pag.pagina_num = 1
        pag.flags = list(data.get("flags", [])) + ["pagina_inferida"]
    pag.codigo_acta = data.get("acta_code")
    raw = {k: (v or {}).get("value") for k, v in data.get("ident", {}).items()}
    ident = {"provincia": raw.get("provincia"), "canton": raw.get("canton"), "circunscripcion": raw.get("circunscripcion"),
             "parroquia": raw.get("parroquia"), "zona": raw.get("zona"), "junta": junta_num(data.get("junta_numero")),
             "genero": data.get("genero")}
    pag.ident = ident
    pag.estado = data.get("status", "procesada")
    db.flush()
    assign_to_acta(db, doc.proceso_id, pag, data.get("numeric", []))
    return pag


def assign_to_acta(db: Session, proceso_id: int, pag: Pagina, numeric: list[dict]) -> Acta:
    dig = ensure_dignidad(db, proceso_id, pag.dignidad_codigo)
    if pag.plantilla_id and dig.plantilla_id != pag.plantilla_id:
        dig.plantilla_id = pag.plantilla_id  # la dignidad muestra las reglas del formato que realmente llega
    ident = dict(pag.ident)
    junta = find_junta(db, proceso_id, ident)
    if junta:  # nombres canónicos del padrón
        ident.update(provincia=junta.provincia, canton=junta.canton, parroquia=junta.parroquia, zona=junta.zona,
                     junta=junta.numero, genero=junta.genero, circunscripcion=junta.circunscripcion or ident.get("circunscripcion"))
    else:  # sin padrón: unificar con los nombres de lugar ya registrados ("C0LIMES" → "COLIMES")
        for f in ("provincia", "canton", "parroquia", "zona"):
            ident[f] = canonical_place(db, proceso_id, f, ident.get(f))
    acta = _find_acta(db, proceso_id, dig.codigo, ident, pag.codigo_acta)
    key = acta.clave if acta is not None else (
        _acta_key(dig.codigo, ident) or f"{dig.codigo}|SIN_IDENTIFICAR|doc{pag.documento_id}|p{pag.page_index}|a{pag.sub_index}")
    if acta is None:
        acta = Acta(proceso_id=proceso_id, dignidad_id=dig.id, dignidad_codigo=dig.codigo, clave=key,
                    junta_id=junta.id if junta else None, codigo_acta=pag.codigo_acta,
                    provincia=ident.get("provincia"), canton=ident.get("canton"),
                    circunscripcion=ident.get("circunscripcion"), parroquia=ident.get("parroquia"),
                    zona=ident.get("zona"), junta_numero=ident.get("junta"), genero=ident.get("genero"))
        db.add(acta)
        db.flush()
    pag.acta_id = acta.id
    # ¿página duplicada? (mismo número de página, o acta de una sola página ya registrada)
    others = [p for p in acta.paginas if p.id != pag.id and p.estado not in ("duplicada", "error")]
    new_keys = {n["key"] for n in numeric}

    def same_page(p: Pagina) -> bool:
        if p.pagina_num is not None and pag.pagina_num is not None:
            return p.pagina_num == pag.pagina_num
        # sin número de página (p. ej. el escaneo cortó "Página X de Y"): es la misma página solo si
        # contiene las mismas filas; una página con otras candidaturas o sin votos (firmas) es OTRA página
        old_keys = {c.clave for c in acta.campos if c.pagina_id == p.id}
        if not new_keys or not old_keys:
            return False
        return len(new_keys & old_keys) >= 0.6 * min(len(new_keys), len(old_keys))

    # otra COPIA de la misma acta (p. ej. copia del coordinador ya registrada y llega la copia pública, que
    # tiene otro formato): no se suma; se comparan los valores que aparecen en ambas
    tpl_family = {p.plantilla_id for p in others if p.plantilla_id}
    if tpl_family and pag.plantilla_id and pag.plantilla_id not in tpl_family:
        pag.estado, pag.duplicada_de = "duplicada", next(iter(others)).id
        prev = {c.clave: c.valor_confirmado if c.valor_confirmado is not None else c.valor_reconocido
                for c in active_campos(acta)}
        diffs = {n["key"]: [prev[n["key"]], n["value"]] for n in numeric
                 if n["key"] in prev and n["value"] is not None and prev[n["key"]] is not None and prev[n["key"]] != n["value"]}
        if diffs:
            acta.incidencias = list(acta.incidencias or []) + [
                {"code": "pagina_duplicada_con_diferencias", "pagina_id": pag.id, "otra_copia": True, "diferencias": diffs}]
            _reopen_on_conflict(db, acta, pag)
        audit(db, "pagina", pag.id, "otra_copia_de_la_misma_acta", {"acta": acta.id, "diferencias": diffs})
        recompute(db, acta)
        return acta
    dup = next((p for p in others if same_page(p)), None)
    if dup is not None:
        pag.estado, pag.duplicada_de = "duplicada", dup.id
        same_file = dup.documento.sha256 == pag.documento.sha256
        prev = {c.clave: c.valor_reconocido for c in acta.campos if c.pagina_id == dup.id}
        new = {n["key"]: n["value"] for n in numeric}
        if not same_file and prev != new:
            acta.incidencias = list(acta.incidencias or []) + [
                {"code": "pagina_duplicada_con_diferencias", "pagina_id": pag.id, "duplicada_de": dup.id}]
            _reopen_on_conflict(db, acta, pag)
        audit(db, "pagina", pag.id, "duplicada", {"de": dup.id, "acta": acta.id})
        recompute(db, acta)
        return acta
    canon = _canonical_keys(db, acta)
    for n in numeric:
        cand = None
        if n.get("kind") == "candidato" and n.get("label_source") != "manual":
            cand = resolve_candidate(db, acta, n.get("group"), n.get("label"), n.get("candidate_name"))
            lab = cand.etiqueta if cand else (_canonical_label(n["label"], canon)  # unifica variantes de OCR
                                              if n.get("label_source") == "nombre_impreso" and n.get("label") else n.get("label"))
            if lab and lab != n.get("label"):
                n = {**n, "label": lab, "key": f"{n.get('group') or 'UNICO'}.cand.{lab}",
                     "flags": list(n.get("flags", [])) + ["nombre_unificado"]}
            if lab and n.get("label_source") == "nombre_impreso":
                canon.add(lab)
        c = Campo(acta_id=acta.id, pagina_id=pag.id, clave=n["key"], tipo=n["kind"], grupo=n.get("group"),
                  etiqueta=n.get("label"), etiqueta_fuente=n.get("label_source"), nombre_impreso=n.get("candidate_name"),
                  raw=n.get("raw"), valor_reconocido=n.get("value"), valor_sugerido=n.get("suggested_value"),
                  confianza=n.get("conf") or 0.0, region_texto=n.get("region_text"), consenso=n.get("consensus"),
                  digitos=n.get("digits", []), bbox=n.get("box_norm"), recorte=n.get("crop_path"),
                  flags=n.get("flags", []))
        if c.tipo == "candidato" and cand is None:
            cand = match_candidato(db, acta, c.grupo, c.etiqueta)
        c.candidato_id = cand.id if cand else None
        db.add(c)
    db.flush()
    db.refresh(acta)
    _drop_empty_repeats(acta)
    recompute(db, acta)
    return acta


def _reopen_on_conflict(db: Session, acta: Acta, pag: Pagina) -> None:
    """Llegó otra página/copia de una junta YA CONFIRMADA con números distintos: puede ser otra junta mal
    identificada (votos que no se están contando) o un error de lectura. Se reabre para que alguien lo mire."""
    if acta.estado == "confirmada":
        acta.estado = "requiere_revision"
        acta.confirmada_en = acta.confirmada_por = None
        audit(db, "acta", acta.id, "reabierta_automaticamente",
              {"motivo": "llegó otra página de la misma junta con valores distintos", "pagina": pag.id})


def _drop_empty_repeats(acta: Acta) -> None:
    """Si en la MISMA página una candidatura aparece dos veces y una de esas filas está vacía (un trozo de texto
    leído como fila aparte), la vacía se descarta (reversible): no tiene votos que perder."""
    by: dict[tuple, list[Campo]] = {}
    for c in active_campos(acta):
        if c.tipo == "candidato":
            by.setdefault((c.pagina_id, c.clave), []).append(c)
    for rows in by.values():
        if len(rows) < 2:
            continue
        full = [c for c in rows if c.valor_reconocido is not None or c.valor_confirmado is not None]
        for c in rows:
            if c not in full and full:
                c.flags = list(c.flags or []) + ["descartada", "fila_repetida_vacia"]


def relink_acta(db: Session, acta: Acta) -> int:
    """Vuelve a asociar las filas de candidaturas al catálogo (p. ej. tras cargar candidatos o mejorar el
    reconocimiento de nombres). Unifica variantes del mismo nombre. Las asignaciones manuales se respetan.
    Devuelve cuántas filas cambiaron de clave."""
    changed = 0
    canon = _canonical_keys(db, acta)
    for c in acta.campos:
        if c.tipo != "candidato" or c.etiqueta_fuente == "manual":
            continue
        cand = resolve_candidate(db, acta, c.grupo, c.etiqueta, c.nombre_impreso)
        lab = cand.etiqueta if cand else (_canonical_label(c.etiqueta, canon - {c.etiqueta})
                                          if c.etiqueta_fuente == "nombre_impreso" and c.etiqueta else c.etiqueta)
        if cand is None and lab == c.etiqueta:
            cand = match_candidato(db, acta, c.grupo, c.etiqueta)
        c.candidato_id = cand.id if cand else None
        if lab and lab != c.etiqueta:
            c.etiqueta, c.clave = lab, f"{c.grupo or 'UNICO'}.cand.{lab}"
            c.flags = list(c.flags or []) + (["nombre_unificado"] if "nombre_unificado" not in (c.flags or []) else [])
            changed += 1
    if changed:
        db.flush()
        _drop_empty_repeats(acta)
        recompute(db, acta)
    return changed


# ----------------------------------------------------------------------------- consolidación por acta

def ignored_groups(acta: Acta) -> set:
    return {g.codigo for g in (acta.dignidad.grupos if acta.dignidad else []) if g.ignorar}


def active_campos(acta: Acta) -> list[Campo]:
    """Campos que cuentan: excluye páginas duplicadas/erróneas y grupos ignorados (quedan guardados)."""
    bad = {p.id for p in acta.paginas if p.estado in ("duplicada", "error")}
    ign = ignored_groups(acta)
    return [c for c in acta.campos if c.pagina_id not in bad and c.grupo not in ign and "descartada" not in (c.flags or [])]


def values_of(acta: Acta, confirmed_only: bool) -> tuple[dict, dict]:
    """Valores del acta por clave. Para campos repetidos entre páginas devuelve el valor solo si
    todas las instancias coinciden; el detalle se entrega en `repeated`."""
    by: dict[str, list[Optional[int]]] = {}
    for c in active_campos(acta):
        v = c.valor_confirmado if confirmed_only else (c.valor_confirmado if c.valor_confirmado is not None else c.valor_reconocido)
        by.setdefault(c.clave, []).append(v)
    values, repeated = {}, {}
    for k, vs in by.items():
        distinct = {v for v in vs}
        values[k] = vs[0] if len(distinct) == 1 else None
        if len(vs) > 1:
            repeated[k] = vs
    return values, repeated


def _signature(values: dict) -> Optional[frozenset]:
    vals = {k: v for k, v in values.items() if v is not None}
    if len(vals) < 4 or not any(vals.values()):
        return None
    return frozenset(vals.items())


def identical_votes(db: Session, acta: Acta, values: dict) -> Optional[Acta]:
    """Otra acta de la MISMA dignidad pero de otra mesa con exactamente los mismos votos en todos los
    campos. Es prácticamente imposible entre mesas distintas: casi siempre es la misma acta escaneada
    dos veces con el número de mesa/parroquia mal leído. Se marca para revisión; no se descarta sola."""
    sig = _signature(values)
    if sig is None:
        return None
    others = db.scalars(select(Acta).where(Acta.proceso_id == acta.proceso_id, Acta.dignidad_codigo == acta.dignidad_codigo,
                                           Acta.id != acta.id)).all()
    for o in others:
        ov, _ = values_of(o, confirmed_only=False)
        if _signature(ov) == sig:
            return o
    return None


def electores_de(db: Session, acta: Acta) -> Optional[int]:
    """Electores de la mesa según el padrón; si no hay padrón, el máximo por mesa configurado en el proceso."""
    if acta.junta and acta.junta.electores:
        return acta.junta.electores
    from ..models import Proceso
    p = db.get(Proceso, acta.proceso_id)
    return p.electores_max_mesa if p else None


def digits_context(acta: Acta) -> tuple[dict, set]:
    """Probabilidades por dígito (para sugerir qué casilla está mal) y claves ya confirmadas."""
    info, conf = {}, set()
    for c in active_campos(acta):
        if c.clave not in info and c.digitos:
            same = c.valor_confirmado is None or c.valor_confirmado == c.valor_reconocido
            info[c.clave] = c.digitos if same else []
        if c.valor_confirmado is not None:
            conf.add(c.clave)
    return info, conf


def rules_for(acta: Acta):
    # reglas de la plantilla con la que realmente se leyó el acta (formato real o modelo)
    page_tpl = next((p.plantilla_id for p in acta.paginas if p.plantilla_id and p.estado != "duplicada"), None)
    t = template_for(acta.dignidad_codigo, page_tpl or (acta.dignidad.plantilla_id if acta.dignidad else None))
    if t is None:
        return [], False
    cfg = (acta.dignidad.reglas_config or {}) if acta.dignidad else {}
    rules = []
    ign = ignored_groups(acta)
    for r in t.rules:
        if r.group and r.group in ign:
            continue  # reglas de un grupo ignorado no se evalúan
        o = cfg.get(r.id, {})
        rules.append(r.model_copy(update={k: v for k, v in o.items() if k in ("enabled", "factor", "severity")}))
    return rules, bool(acta.dignidad and acta.dignidad.reglas_verificadas)


def recompute(db: Session, acta: Acta) -> None:
    _recompute(db, acta)
    db.flush()  # persistir estado/incidencias/validación de inmediato


def _recompute(db: Session, acta: Acta) -> None:
    db.flush()
    db.refresh(acta)
    pages = [p for p in acta.paginas if p.estado != "duplicada"]
    dup_ids = {p.id for p in acta.paginas if p.estado == "duplicada"}
    # solo mientras esa página siga aquí como duplicada (si se corrigió su identificación, ya no aplica)
    inc = [i for i in (acta.incidencias or []) if i.get("code") == "pagina_duplicada_con_diferencias" and i.get("pagina_id") in dup_ids]
    totals = [p.paginas_total for p in pages if p.paginas_total]
    expected = max(totals) if totals else max(
        acta.dignidad.paginas_por_acta if acta.dignidad and acta.dignidad.paginas_por_acta else 1, len(pages))
    acta.paginas_esperadas = expected
    nums = {p.pagina_num for p in pages if p.pagina_num}
    if expected > 1:
        unnumbered = [p.id for p in pages if not p.pagina_num]
        # páginas sin número legible (p. ej. encabezado cortado por el escáner) cubren los huecos de numeración:
        # solo falta una página si llegaron MENOS páginas de las esperadas
        missing = sorted(set(range(1, expected + 1)) - nums)
        if len(pages) < expected and missing:
            inc.append({"code": "paginas_faltantes", "faltan": missing[: expected - len(pages)] if not unnumbered else
                        f"{expected - len(pages)} de {expected}"})
        if unnumbered:
            inc.append({"code": "paginas_sin_numero", "paginas": unnumbered})  # informativo, no bloquea
    if len({p.paginas_total for p in pages if p.paginas_total}) > 1:
        inc.append({"code": "total_paginas_inconsistente"})
    if acta.clave.split("|")[1] == "SIN_IDENTIFICAR":
        inc.append({"code": "identificacion_incompleta"})
    if acta.junta_id is None and db.scalar(select(Junta.id).where(Junta.proceso_id == acta.proceso_id).limit(1)):
        inc.append({"code": "junta_no_encontrada_en_padron"})
    codes = {p.codigo_acta for p in pages if p.codigo_acta}
    codes = {c for c in codes if not any(o != c and o.endswith(c) for o in codes)}  # "8682" leído de "38682" cortado
    if len(codes) > 1:
        inc.append({"code": "codigos_de_acta_distintos", "codigos": sorted(codes)})
    values, repeated = values_of(acta, confirmed_only=False)
    conflicts = {k: v for k, v in repeated.items() if len(set(v)) > 1}
    twin = identical_votes(db, acta, values)
    if twin is not None:
        inc.append({"code": "mismos_votos_que_otra_acta", "acta": twin.id,
                    "detalle": f"Votos idénticos al acta #{twin.id} (junta {twin.junta_numero} {twin.genero or ''}, {twin.parroquia or ''})"})
        if not any(i.get("code") == "mismos_votos_que_otra_acta" for i in (twin.incidencias or [])):
            twin.incidencias = list(twin.incidencias or []) + [{"code": "mismos_votos_que_otra_acta", "acta": acta.id,
                                                                 "detalle": f"Votos idénticos al acta #{acta.id} (junta {acta.junta_numero} {acta.genero or ''}, {acta.parroquia or ''})"}]
            if twin.estado not in ("confirmada", "inconsistente", "error_procesamiento"):
                twin.estado = "requiere_revision"
    if conflicts:
        inc.append({"code": "valores_repetidos_distintos", "detalle": conflicts})
    camp = active_campos(acta)
    dup_labels = {}
    for c in camp:
        if c.tipo == "candidato":
            dup_labels.setdefault(c.clave, set()).add(c.pagina_id)
    if any(len(v) > 1 for v in dup_labels.values()):
        inc.append({"code": "candidatura_en_varias_paginas", "claves": [k for k, v in dup_labels.items() if len(v) > 1]})
    rules, verified = rules_for(acta)
    electores = electores_de(db, acta)
    dinfo, conf = digits_context(acta)
    acta.validacion = evaluate(rules, values, electores=electores, repeated=repeated, verified=verified,
                               digits_info=dinfo, confirmed=conf)
    acta.incidencias = inc
    if acta.estado == "confirmada":
        return
    if any(p.estado == "error" for p in acta.paginas) and not camp:
        acta.estado = "error_procesamiento"
        return
    st = summarize(acta.validacion)
    blocking = {"mismos_votos_que_otra_acta", "paginas_faltantes", "valores_repetidos_distintos", "pagina_duplicada_con_diferencias",
                "identificacion_incompleta", "candidatura_en_varias_paginas", "total_paginas_inconsistente"}
    if st == "procesada" and (any(i["code"] in blocking for i in inc) or
                              any({f for f in (c.flags or []) if not f.startswith("letras:")} - {"celda_inferida", "nombre_unificado", "agregado_manual", "candidato_asignado_manual"}
                                  for c in camp)):
        st = "requiere_revision"
    acta.estado = st


# ----------------------------------------------------------------------------- revisión

class ReviewError(Exception):
    pass


def update_campo(db: Session, campo: Campo, accion: str, valor: Optional[int], motivo: Optional[str], usuario: str) -> None:
    acta = campo.acta
    if acta.estado == "confirmada":
        raise ReviewError("El acta está confirmada. Reábrala para modificarla.")
    anterior = campo.valor_confirmado
    if accion == "confirmar":
        v = valor if valor is not None else campo.valor_reconocido
        if v is None:
            raise ReviewError("No hay valor reconocido: ingrese el valor leído en el acta.")
        campo.valor_confirmado = v
        campo.estado_revision = "confirmado" if v == campo.valor_reconocido else "corregido"
    elif accion == "corregir":
        if valor is None or valor < 0 or valor > 999999:
            raise ReviewError("Valor inválido.")
        campo.valor_confirmado = valor
        campo.estado_revision = "corregido" if valor != campo.valor_reconocido else "confirmado"
    elif accion == "limpiar":
        campo.valor_confirmado = None
        campo.estado_revision = "pendiente"
    else:
        raise ReviewError("Acción desconocida.")
    campo.revisado_por, campo.revisado_en = usuario, datetime.now()
    db.add(HistorialCampo(campo_id=campo.id, acta_id=acta.id, clave=campo.clave, valor_anterior=anterior,
                          valor_nuevo=campo.valor_confirmado, accion=accion, motivo=motivo, usuario=usuario))
    db.flush()
    recompute(db, acta)


def confirm_acta(db: Session, acta: Acta, usuario: str, motivo: Optional[str]) -> None:
    recompute(db, acta)
    if not acta.dignidad or not acta.dignidad.reglas_verificadas:
        raise ReviewError("Las reglas de validación de esta dignidad aún no han sido verificadas (módulo Dignidades).")
    blockers = [i for i in acta.incidencias if i["code"] in (
        "paginas_faltantes", "identificacion_incompleta", "valores_repetidos_distintos",
        "pagina_duplicada_con_diferencias", "candidatura_en_varias_paginas", "total_paginas_inconsistente")]
    if blockers:
        raise ReviewError("El acta tiene incidencias que impiden confirmarla: " + ", ".join(b["code"] for b in blockers))
    twins = [i for i in acta.incidencias if i["code"] == "mismos_votos_que_otra_acta"]
    if twins and not (motivo and motivo.strip()):
        raise ReviewError("Esta acta tiene exactamente los mismos votos que otra mesa (" + "; ".join(t["detalle"] for t in twins) +
                          "). Si es la misma acta subida dos veces, corrija la identificación o no la confirme. "
                          "Si de verdad son mesas distintas, registre una observación para confirmar.")
    pend = [c.clave for c in active_campos(acta) if c.valor_confirmado is None]
    if pend:
        raise ReviewError(f"Faltan {len(pend)} campos por confirmar: " + ", ".join(pend[:8]))
    values, repeated = values_of(acta, confirmed_only=True)
    rules, verified = rules_for(acta)
    dinfo, conf = digits_context(acta)
    findings = evaluate(rules, values, electores=electores_de(db, acta), repeated=repeated,
                        verified=verified, digits_info=dinfo, confirmed=conf)
    fails = [f for f in findings if f["status"] == "falla" and f["severity"] == "error"]
    if fails and not (motivo and motivo.strip()):
        raise ReviewError("El acta no cuadra (" + ", ".join(f["rule_id"] for f in fails) +
                          "). Para confirmarla tal como está escrita registre una observación.")
    acta.validacion = findings
    acta.estado = "confirmada"
    acta.confirmada_en, acta.confirmada_por = datetime.now(), usuario
    acta.observacion = motivo
    audit(db, "acta", acta.id, "confirmada", {"fallas": [f["rule_id"] for f in fails], "motivo": motivo}, usuario)


def reopen_acta(db: Session, acta: Acta, usuario: str, motivo: Optional[str]) -> None:
    acta.estado = "requiere_revision"
    acta.confirmada_en = acta.confirmada_por = None
    audit(db, "acta", acta.id, "reabierta", {"motivo": motivo}, usuario)
    recompute(db, acta)


def _numeric_from_json(path: str) -> list[dict]:
    import json
    from pathlib import Path
    try:
        return list(json.loads(Path(path).read_text(encoding="utf-8")).get("numeric") or [])
    except (OSError, ValueError):
        return []


def update_pagina_ident(db: Session, pag: Pagina, cambios: dict, usuario: str) -> Acta:
    """Corrección manual de identificación / paginación: reasigna la página a su acta correcta."""
    old_acta = pag.acta
    if old_acta and old_acta.estado == "confirmada" and pag.estado != "duplicada":
        raise ReviewError("El acta está confirmada. Reábrala para modificarla.")
    ident = dict(pag.ident or {})
    for k in ("provincia", "canton", "circunscripcion", "parroquia", "zona"):
        if k in cambios:
            ident[k] = cambios[k] or None
    if "junta" in cambios:
        ident["junta"] = junta_num(cambios["junta"])
    if "genero" in cambios:
        ident["genero"] = genero_code(cambios["genero"])
    pag.ident = ident
    for k in ("pagina_num", "paginas_total"):
        if k in cambios:
            setattr(pag, k, int(cambios[k]) if cambios[k] not in (None, "") else None)
    if "dignidad_codigo" in cambios and cambios["dignidad_codigo"]:
        pag.dignidad_codigo = cambios["dignidad_codigo"]
    campos = [c for c in (old_acta.campos if old_acta else []) if c.pagina_id == pag.id]
    numeric = [{"key": c.clave, "kind": c.tipo, "group": c.grupo, "label": c.etiqueta, "label_source": c.etiqueta_fuente,
                "candidate_name": c.nombre_impreso, "raw": c.raw, "value": c.valor_reconocido,
                "suggested_value": c.valor_sugerido, "conf": c.confianza, "region_text": c.region_texto,
                "consensus": c.consenso, "digits": c.digitos, "box_norm": c.bbox, "crop_path": c.recorte,
                "flags": c.flags} for c in campos]
    if not numeric and pag.resultado_json:
        # página que estaba como duplicada: sus filas no se guardaron; se recuperan de su lectura original
        numeric = _numeric_from_json(pag.resultado_json)
    if pag.estado == "duplicada":
        pag.estado, pag.duplicada_de = "procesada", None
    for c in campos:
        db.delete(c)
    pag.acta_id = None
    db.flush()
    audit(db, "pagina", pag.id, "identificacion_corregida", cambios, usuario)
    new = assign_to_acta(db, pag.documento.proceso_id, pag, numeric)
    if old_acta and old_acta.id != new.id:
        db.refresh(old_acta)
        if not old_acta.paginas:
            db.delete(old_acta)
        else:
            recompute(db, old_acta)
    return new


# ----------------------------------------------------------------------------- correcciones manuales de filas
# Cuando la lectura automática no reconoce bien las filas (foto mala, nombre ilegible), el revisor puede decir
# a qué candidatura corresponde cada fila, agregar una fila que no se leyó y descartar una que no es del acta.
# Todo queda en el historial; nunca se borra un valor reconocido por el sistema.

KIND_NAMES = {"total_sufragantes": "Total de sufragantes", "blancos": "Votos blancos", "nulos": "Votos nulos"}


def _clave(tipo: str, grupo: str, etiqueta: Optional[str]) -> str:
    if tipo == "total_sufragantes":
        return "total_sufragantes"
    if tipo in ("blancos", "nulos"):
        return f"{grupo}.{tipo}"
    return f"{grupo}.cand.{etiqueta}"


def _slug(nombre: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", compact(re.sub(r"\(.*?\)", "", nombre or "")).upper())[:20]


def candidate_options(db: Session, acta: Acta) -> list[dict]:
    """Candidaturas posibles para las filas de esta acta: catálogo (mismo ámbito) + nombres impresos ya leídos
    en otras actas de la misma dignidad y cantón."""
    out, seen = [], set()
    if acta.dignidad_id:
        for c in db.scalars(select(Candidato).where(Candidato.dignidad_id == acta.dignidad_id)
                            .order_by(Candidato.grupo_codigo, Candidato.orden, Candidato.etiqueta)):
            if all(not getattr(c, f) or compact(getattr(c, f)) == compact(getattr(acta, f))
                   for f in ("provincia", "canton", "circunscripcion", "parroquia")):
                seen.add((c.grupo_codigo, c.etiqueta))
                out.append({"grupo": c.grupo_codigo, "etiqueta": c.etiqueta, "nombre": c.nombre, "catalogo": True})
    rows = db.execute(select(Campo.grupo, Campo.etiqueta, Campo.nombre_impreso).join(Acta, Campo.acta_id == Acta.id).where(
        Acta.proceso_id == acta.proceso_id, Acta.dignidad_codigo == acta.dignidad_codigo, Acta.canton == acta.canton,
        Campo.tipo == "candidato", Campo.etiqueta_fuente.in_(("nombre_impreso", "manual")))).all()
    for g, e, n in rows:
        if e and (g or "UNICO", e) not in seen and resolve_candidate(db, acta, g, e, n) is None:
            seen.add((g or "UNICO", e))
            out.append({"grupo": g or "UNICO", "etiqueta": e, "nombre": n or e, "catalogo": False})
    return out


def _check_free(acta: Acta, clave: str, except_id: Optional[int] = None) -> None:
    for c in active_campos(acta):
        if c.clave == clave and c.id != except_id:
            raise ReviewError("Esa fila ya existe en el acta. Corrija su valor o descártela antes de usar este nombre "
                              "(una candidatura no puede contarse dos veces).")


def assign_candidate(db: Session, campo: Campo, grupo: Optional[str], etiqueta: str, nombre: Optional[str],
                     usuario: str) -> None:
    """Indica a qué candidatura corresponde una fila leída (el valor no cambia)."""
    acta = campo.acta
    if acta.estado == "confirmada":
        raise ReviewError("El acta está confirmada. Reábrala para modificarla.")
    if campo.tipo != "candidato":
        raise ReviewError("Solo las filas de candidaturas pueden reasignarse.")
    etiqueta = (etiqueta or "").strip().upper() or _slug(nombre or "")
    if not etiqueta:
        raise ReviewError("Indique la candidatura.")
    grupo = grupo or campo.grupo or "UNICO"
    clave = _clave("candidato", grupo, etiqueta)
    _check_free(acta, clave, except_id=campo.id)
    antes = campo.nombre_impreso or campo.etiqueta
    campo.clave, campo.grupo, campo.etiqueta, campo.etiqueta_fuente = clave, grupo, etiqueta, "manual"
    campo.nombre_impreso = nombre or campo.nombre_impreso
    campo.flags = [f for f in (campo.flags or []) if f != "nombre_unificado"] + ["candidato_asignado_manual"]
    cand = match_candidato(db, acta, grupo, etiqueta)
    campo.candidato_id = cand.id if cand else None
    db.add(HistorialCampo(campo_id=campo.id, acta_id=acta.id, clave=clave, valor_anterior=campo.valor_confirmado,
                          valor_nuevo=campo.valor_confirmado, accion="reasignar",
                          motivo=f"Fila «{antes}» asignada a «{nombre or etiqueta}»", usuario=usuario))
    db.flush()
    recompute(db, acta)


def add_row(db: Session, acta: Acta, tipo: str, grupo: Optional[str], etiqueta: Optional[str], nombre: Optional[str],
            valor: int, usuario: str, pagina_id: Optional[int] = None) -> Campo:
    """Agrega una fila que la lectura automática no encontró, con el valor escrito en el acta (queda como corregido)."""
    if acta.estado == "confirmada":
        raise ReviewError("El acta está confirmada. Reábrala para modificarla.")
    if tipo not in ("candidato", "total_sufragantes", "blancos", "nulos"):
        raise ReviewError("Tipo de fila inválido.")
    if valor is None or valor < 0 or valor > 999999:
        raise ReviewError("Escriba el valor que figura en el acta.")
    grupo = grupo or "UNICO"
    if tipo == "candidato":
        etiqueta = (etiqueta or "").strip().upper() or _slug(nombre or "")
        if not etiqueta:
            raise ReviewError("Indique la candidatura.")
    else:
        etiqueta = None
    clave = _clave(tipo, grupo, etiqueta)
    _check_free(acta, clave)
    pages = sorted([p for p in acta.paginas if p.estado not in ("duplicada", "error")], key=lambda p: (p.pagina_num or 0, p.id))
    page = next((p for p in pages if p.id == pagina_id), pages[0] if pages else None)
    if page is None:
        raise ReviewError("El acta no tiene páginas válidas.")
    c = Campo(acta_id=acta.id, pagina_id=page.id, clave=clave, tipo=tipo, grupo=grupo, etiqueta=etiqueta,
              etiqueta_fuente="manual" if tipo == "candidato" else None, nombre_impreso=nombre if tipo == "candidato" else None,
              valor_reconocido=None, valor_confirmado=valor, confianza=0.0, digitos=[], flags=["agregado_manual"],
              estado_revision="corregido", revisado_por=usuario, revisado_en=datetime.now())
    if tipo == "candidato":
        cand = match_candidato(db, acta, grupo, etiqueta)
        c.candidato_id = cand.id if cand else None
    db.add(c)
    db.flush()
    db.add(HistorialCampo(campo_id=c.id, acta_id=acta.id, clave=clave, valor_anterior=None, valor_nuevo=valor,
                          accion="agregar", motivo=f"Fila agregada a mano: {nombre or KIND_NAMES.get(tipo, clave)}",
                          usuario=usuario))
    db.flush()
    db.refresh(acta)
    recompute(db, acta)
    return c


def discard_row(db: Session, campo: Campo, motivo: Optional[str], usuario: str, restaurar: bool = False) -> None:
    """Descarta una fila que no corresponde (resto de sello, fila leída dos veces...). No se borra: deja de contar
    y puede restaurarse. Una fila agregada a mano sí se elimina."""
    acta = campo.acta
    if acta.estado == "confirmada":
        raise ReviewError("El acta está confirmada. Reábrala para modificarla.")
    flags = list(campo.flags or [])
    if restaurar:
        if "descartada" not in flags:
            return
        _check_free(acta, campo.clave, except_id=campo.id)
        campo.flags = [f for f in flags if f != "descartada"]
        accion = "restaurar"
    elif "agregado_manual" in flags:
        # el historial de la fila se borra con ella: queda constancia en la auditoría del acta
        audit(db, "acta", acta.id, "fila_manual_eliminada", {"clave": campo.clave, "nombre": campo.nombre_impreso,
                                                             "valor": campo.valor_confirmado, "motivo": motivo}, usuario)
        db.delete(campo)
        db.flush()
        db.refresh(acta)
        recompute(db, acta)
        return
    else:
        campo.flags = flags + ["descartada"]
        accion = "descartar"
    db.add(HistorialCampo(campo_id=campo.id, acta_id=acta.id, clave=campo.clave, valor_anterior=campo.valor_confirmado,
                          valor_nuevo=campo.valor_confirmado, accion=accion, motivo=motivo, usuario=usuario))
    db.flush()
    recompute(db, acta)



def normalize_junta_numbers(db: Session) -> int:
    """Bases creadas antes: el número de junta se guardaba con ceros ("001"); ahora es el entero ("1").
    Ajusta actas, páginas y padrón (idempotente)."""
    changed = 0
    for j in db.scalars(select(Junta)):
        n = junta_num(j.numero)
        if n and n != j.numero:
            clash = db.scalar(select(Junta.id).where(Junta.proceso_id == j.proceso_id, Junta.provincia == j.provincia,
                                                     Junta.canton == j.canton, Junta.parroquia == j.parroquia,
                                                     Junta.zona == j.zona, Junta.numero == n, Junta.genero == j.genero))
            if clash is None:
                j.numero = n
                changed += 1
    for a in db.scalars(select(Acta)):
        n = junta_num(a.junta_numero)
        parts = a.clave.split("|")
        new_clave = a.clave
        if len(parts) > 2 and parts[1] != "SIN_IDENTIFICAR" and junta_num(parts[1]):
            parts[1] = junta_num(parts[1])
            new_clave = "|".join(parts)
        if (n and n != a.junta_numero) or new_clave != a.clave:
            if new_clave != a.clave and db.scalar(select(Acta.id).where(Acta.proceso_id == a.proceso_id, Acta.clave == new_clave)):
                continue  # no debería pasar (antes también se unificaban los ceros); se deja como estaba
            a.junta_numero, a.clave = n or a.junta_numero, new_clave
            changed += 1
    for p in db.scalars(select(Pagina)):
        ident = dict(p.ident or {})
        n = junta_num(ident.get("junta"))
        if n and n != ident.get("junta"):
            ident["junta"] = n
            p.ident = ident
            changed += 1
    db.flush()
    return changed
