"""Carpeta de entrada: el sistema revisa periódicamente una carpeta (por ejemplo un repositorio git
donde las personas de cada junta suben sus actas) y pone en cola SOLO los archivos nuevos.

- Si la carpeta es un repositorio git y la opción está activa, primero ejecuta `git pull --ff-only`
  (usa las credenciales ya configuradas en el PC; no guarda contraseñas).
- Un archivo se reconoce por su contenido (SHA-256): renombrarlo o volverlo a subir no lo duplica.
- Nunca modifica ni borra archivos de la carpeta de entrada.
"""
from __future__ import annotations

import logging
import shutil
import subprocess
import threading
from datetime import datetime
from pathlib import Path

from sqlalchemy import select

from ocr.loader import SUPPORTED, file_sha256

from ..config import settings
from ..db import SessionLocal
from ..models import Documento, Proceso
from .common import audit

log = logging.getLogger(__name__)
INTERVALO_S = 60
_seen: dict[str, tuple[float, int]] = {}
_status: dict[int, dict] = {}
_lock = threading.Lock()


def status(pid: int) -> dict:
    return _status.get(pid, {"estado": "sin revisar"})


def _git_pull(folder: Path) -> str:
    try:
        r = subprocess.run(["git", "-C", str(folder), "pull", "--ff-only"], capture_output=True, text=True, timeout=180)
        out = (r.stdout + r.stderr).strip().splitlines()
        return ("ok: " if r.returncode == 0 else "error: ") + (out[-1] if out else "")
    except FileNotFoundError:
        return "error: git no está instalado o no está en el PATH"
    except subprocess.TimeoutExpired:
        return "error: git pull tardó demasiado (revise la conexión)"


def scan_now(pid: int) -> dict:
    with _lock:
        db = SessionLocal()
        try:
            p = db.get(Proceso, pid)
            if p is None or not p.carpeta_entrada:
                return {"estado": "sin carpeta configurada"}
            folder = Path(p.carpeta_entrada)
            st = {"carpeta": str(folder), "revisado": datetime.now().isoformat(timespec="seconds"), "nuevos": 0, "git": None}
            if not folder.is_dir():
                st["estado"] = "error: la carpeta no existe"
                _status[pid] = st
                return st
            if p.entrada_git_pull and (folder / ".git").exists():
                st["git"] = _git_pull(folder)
            known = set(db.scalars(select(Documento.sha256).where(Documento.proceso_id == pid)))
            nuevos = []
            for f in sorted(folder.rglob("*")):
                if not f.is_file() or f.suffix.lower() not in SUPPORTED or ".git" in f.parts:
                    continue
                key = f"{pid}|{f}"
                sig = (f.stat().st_mtime, f.stat().st_size)
                if _seen.get(key) == sig:
                    continue
                sha = file_sha256(f)
                _seen[key] = sig
                if sha in known:
                    continue
                dest = settings.uploads_dir / f"{sha[:16]}_{f.name}"
                if not dest.exists():
                    shutil.copy2(f, dest)  # copia: el archivo de la carpeta de entrada no se toca
                doc = Documento(proceso_id=pid, nombre_archivo=str(f.relative_to(folder)), sha256=sha, ruta=str(dest),
                                tamano=dest.stat().st_size, usuario="carpeta de entrada", estado="pendiente")
                db.add(doc)
                db.flush()
                audit(db, "documento", doc.id, "subido_desde_carpeta", {"archivo": str(f), "sha256": sha}, "carpeta de entrada")
                known.add(sha)
                nuevos.append(f.name)
            db.commit()
            st.update(estado="ok", nuevos=len(nuevos), archivos=nuevos[:50])
            _status[pid] = st
            return st
        except Exception as e:  # noqa: BLE001
            log.exception("error revisando carpeta de entrada")
            db.rollback()
            st = {"estado": f"error: {e}", "revisado": datetime.now().isoformat(timespec="seconds")}
            _status[pid] = st
            return st
        finally:
            db.close()


def scan_all() -> None:
    db = SessionLocal()
    try:
        pids = [p.id for p in db.scalars(select(Proceso).where(Proceso.activo.is_(True), Proceso.carpeta_entrada.is_not(None)))]
    finally:
        db.close()
    for pid in pids:
        scan_now(pid)
