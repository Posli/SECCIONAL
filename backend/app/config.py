"""Configuración local. Todo vive dentro de la carpeta del proyecto (sin servicios externos).

Se puede ajustar con config.json en la raíz del proyecto o variables de entorno SECCIONAL_*.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


@dataclass
class Settings:
    root: Path = ROOT
    data_dir: Path = ROOT / "data"
    templates_dir: Path = ROOT / "backend" / "templates"
    digit_model: Path = ROOT / "models" / "digits" / "digits_cnn.onnx"
    ocr_engine: str = "auto"  # auto | paddleocr | rapidocr | none
    ocr_model_dir: Path = ROOT / "models" / "paddleocr"
    host: str = "127.0.0.1"
    port: int = 8027
    workers: int = 1
    region_method: bool = True
    frontend_dist: Path = ROOT / "frontend" / "dist"
    extra: dict = field(default_factory=dict)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "seccional.db"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "originales"

    @property
    def processed_dir(self) -> Path:
        return self.data_dir / "procesado"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "respaldos"

    @property
    def dataset_dir(self) -> Path:
        return self.data_dir / "dataset_digitos"


def load_settings() -> Settings:
    s = Settings()
    cfg = ROOT / "config.json"
    if cfg.exists():
        d = json.loads(cfg.read_text(encoding="utf-8"))
        for k, v in d.items():
            if hasattr(s, k):
                cur = getattr(s, k)
                setattr(s, k, (ROOT / v) if isinstance(cur, Path) and not Path(v).is_absolute() else
                        (Path(v) if isinstance(cur, Path) else v))
    for k in ("ocr_engine", "host"):
        v = os.environ.get(f"SECCIONAL_{k.upper()}")
        if v:
            setattr(s, k, v)
    if os.environ.get("SECCIONAL_PORT"):
        s.port = int(os.environ["SECCIONAL_PORT"])
    if os.environ.get("SECCIONAL_DATA_DIR"):
        s.data_dir = Path(os.environ["SECCIONAL_DATA_DIR"])
    for d in (s.data_dir, s.uploads_dir, s.processed_dir, s.backups_dir, s.dataset_dir):
        d.mkdir(parents=True, exist_ok=True)
    return s


settings = load_settings()
