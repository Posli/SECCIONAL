"""Convierte números escritos en letras en español ("CIENTO VEINTE Y TRES") a entero.

Tolerante a errores de OCR de letra manuscrita (p. ej. "CSRO" -> CERO) mediante coincidencia
aproximada con el vocabulario. Devuelve None si no se puede interpretar con seguridad.
"""
from __future__ import annotations

import difflib
import re
import unicodedata
from typing import Optional

UNITS = {"CERO": 0, "UNO": 1, "UN": 1, "UNA": 1, "DOS": 2, "TRES": 3, "CUATRO": 4, "CINCO": 5, "SEIS": 6, "SIETE": 7,
         "OCHO": 8, "NUEVE": 9, "DIEZ": 10, "ONCE": 11, "DOCE": 12, "TRECE": 13, "CATORCE": 14, "QUINCE": 15,
         "DIECISEIS": 16, "DIECISIETE": 17, "DIECIOCHO": 18, "DIECINUEVE": 19, "VEINTE": 20, "VEINTIUNO": 21,
         "VEINTIUN": 21, "VEINTIDOS": 22, "VEINTITRES": 23, "VEINTICUATRO": 24, "VEINTICINCO": 25, "VEINTISEIS": 26,
         "VEINTISIETE": 27, "VEINTIOCHO": 28, "VEINTINUEVE": 29}
TENS = {"TREINTA": 30, "CUARENTA": 40, "CINCUENTA": 50, "SESENTA": 60, "SETENTA": 70, "OCHENTA": 80, "NOVENTA": 90}
HUNDREDS = {"CIEN": 100, "CIENTO": 100, "DOSCIENTOS": 200, "TRESCIENTOS": 300, "CUATROCIENTOS": 400,
            "QUINIENTOS": 500, "SEISCIENTOS": 600, "SETECIENTOS": 700, "OCHOCIENTOS": 800, "NOVECIENTOS": 900}
VOCAB = {**UNITS, **TENS, **HUNDREDS}
CONNECTORS = {"Y", "I"}
_SORTED = sorted(VOCAB, key=len, reverse=True)


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).upper()
    s = s.replace("0", "O").replace("1", "I").replace("5", "S").replace("8", "B")
    return re.sub(r"[^A-Z ]", " ", s)


def _match(tok: str) -> Optional[str]:
    if tok in VOCAB or tok in CONNECTORS:
        return tok
    cut = 0.72 if len(tok) >= 4 else 0.6
    m = difflib.get_close_matches(tok, list(VOCAB), n=1, cutoff=cut)
    return m[0] if m else None


def _segment(tok: str) -> Optional[list[str]]:
    """Separa palabras pegadas por el OCR: 'CIENTOVEINTE' -> ['CIENTO', 'VEINTE']."""
    out, i = [], 0
    while i < len(tok):
        for w in _SORTED + ["Y"]:
            if tok.startswith(w, i):
                out.append(w)
                i += len(w)
                break
        else:
            return None
    return out


def _parse_words(words: list[str]) -> Optional[int]:
    words = [w for w in words if w not in CONNECTORS]
    if not words:
        return None
    if "CERO" in words:
        return 0 if len(words) == 1 else None
    total = 0
    for idx, w in enumerate(words):
        v = VOCAB[w]
        rest = total % 100
        if w in HUNDREDS:
            if idx != 0:
                return None
        elif w in TENS or w == "VEINTE":
            if rest != 0:
                return None
        else:  # 1-19 y 21-29
            if v >= 10 and rest != 0:
                return None
            if v < 10 and rest % 10 != 0 or (v < 10 and 10 <= rest < 20):
                return None
        total += v
    return total if 0 <= total <= 999 else None


def _tokens(toks: list[str]) -> Optional[list[str]]:
    words: list[str] = []
    for t in toks:
        m = _match(t)
        if m is None:
            seg = _segment(t)
            if not seg:
                return None
            words.extend(seg)
        else:
            words.append(m)
    return words


def words_to_int(text: str) -> Optional[int]:
    toks = _norm(text).split()
    if not toks:
        return None
    words = _tokens(toks)
    val = _parse_words(words) if words else None
    if val is None and len(toks) > 1:  # el OCR partió una palabra: "CC RO" -> "CCRO"
        joined = "".join(toks)
        words = _tokens([joined])
        val = _parse_words(words) if words else None
    return val


def words_to_candidates(text: str, k: int = 3) -> set[int]:
    """Todos los valores plausibles de una lectura en letras dudosa (combinando las k palabras más
    parecidas por token). Sirve para comprobar si las letras son COMPATIBLES con los dígitos."""
    import itertools

    toks = _norm(text).split()
    if not toks:
        return set()
    out: set[int] = set()
    for variant in (toks, ["".join(toks)] if len(toks) > 1 else None):
        if not variant:
            continue
        opts = []
        for t in variant:
            if t in VOCAB or t in CONNECTORS:
                opts.append([t])
                continue
            m = difflib.get_close_matches(t, list(VOCAB), n=k, cutoff=0.6 if len(t) < 4 else 0.68)
            seg = _segment(t)
            cand = [[x] for x in m] + ([seg] if seg else [])
            if not cand:
                break
            opts.append(cand)
        else:
            for combo in itertools.product(*[[o] if isinstance(o, str) else o for o in opts]):
                words = []
                for c in combo:
                    words.extend([c] if isinstance(c, str) else c)
                v = _parse_words(words)
                if v is not None:
                    out.add(v)
    return out
