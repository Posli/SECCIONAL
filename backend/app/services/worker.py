"""Cola de procesamiento en segundo plano (un hilo; los documentos se procesan en orden de llegada)."""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime
from pathlib import Path

from sqlalchemy import select

from ..config import settings
from ..db import SessionLocal
from ..models import Documento
from .actas import register_result
from .common import audit
from .engine import pipeline

log = logging.getLogger(__name__)
_stop = threading.Event()
_thread: threading.Thread | None = None


def _process(doc_id: int) -> None:
    db = SessionLocal()
    try:
        doc = db.get(Documento, doc_id)
        if doc is None:
            return  # el documento se borró (proceso vaciado o eliminado)
        doc.estado, doc.progreso, doc.mensaje = "procesando", 0.0, None
        db.commit()
        out = settings.processed_dir / f"doc{doc.id:06d}"

        def progress(msg: str, frac: float) -> None:
            doc.progreso, doc.mensaje = round(frac, 3), msg
            db.commit()

        results = pipeline().process_file(Path(doc.ruta), out, progress)
        for i, r in enumerate(results):
            jp = out / f"resultado_{i + 1:02d}.json"
            jp.write_text(json.dumps(r.data, indent=2, ensure_ascii=False), encoding="utf-8")
            r.data["_json_path"] = str(jp)
            register_result(db, doc, r.data)
        errors = sum(1 for r in results if r.data.get("status") == "error")
        ign = [r.data for r in results if r.data.get("status") == "ignorada"]
        nosop = [r.data for r in results if r.data.get("status") == "no_soportada"]
        doc.estado = "error" if results and errors == len(results) else ("ignorado" if results and len(ign) == len(results) else "procesado")
        doc.progreso, doc.procesado_en = 1.0, datetime.now()
        validas = len(results) - errors - len(ign) - len(nosop)
        doc.mensaje = f"{validas} acta(s) procesada(s)" + (f", {errors} con error" if errors else "") + \
            (f", {len(ign)} de otras dignidades ignorada(s): {ign[0].get('titulo', '')[:80]}" if ign else "") + \
            (f" · ATENCIÓN: {len(nosop)} con formato sin plantilla (no se suman): {nosop[0].get('titulo', '')[:80]}" if nosop else "")
        audit(db, "documento", doc.id, "procesado", {"actas": len(results), "errores": errors}, doc.usuario)
        db.commit()
    except Exception as e:  # noqa: BLE001
        log.exception("error procesando documento %s", doc_id)
        db.rollback()
        doc = db.get(Documento, doc_id)
        if doc is not None:
            doc.estado, doc.mensaje = "error", f"{type(e).__name__}: {e}"
            db.commit()
    finally:
        db.close()


def _loop() -> None:
    # documentos que quedaron "procesando" por un cierre inesperado vuelven a la cola
    db = SessionLocal()
    for d in db.scalars(select(Documento).where(Documento.estado == "procesando")):
        d.estado = "pendiente"
    db.commit()
    db.close()
    from . import inbox

    last_scan = 0.0
    while not _stop.is_set():
        if time.time() - last_scan > inbox.INTERVALO_S:
            last_scan = time.time()
            try:
                inbox.scan_all()  # carpeta de entrada (git pull + archivos nuevos)
            except Exception:  # noqa: BLE001
                log.exception("carpeta de entrada")
        db = SessionLocal()
        doc = db.scalar(select(Documento).where(Documento.estado == "pendiente").order_by(Documento.id))
        db.close()
        if doc is None:
            time.sleep(1.0)
            continue
        _process(doc.id)


def start() -> None:
    global _thread
    if _thread is None or not _thread.is_alive():
        _stop.clear()
        _thread = threading.Thread(target=_loop, name="cola-actas", daemon=True)
        _thread.start()


def stop() -> None:
    _stop.set()
