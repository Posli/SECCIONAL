"""Instancia única del motor documental (los modelos se cargan una sola vez)."""
from __future__ import annotations

import threading
from typing import Optional

from ocr.pipeline import Pipeline, PipelineConfig
from ocr.template_engine import Template, TemplateRegistry

from ..config import settings

_lock = threading.Lock()
_pipeline: Optional[Pipeline] = None
_registry: Optional[TemplateRegistry] = None


def registry() -> TemplateRegistry:
    global _registry
    if _registry is None:
        _registry = TemplateRegistry(settings.templates_dir)
    return _registry


def pipeline() -> Pipeline:
    global _pipeline
    with _lock:
        if _pipeline is None:
            _pipeline = Pipeline(PipelineConfig(templates_dir=settings.templates_dir, digit_model=settings.digit_model,
                                                ocr_engine=settings.ocr_engine, ocr_model_dir=settings.ocr_model_dir,
                                                region_method=settings.region_method))
        return _pipeline


def template_for(dignidad_codigo: str, plantilla_id: Optional[str] = None) -> Optional[Template]:
    reg = registry()
    if plantilla_id and plantilla_id in reg.templates:
        return reg.templates[plantilla_id]
    cands = [t for t in reg.all() if t.dignidad == dignidad_codigo]
    return sorted(cands, key=lambda t: t.version)[-1] if cands else None
