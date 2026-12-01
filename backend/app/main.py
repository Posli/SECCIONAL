"""Sistema local de digitalización y consolidación de actas — servidor web.

Ejecutar:  python -m uvicorn app.main:app --host 127.0.0.1 --port 8027   (desde backend/)
o simplemente start.bat. Luego abrir http://localhost:8027
"""
from __future__ import annotations

import logging
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import Integer, cast, func, or_, select
from sqlalchemy.orm import Session

from ocr.loader import SUPPORTED, file_sha256

from .config import settings
from .db import get_db, init_db
from .models import (Acta, Auditoria, Campo, Candidato, Dignidad, Documento, GrupoElectoral, HistorialCampo, Junta,
                     Organizacion, Pagina, Proceso)
from .services import actas as svc
from .services import data_io, worker
from .services.common import audit
from .services.engine import pipeline, registry

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
WEB = settings.root / "web"


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    _relink_all()  # actas ya cargadas: unificar variantes del nombre de cada candidatura
    worker.start()
    yield
    worker.stop()


def _relink_all() -> None:
    from .db import SessionLocal
    db = SessionLocal()
    try:
        svc.normalize_junta_numbers(db)
        n = sum(svc.relink_acta(db, a) for a in db.scalars(select(Acta)))
        db.commit()
        if n:
            logging.getLogger(__name__).info("%d filas de candidaturas unificadas con el catálogo", n)
    except Exception:  # noqa: BLE001
        db.rollback()
        logging.getLogger(__name__).exception("no se pudieron unificar las candidaturas")
    finally:
        db.close()


app = FastAPI(title="Actas Seccionales 2027", lifespan=lifespan)


def user(x_usuario: Optional[str] = Header(default=None)) -> str:
    return (x_usuario or "operador").strip()[:100]


def to_dict(o: Any, *exclude: str) -> dict:
    return {c.name: getattr(o, c.name) for c in o.__table__.columns if c.name not in exclude}


def get_or_404(db: Session, model, id_: int):
    o = db.get(model, id_)
    if o is None:
        raise HTTPException(404, "No encontrado")
    return o


# ============================================================================ procesos
class ProcesoIn(BaseModel):
    nombre: str
    descripcion: Optional[str] = None
    fecha_eleccion: Optional[str] = None
    juntas_esperadas: Optional[int] = None
    electores_habilitados: Optional[int] = None
    electores_max_mesa: Optional[int] = None
    carpeta_entrada: Optional[str] = None
    entrada_git_pull: Optional[bool] = False


@app.get("/api/procesos")
def list_procesos(db: Session = Depends(get_db)):
    return [to_dict(p) for p in db.scalars(select(Proceso).order_by(Proceso.id.desc()))]


@app.post("/api/procesos")
def create_proceso(body: ProcesoIn, db: Session = Depends(get_db), u: str = Depends(user)):
    first = db.scalar(select(func.count(Proceso.id))) == 0
    p = Proceso(**body.model_dump(), activo=first)
    db.add(p)
    db.flush()
    # dignidades iniciales a partir de las plantillas disponibles (editables luego)
    for t in registry().active():
        svc.ensure_dignidad(db, p.id, t.dignidad)
    audit(db, "proceso", p.id, "creado", body.model_dump(), u)
    db.commit()
    return to_dict(p)


@app.put("/api/procesos/{pid}")
def update_proceso(pid: int, body: ProcesoIn, db: Session = Depends(get_db), u: str = Depends(user)):
    p = get_or_404(db, Proceso, pid)
    if body.carpeta_entrada and not Path(body.carpeta_entrada).is_dir():
        raise HTTPException(400, f"La carpeta no existe: {body.carpeta_entrada}")
    for k, v in body.model_dump().items():
        setattr(p, k, v)
    for a in db.scalars(select(Acta).where(Acta.proceso_id == pid, Acta.estado != "confirmada")):
        svc.recompute(db, a)  # el máximo de electores por mesa afecta la validación
    audit(db, "proceso", pid, "actualizado", body.model_dump(), u)
    db.commit()
    return to_dict(p)


class BorrarProcesoIn(BaseModel):
    confirmacion: str
    releer: bool = True


@app.post("/api/procesos/{pid}/vaciar")
def vaciar_proceso(pid: int, body: BorrarProcesoIn, db: Session = Depends(get_db), u: str = Depends(user)):
    from .services import procesos
    p = get_or_404(db, Proceso, pid)
    try:
        r = procesos.vaciar(db, p, body.confirmacion, body.releer, u)
    except procesos.ProcesoError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return r


@app.post("/api/procesos/{pid}/eliminar")
def eliminar_proceso(pid: int, body: BorrarProcesoIn, db: Session = Depends(get_db), u: str = Depends(user)):
    from .services import procesos
    p = get_or_404(db, Proceso, pid)
    try:
        r = procesos.eliminar(db, p, body.confirmacion, u)
    except procesos.ProcesoError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return r


@app.get("/api/procesos/{pid}/entrada")
def inbox_status(pid: int):
    from .services import inbox
    return inbox.status(pid)


@app.post("/api/procesos/{pid}/entrada/revisar")
def inbox_scan(pid: int):
    from .services import inbox
    return inbox.scan_now(pid)


@app.post("/api/procesos/{pid}/activar")
def activate_proceso(pid: int, db: Session = Depends(get_db)):
    for p in db.scalars(select(Proceso)):
        p.activo = p.id == pid
    db.commit()
    return {"ok": True}


# ============================================================================ dignidades y grupos
class GrupoIn(BaseModel):
    codigo: str
    nombre: str
    ignorar: Optional[bool] = False
    votos_por_elector: Optional[int] = None
    escanos: Optional[int] = None


class DignidadIn(BaseModel):
    codigo: str
    nombre: str
    tipo: str = "unipersonal"
    plantilla_id: Optional[str] = None
    ambito: str = "canton"
    paginas_por_acta: Optional[int] = None
    actas_esperadas: Optional[int] = None
    orden: int = 0
    reglas_config: dict = {}
    grupos: list[GrupoIn] = []


def dignidad_out(d: Dignidad) -> dict:
    out = to_dict(d)
    out["grupos"] = [to_dict(g) for g in d.grupos]
    t = registry().templates.get(d.plantilla_id or "")
    out["reglas"] = [{**r.model_dump(), **(d.reglas_config or {}).get(r.id, {})} for r in (t.rules if t else [])]
    return out


@app.get("/api/procesos/{pid}/dignidades")
def list_dignidades(pid: int, db: Session = Depends(get_db)):
    return [dignidad_out(d) for d in db.scalars(select(Dignidad).where(Dignidad.proceso_id == pid).order_by(Dignidad.orden, Dignidad.id))]


@app.post("/api/procesos/{pid}/dignidades")
def create_dignidad(pid: int, body: DignidadIn, db: Session = Depends(get_db), u: str = Depends(user)):
    d = Dignidad(proceso_id=pid, **body.model_dump(exclude={"grupos"}))
    db.add(d)
    db.flush()
    for i, g in enumerate(body.grupos):
        db.add(GrupoElectoral(dignidad_id=d.id, orden=i, **g.model_dump()))
    audit(db, "dignidad", d.id, "creada", body.model_dump(), u)
    db.commit()
    return dignidad_out(d)


@app.put("/api/dignidades/{did}")
def update_dignidad(did: int, body: DignidadIn, db: Session = Depends(get_db), u: str = Depends(user)):
    d = get_or_404(db, Dignidad, did)
    old_rules = (d.reglas_config, d.plantilla_id, d.tipo)
    for k, v in body.model_dump(exclude={"grupos"}).items():
        setattr(d, k, v)
    existing = {g.codigo: g for g in d.grupos}
    keep = set()
    for i, g in enumerate(body.grupos):
        obj = existing.get(g.codigo) or GrupoElectoral(dignidad_id=d.id, codigo=g.codigo, nombre=g.nombre)
        obj.nombre, obj.votos_por_elector, obj.escanos, obj.orden = g.nombre, g.votos_por_elector, g.escanos, i
        obj.ignorar = bool(g.ignorar)
        db.add(obj)
        keep.add(g.codigo)
    for c, g in existing.items():
        if c not in keep:
            db.delete(g)
    if (d.reglas_config, d.plantilla_id, d.tipo) != old_rules and d.reglas_verificadas:
        d.reglas_verificadas = False  # cualquier cambio de reglas exige verificarlas de nuevo
        audit(db, "dignidad", d.id, "reglas_desverificadas", {}, u)
    audit(db, "dignidad", d.id, "actualizada", body.model_dump(), u)
    db.flush()
    for a in db.scalars(select(Acta).where(Acta.dignidad_id == d.id, Acta.estado != "confirmada")):
        db.refresh(a)
        svc.recompute(db, a)  # p. ej. al ignorar un grupo
    db.commit()
    db.refresh(d)
    return dignidad_out(d)


@app.post("/api/dignidades/{did}/verificar-reglas")
def verify_rules(did: int, verificado: bool = True, db: Session = Depends(get_db), u: str = Depends(user)):
    from datetime import datetime
    d = get_or_404(db, Dignidad, did)
    d.reglas_verificadas = verificado
    d.reglas_verificadas_por, d.reglas_verificadas_en = (u, datetime.now()) if verificado else (None, None)
    audit(db, "dignidad", d.id, "reglas_verificadas" if verificado else "reglas_desverificadas", {"reglas": d.reglas_config}, u)
    for a in db.scalars(select(Acta).where(Acta.dignidad_id == d.id, Acta.estado != "confirmada")):
        svc.recompute(db, a)
    db.commit()
    return dignidad_out(d)


# ============================================================================ organizaciones y candidatos
class OrgIn(BaseModel):
    nombre: str
    siglas: Optional[str] = None
    lista: Optional[str] = None
    color: Optional[str] = None


@app.get("/api/procesos/{pid}/organizaciones")
def list_orgs(pid: int, db: Session = Depends(get_db)):
    return [to_dict(o) for o in db.scalars(select(Organizacion).where(Organizacion.proceso_id == pid).order_by(Organizacion.nombre))]


@app.post("/api/procesos/{pid}/organizaciones")
def create_org(pid: int, body: OrgIn, db: Session = Depends(get_db)):
    o = Organizacion(proceso_id=pid, **body.model_dump())
    db.add(o)
    db.commit()
    return to_dict(o)


@app.put("/api/organizaciones/{oid}")
def update_org(oid: int, body: OrgIn, db: Session = Depends(get_db)):
    o = get_or_404(db, Organizacion, oid)
    for k, v in body.model_dump().items():
        setattr(o, k, v)
    db.commit()
    return to_dict(o)


@app.delete("/api/organizaciones/{oid}")
def delete_org(oid: int, db: Session = Depends(get_db)):
    db.delete(get_or_404(db, Organizacion, oid))
    db.commit()
    return {"ok": True}


class CandIn(BaseModel):
    dignidad_id: int
    grupo_codigo: str = "UNICO"
    etiqueta: str
    nombre: str
    organizacion_id: Optional[int] = None
    provincia: Optional[str] = None
    canton: Optional[str] = None
    circunscripcion: Optional[str] = None
    parroquia: Optional[str] = None
    orden: int = 0


def _relink_candidates(db: Session, dignidad_id: int) -> None:
    for a in db.scalars(select(Acta).where(Acta.dignidad_id == dignidad_id)):
        svc.relink_acta(db, a)


@app.get("/api/procesos/{pid}/candidatos")
def list_cands(pid: int, dignidad_id: Optional[int] = None, db: Session = Depends(get_db)):
    q = select(Candidato).where(Candidato.proceso_id == pid)
    if dignidad_id:
        q = q.where(Candidato.dignidad_id == dignidad_id)
    out = []
    for c in db.scalars(q.order_by(Candidato.dignidad_id, Candidato.grupo_codigo, Candidato.orden, Candidato.etiqueta)):
        d = to_dict(c)
        d["organizacion"] = c.organizacion.nombre if c.organizacion else None
        out.append(d)
    return out


@app.post("/api/procesos/{pid}/candidatos")
def create_cand(pid: int, body: CandIn, db: Session = Depends(get_db)):
    c = Candidato(proceso_id=pid, **{k: (v.upper() if isinstance(v, str) and k != "nombre" else v) for k, v in body.model_dump().items()})
    db.add(c)
    db.flush()
    _relink_candidates(db, c.dignidad_id)
    db.commit()
    return to_dict(c)


@app.put("/api/candidatos/{cid}")
def update_cand(cid: int, body: CandIn, db: Session = Depends(get_db)):
    c = get_or_404(db, Candidato, cid)
    for k, v in body.model_dump().items():
        setattr(c, k, v.upper() if isinstance(v, str) and k != "nombre" else v)
    _relink_candidates(db, c.dignidad_id)
    db.commit()
    return to_dict(c)


@app.delete("/api/candidatos/{cid}")
def delete_cand(cid: int, db: Session = Depends(get_db)):
    c = get_or_404(db, Candidato, cid)
    did = c.dignidad_id
    db.delete(c)
    db.flush()
    _relink_candidates(db, did)
    db.commit()
    return {"ok": True}


@app.post("/api/procesos/{pid}/candidatos/importar")
async def import_cands(pid: int, archivo: UploadFile = File(...), db: Session = Depends(get_db), u: str = Depends(user)):
    rows = data_io.read_table(archivo.filename or "", await archivo.read())
    res = data_io.import_candidatos(db, pid, rows)
    for d in db.scalars(select(Dignidad).where(Dignidad.proceso_id == pid)):
        _relink_candidates(db, d.id)
    audit(db, "candidatos", None, "importados", res, u)
    db.commit()
    return res


# ============================================================================ padrón de juntas
@app.get("/api/procesos/{pid}/juntas")
def list_juntas(pid: int, q: str = "", limit: int = 200, offset: int = 0, db: Session = Depends(get_db)):
    stmt = select(Junta).where(Junta.proceso_id == pid)
    if q:
        like = f"%{q.upper()}%"
        stmt = stmt.where(or_(Junta.provincia.like(like), Junta.canton.like(like), Junta.parroquia.like(like),
                              Junta.zona.like(like), Junta.numero.like(like)))
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(stmt.order_by(Junta.provincia, Junta.canton, Junta.parroquia, Junta.zona, Junta.genero,
                                    cast(Junta.numero, Integer)).limit(limit).offset(offset))
    return {"total": total, "items": [to_dict(j) for j in rows],
            "electores": db.scalar(select(func.sum(Junta.electores)).where(Junta.proceso_id == pid)) or 0}


class GenerarPadronIn(BaseModel):
    provincia: str = "GUAYAS"
    canton: str = "COLIMES"
    parroquia: str
    zona: str = ""
    femeninas: int = 0
    masculinas: int = 0
    dignidades: list[str] = ["ALCALDE", "CONCEJALES"]


@app.post("/api/procesos/{pid}/juntas/generar")
def generate_juntas(pid: int, body: GenerarPadronIn, db: Session = Depends(get_db), u: str = Depends(user)):
    """Juntas esperadas de una parroquia/zona sin tener el padrón detallado: N femeninas y M masculinas."""
    if not body.parroquia.strip() or (body.femeninas or 0) + (body.masculinas or 0) <= 0:
        raise HTTPException(400, "Indique la parroquia y cuántas juntas femeninas y masculinas tiene.")
    res = data_io.generar_padron(db, pid, body.provincia, body.canton, body.parroquia, body.zona or body.parroquia,
                                 body.femeninas, body.masculinas, body.dignidades)
    db.flush()
    for a in db.scalars(select(Acta).where(Acta.proceso_id == pid, Acta.junta_id.is_(None))):
        j = svc.find_junta(db, pid, {"provincia": a.provincia, "canton": a.canton, "parroquia": a.parroquia, "zona": a.zona,
                                     "junta": a.junta_numero, "genero": a.genero})
        if j:
            a.junta_id = j.id
        svc.recompute(db, a)
    audit(db, "padron", None, "generado", body.model_dump(), u)
    db.commit()
    return res


@app.post("/api/procesos/{pid}/juntas/importar")
async def import_juntas(pid: int, archivo: UploadFile = File(...), db: Session = Depends(get_db), u: str = Depends(user)):
    rows = data_io.read_table(archivo.filename or "", await archivo.read())
    res = data_io.import_juntas(db, pid, rows)
    db.flush()
    # re-agrupar actas que no se habían vinculado a una junta
    for a in db.scalars(select(Acta).where(Acta.proceso_id == pid, Acta.junta_id.is_(None))):
        j = svc.find_junta(db, pid, {"provincia": a.provincia, "canton": a.canton, "parroquia": a.parroquia, "zona": a.zona,
                                     "junta": a.junta_numero, "genero": a.genero})
        if j:
            a.junta_id = j.id
        svc.recompute(db, a)
    audit(db, "padron", None, "importado", {k: v for k, v in res.items() if k != "errores"}, u)
    db.commit()
    return res


@app.delete("/api/procesos/{pid}/juntas")
def clear_juntas(pid: int, db: Session = Depends(get_db), u: str = Depends(user)):
    for a in db.scalars(select(Acta).where(Acta.proceso_id == pid)):
        a.junta_id = None
    for j in db.scalars(select(Junta).where(Junta.proceso_id == pid)):
        db.delete(j)
    audit(db, "padron", None, "vaciado", {}, u)
    db.commit()
    return {"ok": True}


# ============================================================================ carga de documentos
@app.post("/api/procesos/{pid}/documentos")
async def upload(pid: int, archivos: list[UploadFile] = File(...), db: Session = Depends(get_db), u: str = Depends(user)):
    get_or_404(db, Proceso, pid)
    out = []
    for f in archivos:
        name = Path(f.filename or "archivo").name
        if Path(name).suffix.lower() not in SUPPORTED:
            out.append({"archivo": name, "estado": "rechazado", "mensaje": "Formato no soportado (PDF, JPG, JPEG, PNG)"})
            continue
        tmp = settings.uploads_dir / f"_subiendo_{name}"
        with open(tmp, "wb") as fh:
            shutil.copyfileobj(f.file, fh)
        sha = file_sha256(tmp)
        prev = db.scalar(select(Documento).where(Documento.proceso_id == pid, Documento.sha256 == sha,
                                                 Documento.estado != "duplicado"))
        dest = settings.uploads_dir / f"{sha[:16]}_{name}"  # el original se conserva intacto
        if not dest.exists():
            tmp.replace(dest)
        else:
            tmp.unlink(missing_ok=True)
        doc = Documento(proceso_id=pid, nombre_archivo=name, sha256=sha, ruta=str(dest), tamano=dest.stat().st_size,
                        usuario=u, estado="duplicado" if prev else "pendiente",
                        duplicado_de=prev.id if prev else None,
                        mensaje=f"Archivo idéntico al documento #{prev.id} ({prev.nombre_archivo}); no se procesa" if prev else None)
        db.add(doc)
        db.flush()
        audit(db, "documento", doc.id, "subido", {"archivo": name, "sha256": sha, "duplicado_de": doc.duplicado_de}, u)
        out.append({"id": doc.id, "archivo": name, "estado": doc.estado, "mensaje": doc.mensaje})
    db.commit()
    return out


@app.get("/api/procesos/{pid}/documentos")
def list_docs(pid: int, limit: int = 300, db: Session = Depends(get_db)):
    docs = db.scalars(select(Documento).where(Documento.proceso_id == pid).order_by(Documento.id.desc()).limit(limit)).all()
    cnt = dict(db.execute(select(Documento.estado, func.count()).where(Documento.proceso_id == pid).group_by(Documento.estado)).all())
    items = []
    for d in docs:
        x = to_dict(d, "ruta")
        x["actas"] = len([p for p in d.paginas if p.estado not in ("ignorada", "no_soportada")])
        x["no_soportadas"] = len([p for p in d.paginas if p.estado == "no_soportada"])
        x["ignoradas"] = len([p for p in d.paginas if p.estado == "ignorada"])
        items.append(x)
    return {"items": items, "conteo": cnt}


@app.post("/api/documentos/{did}/reprocesar")
def reprocess(did: int, db: Session = Depends(get_db), u: str = Depends(user)):
    d = get_or_404(db, Documento, did)
    for p in list(d.paginas):
        a = p.acta
        if a is not None and a.estado == "confirmada":
            raise HTTPException(409, f"El acta #{a.id} está confirmada; reábrala antes de reprocesar.")
    affected = set()
    for p in list(d.paginas):
        if p.acta:
            for c in [c for c in p.acta.campos if c.pagina_id == p.id]:
                db.delete(c)
            affected.add(p.acta_id)
        db.delete(p)
    d.estado, d.progreso, d.mensaje = "pendiente", 0.0, None
    db.flush()
    for aid in affected:
        a = db.get(Acta, aid)
        if a is not None:
            db.refresh(a)
            if not a.paginas:
                db.delete(a)
            else:
                svc.recompute(db, a)
    audit(db, "documento", did, "reprocesar", {}, u)
    db.commit()
    return {"ok": True}


# ============================================================================ actas y revisión
def acta_summary(a: Acta) -> dict:
    x = to_dict(a, "validacion")
    x["fallas"] = [f["rule_id"] for f in a.validacion or [] if f["status"] == "falla"]
    x["paginas_recibidas"] = len([p for p in a.paginas if p.estado != "duplicada"])
    x["paginas_duplicadas"] = len([p for p in a.paginas if p.estado == "duplicada"])
    camp = svc.active_campos(a)
    x["campos"] = len(camp)
    x["campos_confirmados"] = sum(1 for c in camp if c.valor_confirmado is not None)
    x["campos_alerta"] = sum(1 for c in camp if {f for f in (c.flags or []) if not f.startswith("letras:")}
                             - {"celda_inferida", "nombre_unificado"})
    x["electores"] = a.junta.electores if a.junta else None
    return x


@app.get("/api/procesos/{pid}/actas")
def list_actas(pid: int, estado: Optional[str] = None, dignidad: Optional[str] = None, q: str = "",
               parroquia: str = "", zona: str = "", genero: str = "", junta: str = "",
               limit: int = 2000, db: Session = Depends(get_db)):
    stmt = select(Acta).where(Acta.proceso_id == pid)
    if parroquia:
        stmt = stmt.where(Acta.parroquia == parroquia)
    if zona:
        stmt = stmt.where(Acta.zona == zona)
    if genero:
        stmt = stmt.where(Acta.genero == genero)
    if junta.strip():
        stmt = stmt.where(Acta.junta_numero == svc.junta_num(junta))
    if estado:
        stmt = stmt.where(Acta.estado.in_(estado.split(",")))
    if dignidad:
        stmt = stmt.where(Acta.dignidad_codigo == dignidad)
    if q:
        like = f"%{q.upper()}%"
        stmt = stmt.where(or_(Acta.provincia.like(like), Acta.canton.like(like), Acta.parroquia.like(like),
                              Acta.junta_numero.like(like), Acta.codigo_acta.like(like)))
    rows = db.scalars(stmt.order_by(Acta.parroquia, Acta.zona, cast(Acta.junta_numero, Integer), Acta.genero,
                                    Acta.dignidad_codigo, Acta.id).limit(limit)).all()
    cnt = dict(db.execute(select(Acta.estado, func.count()).where(Acta.proceso_id == pid).group_by(Acta.estado)).all())
    dup = db.scalar(select(func.count(Pagina.id)).join(Documento).where(Documento.proceso_id == pid, Pagina.estado == "duplicada"))
    cnt["duplicada"] = dup or 0
    return {"items": [acta_summary(a) for a in rows], "conteo": cnt}


@app.get("/api/procesos/{pid}/lugares")
def list_places(pid: int, db: Session = Depends(get_db)):
    """Parroquias y zonas con actas (o en el padrón), para segmentar revisión y resultados."""
    out: dict[tuple, int] = {}
    for par, zon, n in db.execute(select(Acta.parroquia, Acta.zona, func.count()).where(Acta.proceso_id == pid)
                                  .group_by(Acta.parroquia, Acta.zona)).all():
        out[(par or "", zon or "")] = n
    for par, zon in db.execute(select(Junta.parroquia, Junta.zona).where(Junta.proceso_id == pid).distinct()).all():
        out.setdefault((par or "", zon or ""), 0)
    return [{"parroquia": k[0], "zona": k[1], "actas": n} for k, n in sorted(out.items())]


@app.get("/api/actas/{aid}")
def get_acta(aid: int, db: Session = Depends(get_db)):
    a = get_or_404(db, Acta, aid)
    x = acta_summary(a)
    x["validacion"] = a.validacion
    x["dignidad"] = dignidad_out(a.dignidad) if a.dignidad else None
    x["junta"] = to_dict(a.junta) if a.junta else None
    x["paginas"] = [{**to_dict(p), "documento": p.documento.nombre_archivo} for p in sorted(a.paginas, key=lambda p: (p.pagina_num or 0, p.id))]
    order = {"total_sufragantes": 0, "blancos": 1, "nulos": 2, "candidato": 3}
    gorder = {g.codigo: g.orden for g in (a.dignidad.grupos if a.dignidad else [])}
    pnum = {p.id: (p.pagina_num or 0, p.id) for p in a.paginas}
    campos = sorted(a.campos, key=lambda c: (pnum.get(c.pagina_id, (0, 0)), c.tipo != "total_sufragantes",
                                             gorder.get(c.grupo or "", 99), order.get(c.tipo, 9),
                                             # formato real: orden de aparición en el acta; formato con letras: A, B, C...
                                             (c.bbox or [0, 0])[1] if c.etiqueta_fuente == "nombre_impreso" else 0,
                                             len(c.etiqueta or ""), c.etiqueta or ""))
    dup_pages = {p.id for p in a.paginas if p.estado == "duplicada"}
    ign = svc.ignored_groups(a)
    x["campos_detalle"] = [{**to_dict(c), "candidato": c.candidato.nombre if c.candidato else None,
                            "organizacion": c.candidato.organizacion.nombre if c.candidato and c.candidato.organizacion else None,
                            "descartada": "descartada" in (c.flags or []),
                            "inactivo": c.pagina_id in dup_pages or c.grupo in ign or "descartada" in (c.flags or [])}
                           for c in campos]
    x["historial"] = [to_dict(h) for h in db.scalars(select(HistorialCampo).where(HistorialCampo.acta_id == aid).order_by(HistorialCampo.fecha.desc()))]
    x["auditoria"] = [to_dict(h) for h in db.scalars(select(Auditoria).where(Auditoria.entidad == "acta", Auditoria.entidad_id == aid).order_by(Auditoria.fecha.desc()))]
    return x


@app.get("/api/actas/{aid}/siguiente")
def next_acta(aid: int, estado: str = "requiere_revision,inconsistente,procesada", db: Session = Depends(get_db)):
    a = get_or_404(db, Acta, aid)
    n = db.scalar(select(Acta).where(Acta.proceso_id == a.proceso_id, Acta.id > aid, Acta.estado.in_(estado.split(",")))
                  .order_by(Acta.id)) or db.scalar(select(Acta).where(Acta.proceso_id == a.proceso_id, Acta.id != aid,
                                                                       Acta.estado.in_(estado.split(","))).order_by(Acta.id))
    return {"id": n.id if n else None}


class CampoIn(BaseModel):
    accion: str  # confirmar | corregir | limpiar
    valor: Optional[int] = None
    motivo: Optional[str] = None


@app.put("/api/campos/{cid}")
def update_campo(cid: int, body: CampoIn, db: Session = Depends(get_db), u: str = Depends(user)):
    c = get_or_404(db, Campo, cid)
    try:
        svc.update_campo(db, c, body.accion, body.valor, body.motivo, u)
    except svc.ReviewError as e:
        raise HTTPException(409, str(e))
    db.commit()
    return {"campo": to_dict(c), "acta": acta_summary(c.acta), "validacion": c.acta.validacion}


class AsignarIn(BaseModel):
    grupo: Optional[str] = None
    etiqueta: Optional[str] = None
    nombre: Optional[str] = None


@app.get("/api/actas/{aid}/opciones")
def acta_options(aid: int, db: Session = Depends(get_db)):
    """Candidaturas disponibles para asignar o agregar filas a mano."""
    a = get_or_404(db, Acta, aid)
    return {"candidatos": svc.candidate_options(db, a)}


@app.put("/api/campos/{cid}/candidato")
def assign_candidate(cid: int, body: AsignarIn, db: Session = Depends(get_db), u: str = Depends(user)):
    c = get_or_404(db, Campo, cid)
    try:
        svc.assign_candidate(db, c, body.grupo, body.etiqueta or "", body.nombre, u)
    except svc.ReviewError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return {"ok": True}


class FilaIn(BaseModel):
    tipo: str = "candidato"
    grupo: Optional[str] = None
    etiqueta: Optional[str] = None
    nombre: Optional[str] = None
    valor: int
    pagina_id: Optional[int] = None


@app.post("/api/actas/{aid}/filas")
def add_row(aid: int, body: FilaIn, db: Session = Depends(get_db), u: str = Depends(user)):
    a = get_or_404(db, Acta, aid)
    try:
        c = svc.add_row(db, a, body.tipo, body.grupo, body.etiqueta, body.nombre, body.valor, u, body.pagina_id)
    except svc.ReviewError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return {"id": c.id}


class DescartarIn(BaseModel):
    motivo: Optional[str] = None
    restaurar: bool = False


@app.post("/api/campos/{cid}/descartar")
def discard_row(cid: int, body: DescartarIn, db: Session = Depends(get_db), u: str = Depends(user)):
    c = get_or_404(db, Campo, cid)
    try:
        svc.discard_row(db, c, body.motivo, u, restaurar=body.restaurar)
    except svc.ReviewError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return {"ok": True}


class MotivoIn(BaseModel):
    motivo: Optional[str] = None


@app.post("/api/actas/{aid}/confirmar")
def confirm(aid: int, body: MotivoIn, db: Session = Depends(get_db), u: str = Depends(user)):
    a = get_or_404(db, Acta, aid)
    try:
        svc.confirm_acta(db, a, u, body.motivo)
    except svc.ReviewError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    try:  # recortes confirmados -> dataset para afinar el modelo de dígitos
        from .services.dataset import export_acta
        export_acta(a)
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).exception("no se pudo exportar el dataset de dígitos")
    return acta_summary(a)


@app.post("/api/actas/{aid}/reabrir")
def reopen(aid: int, body: MotivoIn, db: Session = Depends(get_db), u: str = Depends(user)):
    a = get_or_404(db, Acta, aid)
    svc.reopen_acta(db, a, u, body.motivo)
    db.commit()
    return acta_summary(a)


@app.post("/api/actas/{aid}/revalidar")
def revalidate(aid: int, db: Session = Depends(get_db)):
    a = get_or_404(db, Acta, aid)
    svc.recompute(db, a)
    db.commit()
    return acta_summary(a)


class PaginaIn(BaseModel):
    cambios: dict


@app.put("/api/paginas/{pgid}")
def update_pagina(pgid: int, body: PaginaIn, db: Session = Depends(get_db), u: str = Depends(user)):
    p = get_or_404(db, Pagina, pgid)
    try:
        a = svc.update_pagina_ident(db, p, body.cambios, u)
    except svc.ReviewError as e:
        raise HTTPException(409, str(e))
    db.commit()
    return {"acta_id": a.id}


@app.get("/api/paginas/{pgid}/escaneo")
def page_scan(pgid: int, db: Session = Depends(get_db)):
    """La página COMPLETA tal como se subió (sin recortes del sistema), para revisarla a simple vista."""
    pag = get_or_404(db, Pagina, pgid)
    src = Path(pag.documento.ruta)
    if not src.is_file():
        raise HTTPException(404, "El archivo subido ya no está disponible")
    if src.suffix.lower() != ".pdf":
        return FileResponse(src)
    out = settings.processed_dir / f"doc{pag.documento_id:06d}" / f"p{pag.page_index + 1:03d}_escaneo.jpg"
    if not out.is_file():
        import pymupdf
        out.parent.mkdir(parents=True, exist_ok=True)
        with pymupdf.open(str(src)) as d:
            page = d[pag.page_index]
            zoom = min(2.5, 2200 / max(page.rect.width, page.rect.height))
            page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False).save(str(out), jpg_quality=88)
    return FileResponse(out)


@app.get("/api/procesos/{pid}/duplicadas")
def list_duplicates(pid: int, db: Session = Depends(get_db)):
    """Páginas que no suman por ser duplicadas, con a qué acta quedaron unidas, para verificar que de verdad
    sean la misma junta (si no, se corrige su identificación y pasan a su propia acta)."""
    rows = db.execute(select(Pagina, Documento).join(Documento, Pagina.documento_id == Documento.id)
                      .where(Documento.proceso_id == pid, Pagina.estado == "duplicada")).all()
    out = []
    for pag, doc in rows:
        a = pag.acta
        orig = db.get(Pagina, pag.duplicada_de) if pag.duplicada_de else None
        diff = bool(a and any(i.get("code") == "pagina_duplicada_con_diferencias" and i.get("pagina_id") == pag.id
                              for i in (a.incidencias or [])))
        out.append({"pagina_id": pag.id, "archivo": doc.nombre_archivo, "pagina": pag.page_index + 1,
                    "mismo_archivo": bool(orig and orig.documento.sha256 == doc.sha256),
                    "archivo_original": orig.documento.nombre_archivo if orig else None,
                    "ident_leida": pag.ident, "codigo_leido": pag.codigo_acta, "acta_id": a.id if a else None,
                    "acta": f"{a.dignidad_codigo} · {a.parroquia or '?'} · junta {a.junta_numero or '?'} {a.genero or ''}" if a else None,
                    "acta_codigo": a.codigo_acta if a else None, "acta_estado": a.estado if a else None,
                    "valores_distintos": diff})
    return out


@app.get("/api/archivo")
def serve_file(ruta: str):
    """Sirve imágenes generadas, solo dentro de la carpeta de datos."""
    p = Path(ruta).resolve()
    base = settings.data_dir.resolve()
    if base not in p.parents or not p.is_file():
        raise HTTPException(404, "Archivo no disponible")
    return FileResponse(p)


# ============================================================================ dashboard y reportes
@app.get("/api/procesos/{pid}/dashboard")
def get_dashboard(pid: int, provincia: str = "", canton: str = "", parroquia: str = "", zona: str = "", genero: str = "",
                  db: Session = Depends(get_db)):
    return data_io.dashboard(db, pid, filtros={"provincia": provincia, "canton": canton, "parroquia": parroquia,
                                               "zona": zona, "genero": genero})


REPORTES = {"consolidado": "Consolidado general", "dignidad": "Resultados por dignidad", "candidato": "Resultados por candidato",
            "junta": "Resultados por junta", "faltantes": "Actas faltantes", "inconsistentes": "Actas inconsistentes",
            "historial": "Historial de correcciones", "suma": "Actas con inconsistencias (suma y candidatos)"}


@app.get("/api/procesos/{pid}/inconsistencias-suma")
def sum_issues(pid: int, db: Session = Depends(get_db)):
    return data_io.inconsistencias_suma(db, pid)


@app.get("/api/procesos/{pid}/reportes/{tipo}")
def get_report(pid: int, tipo: str, db: Session = Depends(get_db)):
    if tipo not in REPORTES:
        raise HTTPException(404, "Reporte desconocido")
    data = data_io.report_xlsx(db, pid, tipo)
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{tipo}_proceso{pid}.xlsx"'})


@app.get("/api/procesos/{pid}/avance.html")
def get_avance(pid: int, ver: bool = False, db: Session = Depends(get_db)):
    from datetime import datetime
    html = data_io.avance_html(db, pid)
    name = f"avance_{datetime.now().strftime('%Y%m%d_%H%M')}.html"
    disp = "inline" if ver else f'attachment; filename="{name}"'
    return Response(html, media_type="text/html; charset=utf-8", headers={"Content-Disposition": disp})


# ============================================================================ plantillas y sistema
@app.get("/api/plantillas")
def list_templates():
    reg = registry()
    reg.reload()
    return {"plantillas": [t.model_dump() for t in reg.all()], "errores": reg.errors}


@app.get("/api/sistema")
def system_info():
    p = pipeline()
    ocr = p.ocr
    return {"motor_ocr": ocr.name if ocr else None, "modelo_digitos": p.digits.card, "datos": str(settings.data_dir),
            "plantillas": list(registry().templates)}


@app.post("/api/sistema/respaldo")
def make_backup(u: str = Depends(user), db: Session = Depends(get_db)):
    path = data_io.backup()
    audit(db, "sistema", None, "respaldo", {"archivo": path.name}, u)
    db.commit()
    return FileResponse(path, filename=path.name, media_type="application/zip")


@app.post("/api/sistema/restaurar")
async def restore_backup(archivo: UploadFile = File(...), confirmar: str = Form(...)):
    if confirmar != "RESTAURAR":
        raise HTTPException(400, "Escriba RESTAURAR para confirmar")
    tmp = settings.backups_dir / "_restaurar.zip"
    tmp.write_bytes(await archivo.read())
    worker.stop()
    try:
        data_io.restore(tmp)
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        tmp.unlink(missing_ok=True)
        worker.start()
    return {"ok": True, "mensaje": "Respaldo restaurado. Recargue la página."}


# ============================================================================ interfaz web (archivos estáticos)
def _logo() -> Optional[Path]:
    for name in ("logo.png", "logo.jpg", "logo.ico"):
        p = settings.root / name
        if p.is_file():
            return p
    return None


@app.get("/logo")
@app.get("/favicon.ico")
def logo():
    """Logo de la carpeta raíz del proyecto (logo.png) usado como ícono de la página."""
    p = _logo()
    if p is None:
        raise HTTPException(404, "Coloque logo.png en la carpeta raíz del proyecto")
    return FileResponse(p, headers={"Cache-Control": "no-cache"})


@app.get("/")
def index():
    return RedirectResponse("/web/index.html")


app.mount("/web", StaticFiles(directory=str(WEB), html=True), name="web")
