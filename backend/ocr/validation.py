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


WEIGHTS = (100, 10, 1)
POS = ("centena", "decena", "unidad")


def _digits_of(value: int, n: int = 3) -> list[int]:
    return [int(c) for c in str(value).zfill(n)[-n:]]


def _conf_of(info: dict, key: str, i: int) -> float:
    d = (info.get(key) or [{}] * 3)
    d = d[i] if i < len(d) else {}
    return d.get("conf", 0.9) if d.get("state") == "digito" else 0.3


def diagnose_sum(term_keys: list[str], target_key: str, values: dict[str, Optional[int]],
                 digits_info: Optional[dict[str, list[dict]]] = None, confirmed: Optional[set[str]] = None,
                 max_suggestions: int = 4) -> dict:
    """Explica por qué una igualdad (suma de términos = objetivo) no se cumple y propone qué casilla
    probablemente está mal leída o mal escrita. NUNCA cambia valores: solo sugiere.

    - Si falta exactamente un valor, calcula el valor que haría cuadrar la cuenta (valor deducido).
    - Si todos existen y no cuadra, busca cambios de UN dígito que expliquen la diferencia, ordenados por
      la probabilidad que el modelo asignó a ese dígito alternativo (top-3) y la baja confianza del leído.
    """
    digits_info = digits_info or {}
    confirmed = confirmed or set()
    keys = list(term_keys) + [target_key]
    missing = [k for k in keys if values.get(k) is None]
    out: dict = {}
    if len(missing) == 1:
        k = missing[0]
        s_terms = sum(values[t] for t in term_keys if t != k)
        ded = (values[target_key] - s_terms) if k != target_key else s_terms
        out["valor_deducido"] = {"campo": k, "valor": ded, "posible": 0 <= ded <= 999,
                                 "mensaje": (f"Para que la cuenta cuadre, {k} debería ser {ded}." if 0 <= ded <= 999 else
                                             f"Ningún valor de {k} hace cuadrar la cuenta (resultaría {ded}): revise los demás campos.")}
        return out
    if missing:
        return out
    total_terms = sum(values[t] for t in term_keys)
    diff = total_terms - values[target_key]
    out["suma"] = total_terms
    out["objetivo"] = values[target_key]
    out["diferencia"] = diff
    if diff == 0:
        return out
    sugg = []
    for k in keys:
        v = values[k]
        info = digits_info.get(k) or []
        cur = _digits_of(v)
        for i, w in enumerate(WEIGHTS):
            need = -diff if k != target_key else diff  # cambio requerido en el valor de k
            if need % w:
                continue
            alt = cur[i] + need // w
            if not 0 <= alt <= 9 or alt == cur[i]:
                continue
            d = info[i] if i < len(info) else {}
            p_alt = next((pp for dd, pp in (d.get("top3") or []) if dd == alt), 0.0)
            p_cur = d.get("conf", 0.9) if d.get("state") == "digito" else 0.3
            # razón de probabilidades: cuánto más creíble es la alternativa que lo leído (comparable con pares)
            score = (p_alt + 0.002) / (p_cur + 0.002) * (0.25 if k in confirmed else 1.0)
            new_val = v + need
            sugg.append({"campo": k, "posicion": POS[i], "leido": cur[i], "alternativa": alt,
                         "valor_actual": v, "valor_sugerido": new_val, "puntaje": round(score, 5),
                         "prob_alternativa": round(p_alt, 4), "confianza_leida": round(p_cur, 4),
                         "mensaje": f"{k}: {POS[i]} {cur[i]}→{alt} ({str(v).zfill(3)}→{str(new_val).zfill(3)})"})
    # dos casillas dudosas a la vez (p. ej. dos "3" leídos como "5"): combinaciones de las alternativas top-3
    alts = []
    for k in keys:
        info = digits_info.get(k) or []
        cur = _digits_of(values[k])
        sign = 1 if k != target_key else -1  # efecto del cambio sobre (suma - objetivo)
        for i, w in enumerate(WEIGHTS):
            d = info[i] if i < len(info) else {}
            for alt, p_alt in (d.get("top3") or [])[1:]:
                if alt != cur[i] and p_alt >= 0.02:
                    alts.append((k, i, cur[i], alt, p_alt, sign * (alt - cur[i]) * w))
    for a_i in range(len(alts)):
        for b_i in range(a_i + 1, len(alts)):
            A, B = alts[a_i], alts[b_i]
            if (A[0], A[1]) == (B[0], B[1]) or A[5] + B[5] != -diff:
                continue
            pa = _conf_of(digits_info, A[0], A[1])
            pb = _conf_of(digits_info, B[0], B[1])
            score = (A[4] + 0.002) / (pa + 0.002) * (B[4] + 0.002) / (pb + 0.002) * (
                0.25 if A[0] in confirmed or B[0] in confirmed else 1.0)
            msg = " y ".join(f"{k}: {POS[i]} {c}→{a}" for k, i, c, a, _, _ in (A, B))
            sugg.append({"campo": A[0], "campos": [A[0], B[0]], "posicion": POS[A[1]], "leido": A[2], "alternativa": A[3],
                         "valor_actual": values[A[0]], "valor_sugerido": values[A[0]] + (A[3] - A[2]) * WEIGHTS[A[1]],
                         "segundo": {"campo": B[0], "valor_actual": values[B[0]],
                                     "valor_sugerido": values[B[0]] + (B[3] - B[2]) * WEIGHTS[B[1]]},
                         "puntaje": round(score, 5), "prob_alternativa": round(A[4] * B[4], 4), "mensaje": msg})
    sugg.sort(key=lambda x: -x["puntaje"])
    out["sugerencias"] = sugg[:max_suggestions]
    lado = "sobran" if diff > 0 else "faltan"
    out["mensaje"] = (f"La suma da {total_terms} y debería ser {values[target_key]}: {lado} {abs(diff)}. "
                      + ("Posible casilla mal leída o mal escrita: " + "; ".join(x["mensaje"] for x in sugg[:3]) + "."
                         if sugg else "No hay un solo dígito que explique la diferencia: revise varios campos o el acta física."))
    return out


def evaluate(rules: list[ValidationRule], values: dict[str, Optional[int]], electores: Optional[int] = None,
             repeated: Optional[dict[str, list[Optional[int]]]] = None, verified: bool = False,
             digits_info: Optional[dict[str, list[dict]]] = None, confirmed: Optional[set[str]] = None) -> list[dict]:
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
        if r.type == "votos_multiples":
            findings.append({**base, **_votos_multiples(r, keys, values)})
            continue
        tv = values.get(r.target or "")
        term_vals = [values.get(k) for k in keys]
        if tv is None or not keys or any(v is None for v in term_vals):
            det = {"vacios": [k for k, v in zip(keys, term_vals) if v is None] + ([r.target] if tv is None else [])}
            if r.type == "sum_equals" and keys:
                det.update(diagnose_sum(keys, r.target, values, digits_info, confirmed))
            findings.append({**base, "status": "no_evaluable", "detail": det})
            continue
        s = sum(term_vals)  # type: ignore[arg-type]
        if r.type == "sum_equals":
            ok = s == tv
            det = {"suma": s, "objetivo": tv, "diferencia": s - tv}
            if not ok:
                det.update(diagnose_sum(keys, r.target, values, digits_info, confirmed))
        elif r.type == "sum_le":
            lim = tv * r.factor
            ok = s <= lim
            det = {"suma": s, "limite": lim}
            if not ok:
                det["mensaje"] = f"La suma ({s}) supera el máximo posible ({lim:g}): sobran {s - lim:g}."
        elif r.type == "each_le":
            over = {k: v for k, v in zip(keys, term_vals) if v > tv}  # type: ignore[operator]
            ok = not over
            det = {"exceden": over, "objetivo": tv}
            if over:
                det["mensaje"] = "Valores mayores que el total de sufragantes (imposible): " + ", ".join(
                    f"{k}={v}" for k, v in over.items()) + ". Probable dígito mal leído o mal escrito."
        else:
            ok, det = True, {}
        findings.append({**base, "status": "ok" if ok else "falla", "detail": det})
    return findings


def _votos_multiples(r: ValidationRule, keys: list[str], values: dict) -> dict:
    """Papeletas válidas = sufragantes - blancos - nulos. Cada papeleta válida tiene entre 1 y N marcas,
    por lo tanto: válidas <= suma de votos de candidatos <= N x válidas."""
    need = [r.target, r.blancos, r.nulos] + keys
    vac = [k for k in need if k and values.get(k) is None]
    if vac or not keys:
        return {"status": "no_evaluable", "detail": {"vacios": vac}}
    tot, bl, nu = values[r.target], values[r.blancos], values[r.nulos]
    validas = tot - bl - nu
    s = sum(values[k] for k in keys)
    n = int(r.factor)
    det = {"suma": s, "validas": validas, "minimo": validas, "maximo": n * validas, "marcas_max": n}
    if validas < 0:
        det["mensaje"] = f"Blancos ({bl}) + nulos ({nu}) superan el total de sufragantes ({tot}): revise esas casillas."
        return {"status": "falla", "detail": det}
    if s > n * validas:
        det["mensaje"] = (f"Los votos de candidaturas suman {s}, pero con {validas} papeletas válidas y hasta {n} marcas "
                          f"el máximo posible es {n * validas}: sobran {s - n * validas}. Revise casillas de candidatos, "
                          f"blancos/nulos o el total de sufragantes.")
        return {"status": "falla", "detail": det}
    if s < validas:
        det["mensaje"] = (f"Los votos de candidaturas suman {s}, pero hay {validas} papeletas válidas y cada una tiene al "
                          f"menos 1 marca: faltan al menos {validas - s}. Revise casillas de candidatos o blancos/nulos.")
        return {"status": "falla", "detail": det}
    return {"status": "ok", "detail": det}


def summarize(findings: list[dict]) -> str:
    """Estado resultante: 'inconsistente' si falla una regla de error, 'requiere_revision' si
    hay fallas de advertencia o reglas no evaluables, 'procesada' si todo está bien."""
    active = [f for f in findings if f.get("enabled", True) and f["status"] not in ("deshabilitada", "omitida")]
    if any(f["status"] == "falla" and f["severity"] == "error" for f in active):
        return "inconsistente"
    if any(f["status"] in ("falla", "no_evaluable") for f in active):
        return "requiere_revision"
    return "procesada"
