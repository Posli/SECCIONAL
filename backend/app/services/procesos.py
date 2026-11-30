"""Vaciar o eliminar un proceso (por ejemplo, tras subir actas mal leídas para empezar de nuevo)."""
from __future__ import annotations

import logging
import shutil
from pathlib import Path

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from ..config import settings
from ..models import Acta, Campo, Documento, HistorialCampo, Pagina, Proceso
from .common import audit, compact

log = logging.getLogger(__name__)


class ProcesoError(Exception):
    pass


def _check(db: Session, p: Proceso, confirmacion: str) -> None:
    if compact(confirmacion) != compact(p.nombre):
        raise ProcesoError(f"Para confirmar escriba exactamente el nombre del proceso: «{p.nombre}».")
    if db.scalar(select(Documento.id).where(Documento.proceso_id == p.id, Documento.estado == "procesando").limit(1)):
        raise ProcesoError("Hay un documento leyéndose en este momento. Espere a que termine (unos segundos) y vuelva a intentarlo.")


def _remove_files(docs: list[Documento]) -> None:
    for d in docs:
        try:
            f = Path(d.ruta)
            if f.is_file() and settings.uploads_dir in f.resolve().parents:
                f.unlink()
        except OSError:
            log.warning("no se pudo borrar %s", d.ruta)
        shutil.rmtree(settings.processed_dir / f"doc{d.id:06d}", ignore_errors=True)


def _clear_readings(db: Session, pid: int) -> int:
    """Borra actas, páginas, campos e historial del proceso. Devuelve cuántas actas había."""
    acta_ids = list(db.scalars(select(Acta.id).where(Acta.proceso_id == pid)))
    doc_ids = list(db.scalars(select(Documento.id).where(Documento.proceso_id == pid)))
    if acta_ids:
        db.execute(delete(HistorialCampo).where(HistorialCampo.acta_id.in_(acta_ids)))
        db.execute(delete(Campo).where(Campo.acta_id.in_(acta_ids)))
    if doc_ids:
        db.execute(delete(Pagina).where(Pagina.documento_id.in_(doc_ids)))
    if acta_ids:
        db.execute(delete(Acta).where(Acta.id.in_(acta_ids)))
    return len(acta_ids)


def vaciar(db: Session, p: Proceso, confirmacion: str, releer: bool, usuario: str) -> dict:
    """Quita todas las actas leídas del proceso, conservando su configuración (dignidades, candidatos, juntas,
    totales esperados, carpeta de entrada).

    releer=True: los archivos ya subidos se vuelven a leer desde cero (con la versión actual del lector).
    releer=False: también se borran los archivos subidos (se vuelven a subir después)."""
    _check(db, p, confirmacion)
    docs = list(db.scalars(select(Documento).where(Documento.proceso_id == p.id)))
    n_actas = _clear_readings(db, p.id)
    if releer:
        db.execute(update(Documento).where(Documento.proceso_id == p.id, Documento.estado != "duplicado")
                   .values(estado="pendiente", progreso=0.0, mensaje=None, procesado_en=None))
        for d in docs:
            shutil.rmtree(settings.processed_dir / f"doc{d.id:06d}", ignore_errors=True)
    else:
        db.execute(delete(Documento).where(Documento.proceso_id == p.id))
        _remove_files(docs)
    audit(db, "proceso", p.id, "vaciado", {"actas": n_actas, "documentos": len(docs), "releer": releer}, usuario)
    return {"actas_borradas": n_actas, "documentos": len(docs), "releer": releer}


def eliminar(db: Session, p: Proceso, confirmacion: str, usuario: str) -> dict:
    """Elimina el proceso completo (configuración, actas y archivos subidos)."""
    _check(db, p, confirmacion)
    docs = list(db.scalars(select(Documento).where(Documento.proceso_id == p.id)))
    n_actas = _clear_readings(db, p.id)
    db.execute(delete(Documento).where(Documento.proceso_id == p.id))
    was_active, nombre, pid = p.activo, p.nombre, p.id
    db.delete(p)
    db.flush()
    if was_active:
        other = db.scalar(select(Proceso).order_by(Proceso.id.desc()))
        if other:
            other.activo = True
    _remove_files(docs)
    audit(db, "proceso", pid, "eliminado", {"nombre": nombre, "actas": n_actas, "documentos": len(docs)}, usuario)
    return {"actas_borradas": n_actas, "documentos": len(docs)}
