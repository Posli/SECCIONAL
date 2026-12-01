"""Importación (padrón de juntas, candidatos), consolidación, reportes Excel y respaldo."""
from __future__ import annotations

import csv
import io
import re
import shutil
import zipfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import Acta, Candidato, Dignidad, HistorialCampo, Junta, Organizacion, Pagina, Proceso
from .actas import active_campos, values_of
from .common import compact, genero_code, junta_num, junta_sort, norm


# ----------------------------------------------------------------------------- lectura de tablas

def read_table(filename: str, content: bytes) -> list[dict]:
    """Lee CSV (coma o punto y coma) o XLSX; devuelve filas con encabezados normalizados."""
    rows: list[dict] = []
    if filename.lower().endswith((".xlsx", ".xlsm")):
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        ws = wb.active
        it = ws.iter_rows(values_only=True)
        head = [norm(str(h or "")).lower().replace(" ", "_") for h in next(it)]
        for r in it:
            if any(v not in (None, "") for v in r):
                rows.append({h: ("" if v is None else str(v).strip()) for h, v in zip(head, r)})
    else:
        text = content.decode("utf-8-sig", errors="replace")
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
        rd = csv.reader(io.StringIO(text), dialect)
        head = [norm(h).lower().replace(" ", "_") for h in next(rd)]
        for r in rd:
            if any(v.strip() for v in r):
                rows.append({h: v.strip() for h, v in zip(head, r)})
    return rows


def _get(r: dict, *names: str) -> str:
    for n in names:
        if r.get(n):
            return r[n]
    return ""


def import_juntas(db: Session, proceso_id: int, rows: list[dict]) -> dict:
    """Columnas: provincia, canton, circunscripcion, parroquia, zona, junta, genero, electores,
    dignidades (separadas por coma o punto y coma, p.ej. ALCALDE;CPCCS)."""
    creadas = actualizadas = 0
    errores = []
    for i, r in enumerate(rows, start=2):
        prov, cant, parr = _get(r, "provincia"), _get(r, "canton"), _get(r, "parroquia")
        num, gen = junta_num(_get(r, "junta", "numero", "jrv")), genero_code(_get(r, "genero", "sexo"))
        if not (prov and cant and parr and num and gen):
            errores.append({"fila": i, "error": "faltan provincia/cantón/parroquia/junta/género"})
            continue
        zona = _get(r, "zona")
        elect = _get(r, "electores", "electores_habilitados")
        digs = [d.strip().upper() for d in _get(r, "dignidades", "dignidades_esperadas").replace(";", ",").split(",") if d.strip()]
        j = db.scalar(select(Junta).where(Junta.proceso_id == proceso_id, Junta.provincia == prov.upper(),
                                          Junta.canton == cant.upper(), Junta.parroquia == parr.upper(),
                                          Junta.zona == zona.upper(), Junta.numero == num, Junta.genero == gen))
        if j is None:
            j = Junta(proceso_id=proceso_id, provincia=prov.upper(), canton=cant.upper(), parroquia=parr.upper(),
                      zona=zona.upper(), numero=num, genero=gen)
            db.add(j)
            creadas += 1
        else:
            actualizadas += 1
        j.circunscripcion = _get(r, "circunscripcion").upper() or None
        j.electores = int(float(elect)) if elect else None
        j.dignidades_esperadas = digs
    db.flush()
    return {"creadas": creadas, "actualizadas": actualizadas, "errores": errores}


def import_candidatos(db: Session, proceso_id: int, rows: list[dict]) -> dict:
    """Columnas: dignidad, grupo (UNICO/M/H/P...), etiqueta (A, M1...), nombre, organizacion,
    lista, provincia, canton, circunscripcion, parroquia (ámbito; vacío = todo el país)."""
    n = 0
    errores = []
    for i, r in enumerate(rows, start=2):
        dig = db.scalar(select(Dignidad).where(Dignidad.proceso_id == proceso_id,
                                               Dignidad.codigo == _get(r, "dignidad").upper()))
        if dig is None or not _get(r, "etiqueta") or not _get(r, "nombre"):
            errores.append({"fila": i, "error": "dignidad inexistente o falta etiqueta/nombre"})
            continue
        org = None
        oname = _get(r, "organizacion", "partido", "movimiento")
        if oname:
            org = db.scalar(select(Organizacion).where(Organizacion.proceso_id == proceso_id, Organizacion.nombre == oname))
            if org is None:
                org = Organizacion(proceso_id=proceso_id, nombre=oname, lista=_get(r, "lista") or None,
                                   siglas=_get(r, "siglas") or None)
                db.add(org)
                db.flush()
        db.add(Candidato(proceso_id=proceso_id, dignidad_id=dig.id, grupo_codigo=(_get(r, "grupo") or "UNICO").upper(),
                         etiqueta=_get(r, "etiqueta").upper(), nombre=_get(r, "nombre"),
                         organizacion_id=org.id if org else None,
                         provincia=_get(r, "provincia").upper() or None, canton=_get(r, "canton").upper() or None,
                         circunscripcion=_get(r, "circunscripcion").upper() or None,
                         parroquia=_get(r, "parroquia").upper() or None, orden=i))
        n += 1
    db.flush()
    return {"creados": n, "errores": errores}


# ----------------------------------------------------------------------------- consolidación

def dashboard(db: Session, proceso_id: int, dignidad_id: int | None = None, filtros: dict | None = None) -> dict:
    """Indicadores por dignidad. Solo las actas CONFIRMADAS aportan votos. Los sufragantes nunca se
    suman entre dignidades (cada dignidad se reporta por separado)."""
    filtros = filtros or {}
    out = []
    digs = db.scalars(select(Dignidad).where(Dignidad.proceso_id == proceso_id).order_by(Dignidad.orden, Dignidad.id)).all()
    juntas = db.scalars(select(Junta).where(Junta.proceso_id == proceso_id)).all()
    FILT = ("provincia", "canton", "parroquia", "zona", "genero")
    filtrado = any(filtros.get(k) for k in FILT)
    for k in FILT:
        if filtros.get(k):
            juntas = [j for j in juntas if compact(getattr(j, k)) == compact(filtros[k])]
    from .engine import registry
    activos = {t.dignidad for t in registry().active()}
    for d in digs:
        if dignidad_id and d.id != dignidad_id:
            continue
        if d.codigo not in activos and not db.scalar(select(Acta.id).where(Acta.dignidad_id == d.id).limit(1)):
            continue  # dignidad desactivada (p. ej. CPCCS por ahora) y sin actas: no se muestra
        exp = [j for j in juntas if d.codigo in (j.dignidades_esperadas or [])]
        actas = db.scalars(select(Acta).where(Acta.proceso_id == proceso_id, Acta.dignidad_id == d.id)).all()
        for k in FILT:
            if filtros.get(k):
                actas = [a for a in actas if compact(getattr(a, k)) == compact(filtros[k])]
        est = defaultdict(int)
        for a in actas:
            est[a.estado] += 1
        recibidas_juntas = {a.junta_id for a in actas if a.junta_id}
        conf = [a for a in actas if a.estado == "confirmada"]
        cand_tot: dict[str, int] = defaultdict(int)
        grupos: dict[str, dict] = defaultdict(lambda: {"blancos": 0, "nulos": 0, "candidatos": 0})
        sufr = 0
        electores_conf = 0
        # desglose por parroquia y por género (solo actas confirmadas)
        segs: dict[tuple, dict] = {}
        for a in conf:
            vals, _ = values_of(a, confirmed_only=True)
            for seg in (("parroquia", a.parroquia or "?"), ("genero", a.genero or "?")):
                x = segs.setdefault(seg, {"actas": 0, "sufragantes": 0, "blancos": 0, "nulos": 0, "candidatos": defaultdict(int)})
                x["actas"] += 1
                x["sufragantes"] += vals.get("total_sufragantes") or 0
                for k, v in vals.items():
                    if v is None:
                        continue
                    parts = k.split(".")
                    if len(parts) == 2 and parts[1] in ("blancos", "nulos"):
                        x[parts[1]] += v
                    elif len(parts) == 3:
                        x["candidatos"][k] += v
        for a in conf:
            vals, _ = values_of(a, confirmed_only=True)
            sufr += vals.get("total_sufragantes") or 0
            electores_conf += (a.junta.electores or 0) if a.junta else 0
            for k, v in vals.items():
                if v is None:
                    continue
                parts = k.split(".")
                if len(parts) == 2:
                    grupos[parts[0]][parts[1]] += v
                elif len(parts) == 3:
                    grupos[parts[0]]["candidatos"] += v
                    cand_tot[k] += v
        # nombres y organizaciones de candidatos
        cands = db.scalars(select(Candidato).where(Candidato.dignidad_id == d.id)).all()
        nombres_impresos: dict[str, str] = {}
        for a in conf:
            for c in active_campos(a):
                if c.tipo == "candidato" and c.nombre_impreso and c.clave not in nombres_impresos:
                    nombres_impresos[c.clave] = c.nombre_impreso
        by_label = defaultdict(list)
        for c in cands:
            by_label[f"{c.grupo_codigo}.cand.{c.etiqueta}"].append(c)
        resultados = []
        por_org: dict[str, int] = defaultdict(int)
        for k, v in sorted(cand_tot.items(), key=lambda kv: -kv[1]):
            cs = by_label.get(k, [])
            nombre = cs[0].nombre if len(cs) == 1 else (f"{len(cs)} candidaturas (por circunscripción)" if cs else None)
            if nombre is None:  # sin catálogo: nombre impreso en el acta (formato real)
                nombre = nombres_impresos.get(k)
            org = cs[0].organizacion.nombre if len(cs) == 1 and cs[0].organizacion else None
            resultados.append({"clave": k, "grupo": k.split(".")[0], "etiqueta": k.split(".")[2], "nombre": nombre,
                               "organizacion": org, "votos": v})
            if org:
                por_org[org] += v
        # actas esperadas: valor fijado en la dignidad > padrón > total de juntas del proceso
        proceso = db.get(Proceso, proceso_id)
        if filtrado and not exp:
            esperadas, fuente = None, None  # los totales configurados son de todo el territorio, no de esta parte
        elif d.actas_esperadas:
            esperadas, fuente = d.actas_esperadas, "dignidad"
        elif exp and (filtrado or not (proceso and proceso.juntas_esperadas) or len(exp) >= proceso.juntas_esperadas):
            esperadas, fuente = len(exp), "padron"
        elif proceso and proceso.juntas_esperadas:
            esperadas, fuente = proceso.juntas_esperadas, "proceso"
        else:
            esperadas, fuente = None, None
        recibidas_n = len(recibidas_juntas) if fuente == "padron" else len([a for a in actas if "SIN_IDENTIFICAR" not in a.clave])
        avisos = []
        if exp and fuente == "proceso":
            avisos.append(f"El padrón tiene {len(exp)} juntas para esta dignidad y el proceso espera {esperadas}: "
                          "faltan parroquias por cargar en Padrón de juntas (se usa el total del proceso).")
        if esperadas and recibidas_n > esperadas:
            avisos.append(f"Se recibieron {recibidas_n} actas pero se esperan {esperadas}: revise duplicados o el total configurado.")
        sin_ident = len([a for a in actas if "SIN_IDENTIFICAR" in a.clave])
        if sin_ident:
            avisos.append(f"{sin_ident} acta(s) sin identificar (junta/parroquia ilegible): corríjalas en Revisión.")
        out.append({
            "dignidad_id": d.id, "codigo": d.codigo, "nombre": d.nombre, "tipo": d.tipo,
            "reglas_verificadas": d.reglas_verificadas, "fuente_esperadas": fuente, "avisos": avisos,
            "actas_esperadas": esperadas, "actas_recibidas": len(actas), "juntas_con_acta": recibidas_n,
            "actas_confirmadas": len(conf), "actas_faltantes": max(0, esperadas - recibidas_n) if esperadas else None,
            "actas_inconsistentes": est["inconsistente"], "actas_pendientes_revision": est["requiere_revision"] + est["procesada"],
            "actas_error": est["error_procesamiento"], "por_estado": dict(est),
            "avance": round(len(conf) / esperadas, 4) if esperadas else None,
            "electores_habilitados": (sum(j.electores or 0 for j in exp) if exp and any(j.electores for j in exp)
                                      else (proceso.electores_habilitados if proceso else None)),
            "electores_actas_confirmadas": electores_conf,
            "sufragantes": sufr,
            "grupos": [{"grupo": g, **v, "validos": v["candidatos"] if d.tipo == "unipersonal" else None} for g, v in grupos.items()],
            "votos_validos": sum(v["candidatos"] for v in grupos.values()) if d.tipo == "unipersonal" else None,
            "resultados": resultados,
            "por_organizacion": [{"organizacion": k, "votos": v} for k, v in sorted(por_org.items(), key=lambda kv: -kv[1])],
            "segmentos": [{"tipo": t, "valor": v, "actas": x["actas"], "sufragantes": x["sufragantes"], "blancos": x["blancos"],
                           "nulos": x["nulos"], "candidatos": dict(x["candidatos"])}
                          for (t, v), x in sorted(segs.items())],
        })
    for g in out:
        el = g["electores_habilitados"]
        g["participacion"] = round(g["sufragantes"] / el, 4) if el else None
        if el and g["sufragantes"] > el:
            g["avisos"].append(f"Los sufragantes confirmados ({g['sufragantes']:,}) superan a los electores habilitados ({el:,}): revise actas.".replace(",", "."))
        if g["actas_confirmadas"]:
            g["sufragantes_promedio_mesa"] = round(g["sufragantes"] / g["actas_confirmadas"], 1)
        # proyección: promedio de sufragantes por acta confirmada × actas esperadas (orientativa)
        g["proyeccion_sufragantes"] = (round(g["sufragantes"] / g["actas_confirmadas"] * g["actas_esperadas"])
                                       if g["actas_confirmadas"] and g["actas_esperadas"] else None)
        if g["proyeccion_sufragantes"] and el and g["proyeccion_sufragantes"] > el:
            g["avisos"].append("La proyección de sufragantes supera a los electores habilitados: revise el total de mesas o las actas confirmadas.")
        # matriz junta x dignidad (estado de cada acta)
    matriz: dict[tuple, dict] = {}
    for a in db.scalars(select(Acta).where(Acta.proceso_id == proceso_id)):
        if any(filtros.get(f) and compact(getattr(a, f)) != compact(filtros[f]) for f in FILT):
            continue
        k = (a.provincia or "?", a.canton or "?", a.parroquia or "?", a.zona or "", a.junta_numero or "?", a.genero or "?")
        matriz.setdefault(k, {})[a.dignidad_codigo] = {"id": a.id, "estado": a.estado}
    for j in juntas:
        k = (j.provincia, j.canton, j.parroquia, j.zona, j.numero, j.genero)
        matriz.setdefault(k, {})
    filas = [{"provincia": k[0], "canton": k[1], "parroquia": k[2], "zona": k[3], "junta": k[4], "genero": k[5], "actas": v}
             for k, v in sorted(matriz.items(), key=lambda kv: (kv[0][:4], junta_sort(kv[0][4]), kv[0][5]))]
    return {"dignidades": out, "juntas": filas, "lugares": por_lugar(db, proceso_id, juntas, filtros, [g["codigo"] for g in out]),
            "filtros": {k: v for k, v in filtros.items() if v}, "generado": datetime.now().isoformat(timespec="seconds")}


def por_lugar(db: Session, proceso_id: int, juntas: list, filtros: dict, digs: list[str]) -> list[dict]:
    """Por parroquia + zona + género: qué juntas llegaron y cuáles FALTAN por dignidad.
    Con padrón cargado se compara con él; sin padrón se deducen huecos en la numeración (si llegaron la 1, 2 y 4,
    falta la 3; las posteriores a la última recibida no se pueden saber)."""
    lug: dict[tuple, dict] = {}
    for a in db.scalars(select(Acta).where(Acta.proceso_id == proceso_id)):
        if "SIN_IDENTIFICAR" in a.clave or not a.junta_numero:
            continue
        if any(filtros.get(f) and compact(getattr(a, f)) != compact(filtros[f]) for f in ("provincia", "canton", "parroquia", "zona", "genero")):
            continue
        x = lug.setdefault((a.parroquia or "?", a.zona or "", a.genero or "?"), {"padron": set(), "rec": defaultdict(dict)})
        x["rec"][a.dignidad_codigo][a.junta_numero] = a.estado
    for j in juntas:
        x = lug.setdefault((j.parroquia, j.zona or "", j.genero), {"padron": set(), "rec": defaultdict(dict)})
        x["padron"].add((j.numero, tuple(j.dignidades_esperadas or [])))
    out = []
    for (par, zon, gen), x in sorted(lug.items()):
        con_padron = bool(x["padron"])
        todos = {n for d in x["rec"].values() for n in d}
        maxn = max([int(n) for n in todos if n.isdigit()] + [0])
        fila = {"parroquia": par, "zona": zon, "genero": gen, "fuente": "padron" if con_padron else "numeracion",
                "esperadas": len({n for n, _ in x["padron"]}) if con_padron else None, "dignidades": {}}
        for d in digs:
            rec = x["rec"].get(d, {})
            if con_padron:
                esperadas = {n for n, ds in x["padron"] if not ds or d in ds}
            else:
                esperadas = {str(i) for i in range(1, maxn + 1)}
            falt = sorted(esperadas - set(rec), key=junta_sort)
            fila["dignidades"][d] = {"recibidas": sorted(rec, key=junta_sort),
                                     "confirmadas": sum(1 for e in rec.values() if e == "confirmada"),
                                     "faltan": falt}
        out.append(fila)
    return out


def generar_padron(db: Session, proceso_id: int, provincia: str, canton: str, parroquia: str, zona: str,
                   femeninas: int, masculinas: int, dignidades: list[str]) -> dict:
    """Crea las juntas esperadas de una parroquia/zona numeradas 1..N por género (si ya existen, se conservan)."""
    rows = [{"provincia": provincia, "canton": canton, "parroquia": parroquia, "zona": zona, "junta": str(i), "genero": g,
             "dignidades": ",".join(dignidades)}
            for g, n in (("F", femeninas), ("M", masculinas)) for i in range(1, (n or 0) + 1)]
    return import_juntas(db, proceso_id, rows)


def faltantes(db: Session, proceso_id: int) -> list[dict]:
    rows = []
    actas = db.scalars(select(Acta).where(Acta.proceso_id == proceso_id)).all()
    recibidas = {(a.dignidad_codigo, a.junta_id) for a in actas if a.junta_id}
    for j in db.scalars(select(Junta).where(Junta.proceso_id == proceso_id)):
        for dcode in j.dignidades_esperadas or []:
            if (dcode, j.id) not in recibidas:
                rows.append({"dignidad": dcode, "provincia": j.provincia, "canton": j.canton, "parroquia": j.parroquia,
                             "zona": j.zona, "junta": j.numero, "genero": j.genero, "electores": j.electores})
    return rows


# ----------------------------------------------------------------------------- actas cuya suma no cuadra

SUMA_TIPOS = {
    "escrita": "Confirmada: la suma NO cuadra en el acta (se confirmó tal como está escrita)",
    "pendiente": "Por revisar: la suma no cuadra",
    "lectura": "Cuadra: solo la lectura automática estaba mal (corregida en revisión)",
    "incompleta": "No se puede verificar: hay casillas vacías o valores distintos entre páginas",
    "sin_identificar": "Sin identificar: no se leyó la junta o el género (no se sabe a qué mesa corresponde)",
    "candidatos": "Candidatos no detectados automáticamente (asignados, agregados o descartados a mano)",
}


def _candidatos_no_detectados(db: Session, a: Acta) -> Optional[str]:
    """Resumen de lo que el sistema NO resolvió solo en las filas de candidaturas de un acta."""
    from .actas import _scope_candidates
    act = active_campos(a)
    def nombre(c):
        return re.sub(r"\s*\(lista.*\)", "", (c.candidato.nombre if c.candidato else None) or c.nombre_impreso or c.etiqueta or c.clave, flags=re.I)
    asign = [nombre(c) for c in act if c.tipo == "candidato" and "candidato_asignado_manual" in (c.flags or [])]
    agreg = [f"{nombre(c)} ({c.valor_confirmado})" for c in act if "agregado_manual" in (c.flags or [])]
    desc = [nombre(c) for c in a.campos if c.tipo == "candidato" and "descartada" in (c.flags or [])
            and "fila_repetida_vacia" not in (c.flags or [])]
    catalogo = _scope_candidates(db, a, "UNICO") if a.dignidad_id else []
    sin_rec = [nombre(c) for c in act if c.tipo == "candidato" and catalogo and c.candidato_id is None]
    tienen = {c.candidato_id for c in act if c.candidato_id}
    faltan = [re.sub(r"\s*\(lista.*\)", "", c.nombre, flags=re.I) for c in catalogo if c.id not in tienen]
    partes = []
    if asign:
        partes.append("asignados a mano: " + ", ".join(asign))
    if agreg:
        partes.append("agregados a mano: " + ", ".join(agreg))
    if desc:
        partes.append("filas descartadas: " + ", ".join(desc))
    if sin_rec:
        partes.append("sin reconocer: " + ", ".join(sin_rec))
    if faltan:
        partes.append("sin fila en el acta: " + ", ".join(faltan))
    return "; ".join(partes) or None


def _sum_check(rules, values: dict) -> Optional[dict]:
    from ocr.validation import evaluate
    for f in evaluate([r for r in rules if r.type == "sum_equals"], values):
        d = f.get("detail") or {}
        if f["status"] in ("ok", "falla"):
            return {"ok": f["status"] == "ok", "regla": f["description"], "suma": d.get("suma"),
                    "objetivo": d.get("objetivo"), "diferencia": d.get("diferencia")}
        if f["status"] == "no_evaluable":
            return {"ok": None, "regla": f["description"], "vacios": d.get("vacios") or [],
                    "objetivo": values.get(f.get("target") or "total_sufragantes")}
    return None


def inconsistencias_suma(db: Session, proceso_id: int) -> list[dict]:
    """Actas identificadas (junta y género leídos) cuya suma de votos no coincide con el total de sufragantes:
    tal como quedaron confirmadas, las pendientes, y las que solo fallaban por un error de lectura corregido."""
    from .actas import rules_for
    out = []
    actas = db.scalars(select(Acta).where(Acta.proceso_id == proceso_id).order_by(
        Acta.dignidad_codigo, Acta.parroquia, Acta.zona, Acta.junta_numero, Acta.genero)).all()
    for a in actas:
        rules, _ = rules_for(a)
        if not rules:
            continue
        conf = a.estado == "confirmada"
        vals, _ = values_of(a, confirmed_only=conf)
        now = _sum_check(rules, vals)
        leido = {}
        for c in active_campos(a):
            leido.setdefault(c.clave, c.valor_reconocido)
        first = _sum_check(rules, leido)
        cambios = [f"{c.nombre_impreso or c.clave}: {c.valor_reconocido if c.valor_reconocido is not None else '—'} → {c.valor_confirmado}"
                   for c in active_campos(a) if c.estado_revision == "corregido"]
        if "SIN_IDENTIFICAR" in a.clave:
            tipo = "sin_identificar"
        elif now and now["ok"] is None:
            tipo = "incompleta"
        elif now and now["ok"] is False:
            tipo = "escrita" if conf else "pendiente"
        elif conf and first and not first["ok"] and cambios:
            tipo = "lectura"
        else:
            tipo = None
        cand_txt = _candidatos_no_detectados(db, a)
        if cand_txt:
            out.append({"acta_id": a.id, "tipo": "candidatos", "tipo_texto": SUMA_TIPOS["candidatos"], "dignidad": a.dignidad_codigo,
                        "parroquia": a.parroquia, "zona": a.zona, "junta": a.junta_numero, "genero": a.genero,
                        "codigo": a.codigo_acta, "estado": a.estado, "total_sufragantes": (now or {}).get("objetivo"),
                        "suma_votos": (now or {}).get("suma"), "diferencia": (now or {}).get("diferencia"),
                        "detalle": cand_txt, "observacion": a.observacion, "confirmada_por": a.confirmada_por,
                        "confirmada_en": a.confirmada_en.isoformat(timespec="minutes") if a.confirmada_en else None,
                        "correcciones": ""})
        if tipo is None:
            continue
        chk = (now if tipo != "lectura" else first) or {}
        dif = chk.get("diferencia")
        nombres = {c.clave: (c.nombre_impreso or c.clave) for c in active_campos(a)}
        detalle = (f"sobran {dif}" if dif and dif > 0 else f"faltan {-dif}" if dif else "")
        if tipo == "incompleta":
            detalle = "vacío: " + ", ".join(nombres.get(k, k).replace("UNICO.", "") for k in chk.get("vacios", []))
        elif tipo == "sin_identificar":
            detalle = (detalle + " · " if detalle else "") + "corrija junta/género en Revisión"
        out.append({"acta_id": a.id, "tipo": tipo, "tipo_texto": SUMA_TIPOS[tipo], "dignidad": a.dignidad_codigo,
                    "parroquia": a.parroquia, "zona": a.zona, "junta": a.junta_numero, "genero": a.genero,
                    "codigo": a.codigo_acta, "estado": a.estado, "total_sufragantes": chk.get("objetivo"),
                    "suma_votos": chk.get("suma"), "diferencia": dif,
                    "detalle": detalle,
                    "observacion": a.observacion, "confirmada_por": a.confirmada_por,
                    "confirmada_en": a.confirmada_en.isoformat(timespec="minutes") if a.confirmada_en else None,
                    "correcciones": "; ".join(cambios)})
    return out


# ----------------------------------------------------------------------------- Excel

def _sheet(wb: Workbook, title: str, header: list[str], rows: Iterable[list]) -> None:
    ws = wb.create_sheet(title[:31])
    ws.append(header)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1D4ED8")
    for r in rows:
        ws.append(r)
    for col in ws.columns:
        ws.column_dimensions[col[0].column_letter].width = min(45, max(10, max(len(str(c.value or "")) for c in col) + 2))
    ws.freeze_panes = "A2"


def report_xlsx(db: Session, proceso_id: int, tipo: str) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    dash = dashboard(db, proceso_id)
    if tipo in ("consolidado", "dignidad"):
        _sheet(wb, "Resumen por dignidad",
               ["Dignidad", "Tipo", "Esperadas", "Recibidas", "Confirmadas", "Faltantes", "Inconsistentes",
                "Pendientes revisión", "Avance", "Electores habilitados", "Sufragantes (confirmadas)", "Votos válidos"],
               [[d["nombre"], d["tipo"], d["actas_esperadas"], d["actas_recibidas"], d["actas_confirmadas"],
                 d["actas_faltantes"], d["actas_inconsistentes"], d["actas_pendientes_revision"], d["avance"],
                 d["electores_habilitados"], d["sufragantes"], d["votos_validos"]] for d in dash["dignidades"]])
        _sheet(wb, "Blancos y nulos por grupo", ["Dignidad", "Grupo", "Votos candidatos", "Blancos", "Nulos"],
               [[d["nombre"], g["grupo"], g["candidatos"], g["blancos"], g["nulos"]] for d in dash["dignidades"] for g in d["grupos"]])
    if tipo in ("consolidado", "candidato", "dignidad"):
        _sheet(wb, "Resultados por candidato", ["Dignidad", "Grupo", "Etiqueta", "Candidato", "Organización", "Votos"],
               [[d["nombre"], r["grupo"], r["etiqueta"], r["nombre"], r["organizacion"], r["votos"]]
                for d in dash["dignidades"] for r in d["resultados"]])
        _sheet(wb, "Resultados por organización", ["Dignidad", "Organización", "Votos"],
               [[d["nombre"], o["organizacion"], o["votos"]] for d in dash["dignidades"] for o in d["por_organizacion"]])
    if tipo in ("consolidado", "junta"):
        rows = []
        for a in db.scalars(select(Acta).where(Acta.proceso_id == proceso_id).order_by(Acta.dignidad_codigo, Acta.provincia,
                                                                                         Acta.canton, Acta.parroquia, Acta.junta_numero)):
            vals, _ = values_of(a, confirmed_only=a.estado == "confirmada")
            for k, v in sorted(vals.items()):
                rows.append([a.id, a.dignidad_codigo, a.provincia, a.canton, a.parroquia, a.zona, a.junta_numero, a.genero,
                             a.estado, k, v, "confirmado" if a.estado == "confirmada" else "preliminar (no consolidado)"])
        _sheet(wb, "Resultados por junta", ["Acta", "Dignidad", "Provincia", "Cantón", "Parroquia", "Zona", "Junta", "Género",
                                            "Estado", "Campo", "Valor", "Tipo de valor"], rows)
    if tipo in ("consolidado", "faltantes"):
        f = faltantes(db, proceso_id)
        _sheet(wb, "Actas faltantes", ["Dignidad", "Provincia", "Cantón", "Parroquia", "Zona", "Junta", "Género", "Electores"],
               [[r["dignidad"], r["provincia"], r["canton"], r["parroquia"], r["zona"], r["junta"], r["genero"], r["electores"]] for r in f])
    if tipo in ("consolidado", "inconsistentes"):
        rows = []
        for a in db.scalars(select(Acta).where(Acta.proceso_id == proceso_id, Acta.estado.in_(("inconsistente", "requiere_revision", "error_procesamiento")))):
            fails = [f"{x['rule_id']}: {x.get('detail')}" for x in a.validacion or [] if x["status"] == "falla"]
            rows.append([a.id, a.dignidad_codigo, a.provincia, a.canton, a.parroquia, a.junta_numero, a.genero, a.estado,
                         "; ".join(fails), "; ".join(i["code"] for i in a.incidencias or [])])
        _sheet(wb, "Actas inconsistentes", ["Acta", "Dignidad", "Provincia", "Cantón", "Parroquia", "Junta", "Género", "Estado",
                                            "Reglas fallidas", "Incidencias"], rows)
    if tipo in ("consolidado", "suma", "inconsistentes"):
        _sheet(wb, "Suma y candidatos", ["Acta", "Situación", "Dignidad", "Parroquia", "Zona", "Junta", "Género", "Código",
                                      "Estado", "Total sufragantes", "Suma de votos", "Diferencia", "Detalle", "Observación",
                                      "Confirmada por", "Confirmada en", "Casillas corregidas en revisión"],
               [[r["acta_id"], r["tipo_texto"], r["dignidad"], r["parroquia"], r["zona"], r["junta"], r["genero"], r["codigo"],
                 r["estado"], r["total_sufragantes"], r["suma_votos"], r["diferencia"], r["detalle"], r["observacion"],
                 r["confirmada_por"], r["confirmada_en"], r["correcciones"]] for r in inconsistencias_suma(db, proceso_id)])
    if tipo in ("consolidado", "historial"):
        rows = []
        for h in db.scalars(select(HistorialCampo).order_by(HistorialCampo.fecha)):
            a = db.get(Acta, h.acta_id)
            if a is None or a.proceso_id != proceso_id:
                continue
            rows.append([h.fecha.isoformat(timespec="seconds"), h.usuario, a.id, a.dignidad_codigo, a.junta_numero,
                         h.clave, h.valor_anterior, h.valor_nuevo, h.accion, h.motivo])
        _sheet(wb, "Historial de correcciones", ["Fecha", "Usuario", "Acta", "Dignidad", "Junta", "Campo", "Anterior", "Nuevo",
                                                  "Acción", "Motivo"], rows)
    if not wb.sheetnames:
        _sheet(wb, "Vacío", ["Sin datos"], [])
    bio = io.BytesIO()
    wb.save(bio)
    return bio.getvalue()


# ----------------------------------------------------------------------------- respaldo

def backup() -> Path:
    """Copia consistente de la base SQLite + originales + imágenes procesadas en un ZIP."""
    import sqlite3

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = settings.backups_dir / f"respaldo_{ts}.zip"
    tmpdb = settings.backups_dir / f"_db_{ts}.db"
    src = sqlite3.connect(settings.db_path)
    dst = sqlite3.connect(tmpdb)
    src.backup(dst)
    dst.close()
    src.close()
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(tmpdb, "seccional.db")
        for folder in (settings.uploads_dir, settings.processed_dir):
            for p in folder.rglob("*"):
                if p.is_file():
                    z.write(p, str(p.relative_to(settings.data_dir)))
        for p in settings.templates_dir.glob("*.json"):
            z.write(p, f"plantillas/{p.name}")
    tmpdb.unlink(missing_ok=True)
    return dest


def restore(zip_path: Path) -> None:
    """Restaura un respaldo. Antes se crea un respaldo automático del estado actual."""
    backup()
    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
        if "seccional.db" not in names:
            raise ValueError("El archivo no es un respaldo válido (falta seccional.db)")
        for n in names:
            if n.startswith("/") or ".." in Path(n).parts:
                raise ValueError("Respaldo con rutas no permitidas")
        from ..db import engine
        engine.dispose()
        for folder in (settings.uploads_dir, settings.processed_dir):
            shutil.rmtree(folder, ignore_errors=True)
            folder.mkdir(parents=True, exist_ok=True)
        for n in names:
            if n == "seccional.db":
                settings.db_path.write_bytes(z.read(n))
                for ext in ("-wal", "-shm"):
                    Path(str(settings.db_path) + ext).unlink(missing_ok=True)
            elif n.startswith("plantillas/"):
                (settings.templates_dir / Path(n).name).write_bytes(z.read(n))
            elif not n.endswith("/"):
                p = settings.data_dir / n
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(z.read(n))


# ----------------------------------------------------------------------------- avance para compartir

def avance_html(db: Session, proceso_id: int) -> str:
    """Archivo HTML autocontenido y de solo lectura con el avance y los resultados (solo actas
    confirmadas). Se puede subir a Drive o enviar por WhatsApp/correo; se abre sin instalar nada."""
    from html import escape as e

    proc = db.get(Proceso, proceso_id)
    d = dashboard(db, proceso_id)
    logo_tag = icon_tag = ""
    lp = next((settings.root / n for n in ("logo.png", "logo.jpg") if (settings.root / n).is_file()), None)
    if lp is not None:  # el logo va incrustado: el archivo sigue siendo uno solo
        import base64
        mime = "image/png" if lp.suffix == ".png" else "image/jpeg"
        uri = f"data:{mime};base64," + base64.b64encode(lp.read_bytes()).decode()
        icon_tag = f'<link rel="icon" href="{uri}">'
        logo_tag = f'<img src="{uri}" alt="" style="height:40px;max-width:120px;object-fit:contain">'

    ESTADO = {"confirmada": ("Confirmada", "#15803d", "#f0fdf4"), "inconsistente": ("Inconsistente", "#b91c1c", "#fef2f2"),
              "requiere_revision": ("En revisión", "#b45309", "#fffbeb"), "procesada": ("En revisión", "#b45309", "#fffbeb"),
              "error_procesamiento": ("Error", "#b91c1c", "#fef2f2")}

    def n(v):
        return "—" if v is None else f"{v:,}".replace(",", ".")

    def pct(v):
        return "—" if v is None else f"{v * 100:.1f} %"

    def bars(rows):
        mx = max([r[1] for r in rows] + [1])
        tot = sum(r[1] for r in rows) or 1
        return "".join(f'<div class="hb"><span class="t">{e(str(lab))}</span><span class="b"><i style="width:{100 * v / mx:.1f}%"></i></span>'
                       f'<span class="n">{n(v)} <small>({100 * v / tot:.1f} %)</small></span></div>' for lab, v in rows)

    secciones = []
    for g in d["dignidades"]:
        kpis = [("Actas esperadas", n(g["actas_esperadas"])), ("Recibidas", n(g["juntas_con_acta"])),
                ("Confirmadas", n(g["actas_confirmadas"])), ("Faltantes", n(g["actas_faltantes"])),
                ("Avance", pct(g["avance"])), ("Sufragantes", n(g["sufragantes"]))]
        kpis.append(("Electores habilitados", n(g["electores_habilitados"])))
        kpis.append(("Participación", pct(g.get("participacion"))))
        if g.get("proyeccion_sufragantes"):
            kpis.append(("Proyección sufragantes", n(g["proyeccion_sufragantes"])))
        if g["votos_validos"] is not None:
            kpis.append(("Votos válidos", n(g["votos_validos"])))
        grupos = {}
        for r in g["resultados"]:
            label = (r['nombre'] if (r['nombre'] and len(r['etiqueta']) > 6) else f"{r['etiqueta']} {r['nombre'] or ''}").strip() + (f" · {r['organizacion']}" if r["organizacion"] else "")
            grupos.setdefault(r["grupo"], []).append((label, r["votos"]))
        res_html = ""
        for gr in g["grupos"]:
            nombre = {"UNICO": "", "M": "Mujeres (M)", "H": "Hombres (H)", "P": "Pueblos y nacionalidades / exterior (P)"}.get(gr["grupo"], gr["grupo"])
            res_html += (f"<h3>{e(nombre)}</h3>" if nombre else "") + bars(grupos.get(gr["grupo"], [])) + \
                f'<p class="m">Blancos: <b>{n(gr["blancos"])}</b> · Nulos: <b>{n(gr["nulos"])}</b> · Votos a candidaturas: <b>{n(gr["candidatos"])}</b></p>'
        if not g["grupos"]:
            res_html = '<p class="m">Aún no hay actas confirmadas.</p>'
        # desglose por parroquia y por mesas de mujeres/hombres
        for tipo, titulo in (("parroquia", "Por parroquia"), ("genero", "Por mesas de mujeres y de hombres")):
            segs = [x for x in g.get("segmentos", []) if x["tipo"] == tipo]
            if not segs or not g["resultados"]:
                continue
            cols = [(r["clave"], re.sub(r"\s*\(lista.*\)", "", r["nombre"] or r["etiqueta"], flags=re.I)) for r in g["resultados"]]
            nom = (lambda v: {"F": "Mujeres (F)", "M": "Hombres (M)"}.get(v, v)) if tipo == "genero" else (lambda v: v)
            res_html += (f'<h3>{titulo}</h3><div class="sc"><table><tr><th>{"Mesas" if tipo == "genero" else "Parroquia"}</th><th>Actas</th><th>Sufragantes</th>'
                         + "".join(f"<th>{e(c)}</th>" for _, c in cols) + "<th>Blancos</th><th>Nulos</th></tr>"
                         + "".join(f'<tr><td>{e(nom(x["valor"]))}</td><td>{n(x["actas"])}</td><td>{n(x["sufragantes"])}</td>'
                                   + "".join(f'<td>{n(x["candidatos"].get(k, 0))}</td>' for k, _ in cols)
                                   + f'<td>{n(x["blancos"])}</td><td>{n(x["nulos"])}</td></tr>' for x in segs)
                         + "</table></div>")
        secciones.append(
            f'<section><h2>{e(g["nombre"])}</h2><div class="k">' +
            "".join(f'<div><small>{e(a)}</small><b>{b}</b></div>' for a, b in kpis) +
            f'</div><div class="bar"><i style="width:{(g["avance"] or 0) * 100:.1f}%"></i></div>{res_html}</section>')

    digs = [g["codigo"] for g in d["dignidades"]]
    filas = []
    for j in d["juntas"]:
        celdas = ""
        for c in digs:
            a = j["actas"].get(c)
            lab, col, bg = ESTADO.get(a["estado"], (a["estado"], "#475569", "#f1f5f9")) if a else ("Falta", "#64748b", "#f1f5f9")
            celdas += f'<td><span class="s" style="color:{col};background:{bg}">{e(lab)}</span></td>'
        filas.append(f'<tr><td>{e(j["parroquia"])}</td><td>{e(j["zona"])}</td><td>{e(j["junta"])} {e(j["genero"])}</td>{celdas}</tr>')
    tabla = (f'<section><h2>Actas por junta</h2><div class="sc"><table><tr><th>Parroquia</th><th>Zona</th><th>Junta</th>'
             + "".join(f"<th>{e(c)}</th>" for c in digs) + "</tr>" + "".join(filas) + "</table></div></section>") if filas else ""

    # actas cuya suma no cuadra (todas las identificadas, también las no confirmadas: es control de calidad)
    sumas = inconsistencias_suma(db, proceso_id)
    suma_html = ""
    if sumas:
        partes = []
        for k, titulo in SUMA_TIPOS.items():
            rs = [x for x in sumas if x["tipo"] == k]
            if not rs:
                continue
            extra = "Casillas corregidas" if k == "lectura" else "Observación"
            partes.append(f"<h3>{e(titulo)} ({len(rs)})</h3><div class=\"sc\"><table><tr><th>Dignidad</th><th>Parroquia</th><th>Junta</th>"
                          f"<th>Código</th><th>Sufragantes</th><th>Suma votos</th><th>Diferencia</th><th>{extra}</th></tr>"
                          + "".join(f'<tr><td>{e(x["dignidad"] or "")}</td><td>{e(x["parroquia"] or "")}</td><td>{e((x["junta"] or "?") + " " + (x["genero"] or ""))}</td>'
                                    f'<td>{e(x["codigo"] or "")}</td><td>{n(x["total_sufragantes"])}</td><td>{n(x["suma_votos"])}</td>'
                                    f'<td style="white-space:normal">{e(x["detalle"] or "")}</td><td style="white-space:normal">{e((x["correcciones"] if k == "lectura" else x["observacion"]) or "")}</td></tr>'
                                    for x in rs) + "</table></div>")
        suma_html = ("<section><h2>Actas con inconsistencias</h2><p class=\"m\">Votos de candidaturas + blancos + nulos frente al total de "
                     "sufragantes, y actas en las que el sistema no reconoció solo a los candidatos (incluye actas aún no confirmadas).</p>" + "".join(partes) + "</section>")

    lug_html = ""
    if d.get("lugares"):
        dg = [g["codigo"] for g in d["dignidades"]]
        lug_html = ("<section><h2>Juntas por parroquia y zona: cuáles faltan</h2>"
                    + ("<p class=\"m\">«según numeración»: sin padrón, solo se detectan huecos en la numeración.</p>"
                       if any(x["fuente"] == "numeracion" for x in d["lugares"]) else "")
                    + "<div class=\"sc\"><table><tr><th>Parroquia</th><th>Zona</th><th>Mesas</th><th>Esperadas</th>"
                    + "".join(f"<th>{e(c)} recibidas</th><th>{e(c)} faltan</th>" for c in dg) + "</tr>"
                    + "".join(f'<tr><td>{e(x["parroquia"])}</td><td>{e(x["zona"] if x["zona"] != x["parroquia"] else "")}</td>'
                              f'<td>{ {"F": "Mujeres", "M": "Hombres"}.get(x["genero"], e(x["genero"])) }</td>'
                              f'<td>{x["esperadas"] if x["esperadas"] is not None else "según numeración"}</td>'
                              + "".join(f'<td>{len(x["dignidades"][c]["recibidas"])}</td>'
                                        f'<td style="white-space:normal">{e(", ".join(x["dignidades"][c]["faltan"])) or "ninguna"}</td>' for c in dg)
                              + "</tr>" for x in d["lugares"]) + "</table></div></section>")

    return f"""<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Avance — {e(proc.nombre if proc else '')}</title>{icon_tag}<style>
body{{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;margin:0;background:#fff;color:#0f172a;font-size:14px}}
main{{max-width:980px;margin:auto;padding:16px}}h1{{font-size:20px;margin:0}}h2{{font-size:16px;margin:0 0 10px}}h3{{font-size:13px;margin:14px 0 6px;color:#334155}}
.m{{color:#64748b;font-size:12px;margin:6px 0}}section{{border:1px solid #e2e8f0;border-radius:10px;padding:14px;margin:14px 0}}
.k{{display:grid;grid-template-columns:repeat(auto-fill,minmax(120px,1fr));gap:8px}}.k div{{border:1px solid #e2e8f0;border-radius:8px;padding:6px 8px}}
.k small{{display:block;color:#64748b;font-size:11px}}.k b{{font-size:18px}}.bar{{height:8px;background:#f1f5f9;border-radius:4px;margin:10px 0;overflow:hidden}}
.bar i{{display:block;height:100%;background:#1d4ed8}}.hb{{display:grid;grid-template-columns:minmax(0,1.3fr) minmax(0,1fr) 120px;gap:8px;align-items:center;margin:3px 0}}
.hb .t{{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}.hb .b{{height:12px;background:#f1f5f9;border-radius:3px;overflow:hidden}}.hb .b i{{display:block;height:100%;background:#1d4ed8}}
.hb .n{{text-align:right;font-variant-numeric:tabular-nums}}.hb small{{color:#64748b}}.sc{{overflow-x:auto}}table{{border-collapse:collapse;width:100%;font-size:12px}}
th,td{{border-bottom:1px solid #e2e8f0;padding:5px 6px;text-align:left;white-space:nowrap}}th{{color:#64748b;font-size:11px;text-transform:uppercase}}
.s{{padding:1px 7px;border-radius:9px;font-weight:600;font-size:11px}}footer{{color:#64748b;font-size:11px;margin:20px 0}}
@media(max-width:600px){{.hb{{grid-template-columns:1fr 90px}}.hb .b{{grid-column:1/3;grid-row:2}}}}
</style></head><body><main>
<div style="display:flex;gap:12px;align-items:center">{logo_tag}<h1>{e(proc.nombre if proc else 'Proceso electoral')}</h1></div>
<p class="m">Corte: <b>{e(d['generado'].replace('T', ' '))}</b> · Los resultados incluyen solo actas revisadas y confirmadas. Documento de solo lectura.</p>
{''.join(secciones)}{suma_html}{lug_html}{tabla}
<footer>Generado por el sistema local de actas. Las cifras pueden cambiar a medida que se confirman nuevas actas.</footer>
</main></body></html>"""
