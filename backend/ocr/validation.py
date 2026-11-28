"""Motor de reglas de validación, configurable por plantilla/dignidad/grupo.

Principios:
- Nunca modifica valores para forzar cuadratura: solo informa.
- Un campo vacío/ilegible hace que la regla sea "no_evaluable" (no se asume 0).
- Las reglas deshabilitadas no se evalúan; las que requieren verificación se informan con
  esa marca hasta que un administrador las verifique para el proceso electoral.
"""
from __future__ import annotations

from typing import Optional

from .template_engine import ValidationRule


def expand(terms: list[str], values: dict[str, Optional[int]]) -> list[str]:
    out: list[str] = []
    for t in terms:
        if t.endswith("*"):
            pre = t[:-1]
            out.extend(sorted(k for k in values if k.startswith(pre)))
        else:
            out.append(t)
    return out


def evaluate(rules: list[ValidationRule], values: dict[str, Optional[int]], electores: Optional[int] = None,
             repeated: Optional[dict[str, list[Optional[int]]]] = None, verified: bool = False) -> list[dict]:
    findings = []
    for r in rules:
        base = {"rule_id": r.id, "description": r.description, "severity": r.severity, "group": r.group,
                "requires_verification": r.requires_verification and not verified, "enabled": r.enabled}
        if not r.enabled:
            findings.append({**base, "status": "deshabilitada"})
            continue
        keys = expand(r.terms, values)
        if r.type == "required":
            missing = [k for k in keys if values.get(k) is None]
            if r.terms and not keys:
                missing = r.terms
            findings.append({**base, "status": "ok" if not missing else "falla",
                             "detail": {"faltantes": missing}})
            continue
        if r.type == "repeated_equal":
            if not repeated:
                findings.append({**base, "status": "ok", "detail": {"nota": "sin valores repetidos"}})
                continue
            diffs = {k: v for k, v in repeated.items() if k in set(keys) | set(r.terms) and len({x for x in v if x is not None}) > 1}
            findings.append({**base, "status": "ok" if not diffs else "falla", "detail": {"discrepancias": diffs}})
            continue
        if r.type == "le_electores":
            tv = values.get(r.target or "")
            if electores is None:
                findings.append({**base, "status": "omitida", "detail": {"motivo": "junta sin electores en el padrón"}})
            elif tv is None:
                findings.append({**base, "status": "no_evaluable", "detail": {"motivo": "valor vacío"}})
            else:
                findings.append({**base, "status": "ok" if tv <= electores else "falla",
                                 "detail": {"total": tv, "electores": electores}})
            continue
        tv = values.get(r.target or "")
        term_vals = [values.get(k) for k in keys]
        if tv is None or not keys or any(v is None for v in term_vals):
            findings.append({**base, "status": "no_evaluable",
                             "detail": {"vacios": [k for k, v in zip(keys, term_vals) if v is None] +
                                        ([r.target] if tv is None else [])}})
            continue
        s = sum(term_vals)  # type: ignore[arg-type]
        if r.type == "sum_equals":
            ok = s == tv
            det = {"suma": s, "objetivo": tv, "diferencia": s - tv}
        elif r.type == "sum_le":
            lim = tv * r.factor
            ok = s <= lim
            det = {"suma": s, "limite": lim}
        elif r.type == "each_le":
            over = {k: v for k, v in zip(keys, term_vals) if v > tv}  # type: ignore[operator]
            ok = not over
            det = {"exceden": over, "objetivo": tv}
        else:
            ok, det = True, {}
        findings.append({**base, "status": "ok" if ok else "falla", "detail": det})
    return findings


def summarize(findings: list[dict]) -> str:
    """Estado resultante: 'inconsistente' si falla una regla de error, 'requiere_revision' si
    hay fallas de advertencia o reglas no evaluables, 'procesada' si todo está bien."""
    active = [f for f in findings if f.get("enabled", True) and f["status"] not in ("deshabilitada", "omitida")]
    if any(f["status"] == "falla" and f["severity"] == "error" for f in active):
        return "inconsistente"
    if any(f["status"] in ("falla", "no_evaluable") for f in active):
        return "requiere_revision"
    return "procesada"
