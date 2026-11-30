from __future__ import annotations

import difflib
import re
import unicodedata
from typing import Any, Optional

from sqlalchemy.orm import Session

from ..models import Auditoria


def norm(s: Optional[str]) -> str:
    """Normaliza nombres territoriales para comparar: mayúsculas, sin tildes, espacios simples."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).upper().replace("Ñ", "N")
    s = re.sub(r"[^A-Z0-9 ]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def compact(s: Optional[str]) -> str:
    return norm(s).replace(" ", "")


def similar(a: Optional[str], b: Optional[str]) -> float:
    a, b = compact(a), compact(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def audit(db: Session, entidad: str, entidad_id: Optional[int], accion: str, detalle: dict[str, Any] | None = None,
          usuario: Optional[str] = None) -> None:
    db.add(Auditoria(entidad=entidad, entidad_id=entidad_id, accion=accion, detalle=detalle or {}, usuario=usuario))


def junta_num(v: Optional[str]) -> Optional[str]:
    if not v:
        return None
    m = re.search(r"\d+", str(v))
    return str(int(m.group(0))) if m else None  # "0001", "001", "01" y "1" -> "1" (el número entero)


def junta_sort(v: Optional[str]) -> tuple:
    """Orden numérico de juntas (2 antes que 10)."""
    m = re.search(r"\d+", str(v or ""))
    return (0, int(m.group(0))) if m else (1, str(v or ""))


def genero_code(v: Optional[str]) -> Optional[str]:
    n = norm(v)
    if not n:
        return None
    if n.startswith("F") or "FEMEN" in n or "MUJER" in n:
        return "F"
    if n.startswith("M") or "MASCUL" in n or "HOMBRE" in n:
        return "M"
    if n.startswith("X") or "MIXT" in n:
        return "X"
    return None
