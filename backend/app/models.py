"""Modelo de datos (SQLAlchemy / SQLite).

Diseño genérico: ninguna dignidad, grupo, cantidad de candidatos ni posición de tabla está
codificada. Campo.clave usa la convención de las plantillas:
  "total_sufragantes", "<GRUPO>.blancos", "<GRUPO>.nulos", "<GRUPO>.cand.<ETIQUETA>".
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def now() -> datetime:
    return datetime.now()


class Proceso(Base):
    __tablename__ = "procesos"
    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(200))
    descripcion: Mapped[Optional[str]] = mapped_column(Text)
    fecha_eleccion: Mapped[Optional[str]] = mapped_column(String(20))
    # total de juntas (JRV) que se esperan; define cuántas actas se esperan por dignidad
    juntas_esperadas: Mapped[Optional[int]] = mapped_column(Integer)
    # electores habilitados del territorio (p. ej. registro electoral del cantón) y máximo por mesa
    electores_habilitados: Mapped[Optional[int]] = mapped_column(Integer)
    electores_max_mesa: Mapped[Optional[int]] = mapped_column(Integer)
    # carpeta de entrada vigilada (p. ej. un repositorio git donde llegan las actas)
    carpeta_entrada: Mapped[Optional[str]] = mapped_column(String(1000))
    entrada_git_pull: Mapped[Optional[bool]] = mapped_column(Boolean, default=False)
    activo: Mapped[bool] = mapped_column(Boolean, default=False)
    creado: Mapped[datetime] = mapped_column(DateTime, default=now)
    dignidades: Mapped[list["Dignidad"]] = relationship(back_populates="proceso", cascade="all, delete-orphan")


class Dignidad(Base):
    __tablename__ = "dignidades"
    __table_args__ = (UniqueConstraint("proceso_id", "codigo"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    proceso_id: Mapped[int] = mapped_column(ForeignKey("procesos.id", ondelete="CASCADE"))
    codigo: Mapped[str] = mapped_column(String(50))  # coincide con Template.dignidad
    nombre: Mapped[str] = mapped_column(String(200))
    tipo: Mapped[str] = mapped_column(String(20), default="unipersonal")  # unipersonal | pluripersonal
    plantilla_id: Mapped[Optional[str]] = mapped_column(String(100))
    ambito: Mapped[str] = mapped_column(String(20), default="canton")  # nacional|provincia|canton|circunscripcion|parroquia
    paginas_por_acta: Mapped[Optional[int]] = mapped_column(Integer)  # si el acta no trae "PÁGINA X DE Y"
    actas_esperadas: Mapped[Optional[int]] = mapped_column(Integer)  # opcional: distinto al total de juntas
    reglas_verificadas: Mapped[bool] = mapped_column(Boolean, default=False)
    reglas_verificadas_por: Mapped[Optional[str]] = mapped_column(String(100))
    reglas_verificadas_en: Mapped[Optional[datetime]] = mapped_column(DateTime)
    reglas_config: Mapped[dict] = mapped_column(JSON, default=dict)  # {rule_id: {"enabled": bool, "factor": float}}
    orden: Mapped[int] = mapped_column(Integer, default=0)
    proceso: Mapped[Proceso] = relationship(back_populates="dignidades")
    grupos: Mapped[list["GrupoElectoral"]] = relationship(back_populates="dignidad", cascade="all, delete-orphan",
                                                          order_by="GrupoElectoral.orden")


class GrupoElectoral(Base):
    __tablename__ = "grupos"
    __table_args__ = (UniqueConstraint("dignidad_id", "codigo"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    dignidad_id: Mapped[int] = mapped_column(ForeignKey("dignidades.id", ondelete="CASCADE"))
    codigo: Mapped[str] = mapped_column(String(20))  # UNICO, M, H, P, ...
    nombre: Mapped[str] = mapped_column(String(200))
    orden: Mapped[int] = mapped_column(Integer, default=0)
    votos_por_elector: Mapped[Optional[int]] = mapped_column(Integer)
    escanos: Mapped[Optional[int]] = mapped_column(Integer)
    # grupo que no interesa (p. ej. P en CPCCS): se guarda en el resultado, pero no se revisa, valida ni suma
    ignorar: Mapped[Optional[bool]] = mapped_column(Boolean, default=False)
    dignidad: Mapped[Dignidad] = relationship(back_populates="grupos")


class Organizacion(Base):
    __tablename__ = "organizaciones"
    id: Mapped[int] = mapped_column(primary_key=True)
    proceso_id: Mapped[int] = mapped_column(ForeignKey("procesos.id", ondelete="CASCADE"))
    nombre: Mapped[str] = mapped_column(String(300))
    siglas: Mapped[Optional[str]] = mapped_column(String(50))
    lista: Mapped[Optional[str]] = mapped_column(String(20))  # número de lista
    color: Mapped[Optional[str]] = mapped_column(String(20))


class Candidato(Base):
    __tablename__ = "candidatos"
    id: Mapped[int] = mapped_column(primary_key=True)
    proceso_id: Mapped[int] = mapped_column(ForeignKey("procesos.id", ondelete="CASCADE"))
    dignidad_id: Mapped[int] = mapped_column(ForeignKey("dignidades.id", ondelete="CASCADE"))
    grupo_codigo: Mapped[str] = mapped_column(String(20), default="UNICO")
    etiqueta: Mapped[str] = mapped_column(String(20))  # etiqueta de fila en el acta: A, B, M1, H3...
    nombre: Mapped[str] = mapped_column(String(300))
    organizacion_id: Mapped[Optional[int]] = mapped_column(ForeignKey("organizaciones.id", ondelete="SET NULL"))
    # ámbito territorial (vacío = aplica a todo el país)
    provincia: Mapped[Optional[str]] = mapped_column(String(100))
    canton: Mapped[Optional[str]] = mapped_column(String(100))
    circunscripcion: Mapped[Optional[str]] = mapped_column(String(100))
    parroquia: Mapped[Optional[str]] = mapped_column(String(100))
    orden: Mapped[int] = mapped_column(Integer, default=0)
    organizacion: Mapped[Optional[Organizacion]] = relationship()


class Junta(Base):
    __tablename__ = "juntas"
    __table_args__ = (UniqueConstraint("proceso_id", "provincia", "canton", "parroquia", "zona", "numero", "genero"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    proceso_id: Mapped[int] = mapped_column(ForeignKey("procesos.id", ondelete="CASCADE"))
    provincia: Mapped[str] = mapped_column(String(100))
    canton: Mapped[str] = mapped_column(String(100))
    circunscripcion: Mapped[Optional[str]] = mapped_column(String(100))
    parroquia: Mapped[str] = mapped_column(String(100))
    zona: Mapped[str] = mapped_column(String(100), default="")
    numero: Mapped[str] = mapped_column(String(10))
    genero: Mapped[str] = mapped_column(String(2))  # F | M | X
    electores: Mapped[Optional[int]] = mapped_column(Integer)
    dignidades_esperadas: Mapped[list] = mapped_column(JSON, default=list)


class Documento(Base):
    __tablename__ = "documentos"
    id: Mapped[int] = mapped_column(primary_key=True)
    proceso_id: Mapped[int] = mapped_column(ForeignKey("procesos.id", ondelete="CASCADE"))
    nombre_archivo: Mapped[str] = mapped_column(String(500))
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    ruta: Mapped[str] = mapped_column(String(1000))  # original inalterado
    tamano: Mapped[int] = mapped_column(Integer, default=0)
    estado: Mapped[str] = mapped_column(String(20), default="pendiente")  # pendiente|procesando|procesado|error|duplicado
    progreso: Mapped[float] = mapped_column(Float, default=0.0)
    mensaje: Mapped[Optional[str]] = mapped_column(Text)
    duplicado_de: Mapped[Optional[int]] = mapped_column(Integer)
    subido_en: Mapped[datetime] = mapped_column(DateTime, default=now)
    procesado_en: Mapped[Optional[datetime]] = mapped_column(DateTime)
    usuario: Mapped[Optional[str]] = mapped_column(String(100))
    paginas: Mapped[list["Pagina"]] = relationship(back_populates="documento", cascade="all, delete-orphan")


class Acta(Base):
    __tablename__ = "actas"
    __table_args__ = (UniqueConstraint("proceso_id", "clave"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    proceso_id: Mapped[int] = mapped_column(ForeignKey("procesos.id", ondelete="CASCADE"))
    dignidad_id: Mapped[Optional[int]] = mapped_column(ForeignKey("dignidades.id", ondelete="SET NULL"))
    dignidad_codigo: Mapped[str] = mapped_column(String(50))
    junta_id: Mapped[Optional[int]] = mapped_column(ForeignKey("juntas.id", ondelete="SET NULL"))
    clave: Mapped[str] = mapped_column(String(500))  # dignidad|provincia|canton|parroquia|zona|junta|genero
    codigo_acta: Mapped[Optional[str]] = mapped_column(String(50))
    provincia: Mapped[Optional[str]] = mapped_column(String(100))
    canton: Mapped[Optional[str]] = mapped_column(String(100))
    circunscripcion: Mapped[Optional[str]] = mapped_column(String(100))
    parroquia: Mapped[Optional[str]] = mapped_column(String(100))
    zona: Mapped[Optional[str]] = mapped_column(String(100))
    junta_numero: Mapped[Optional[str]] = mapped_column(String(10))
    genero: Mapped[Optional[str]] = mapped_column(String(2))
    paginas_esperadas: Mapped[Optional[int]] = mapped_column(Integer)
    estado: Mapped[str] = mapped_column(String(30), default="procesada")
    incidencias: Mapped[list] = mapped_column(JSON, default=list)
    validacion: Mapped[list] = mapped_column(JSON, default=list)
    confirmada_en: Mapped[Optional[datetime]] = mapped_column(DateTime)
    confirmada_por: Mapped[Optional[str]] = mapped_column(String(100))
    observacion: Mapped[Optional[str]] = mapped_column(Text)
    creado: Mapped[datetime] = mapped_column(DateTime, default=now)
    actualizado: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)
    paginas: Mapped[list["Pagina"]] = relationship(back_populates="acta")
    campos: Mapped[list["Campo"]] = relationship(back_populates="acta", cascade="all, delete-orphan")
    junta: Mapped[Optional[Junta]] = relationship()
    dignidad: Mapped[Optional[Dignidad]] = relationship()


class Pagina(Base):
    """Un acta (o una página de un acta multipágina) detectada dentro de una página de documento."""
    __tablename__ = "paginas"
    id: Mapped[int] = mapped_column(primary_key=True)
    documento_id: Mapped[int] = mapped_column(ForeignKey("documentos.id", ondelete="CASCADE"))
    acta_id: Mapped[Optional[int]] = mapped_column(ForeignKey("actas.id", ondelete="SET NULL"))
    page_index: Mapped[int] = mapped_column(Integer)
    sub_index: Mapped[int] = mapped_column(Integer, default=0)
    plantilla_id: Mapped[Optional[str]] = mapped_column(String(100))
    dignidad_codigo: Mapped[Optional[str]] = mapped_column(String(50))
    pagina_num: Mapped[Optional[int]] = mapped_column(Integer)
    paginas_total: Mapped[Optional[int]] = mapped_column(Integer)
    codigo_acta: Mapped[Optional[str]] = mapped_column(String(50))
    ident: Mapped[dict] = mapped_column(JSON, default=dict)
    estado: Mapped[str] = mapped_column(String(30), default="procesada")
    flags: Mapped[list] = mapped_column(JSON, default=list)
    rotacion: Mapped[int] = mapped_column(Integer, default=0)
    confianza_plantilla: Mapped[float] = mapped_column(Float, default=0.0)
    resultado_json: Mapped[Optional[str]] = mapped_column(String(1000))
    imagen_original: Mapped[Optional[str]] = mapped_column(String(1000))
    imagen_normalizada: Mapped[Optional[str]] = mapped_column(String(1000))
    imagen_diagnostico: Mapped[Optional[str]] = mapped_column(String(1000))
    error: Mapped[Optional[str]] = mapped_column(Text)
    duplicada_de: Mapped[Optional[int]] = mapped_column(Integer)
    creado: Mapped[datetime] = mapped_column(DateTime, default=now)
    documento: Mapped[Documento] = relationship(back_populates="paginas")
    acta: Mapped[Optional[Acta]] = relationship(back_populates="paginas")


class Campo(Base):
    __tablename__ = "campos"
    id: Mapped[int] = mapped_column(primary_key=True)
    acta_id: Mapped[int] = mapped_column(ForeignKey("actas.id", ondelete="CASCADE"), index=True)
    pagina_id: Mapped[Optional[int]] = mapped_column(ForeignKey("paginas.id", ondelete="SET NULL"))
    clave: Mapped[str] = mapped_column(String(100))
    tipo: Mapped[str] = mapped_column(String(30))  # total_sufragantes|blancos|nulos|candidato
    grupo: Mapped[Optional[str]] = mapped_column(String(20))
    etiqueta: Mapped[Optional[str]] = mapped_column(String(20))
    etiqueta_fuente: Mapped[Optional[str]] = mapped_column(String(20))
    candidato_id: Mapped[Optional[int]] = mapped_column(ForeignKey("candidatos.id", ondelete="SET NULL"))
    nombre_impreso: Mapped[Optional[str]] = mapped_column(String(300))
    raw: Mapped[Optional[str]] = mapped_column(String(10))  # representación original: "007", "_07", "??7"
    valor_reconocido: Mapped[Optional[int]] = mapped_column(Integer)
    valor_sugerido: Mapped[Optional[int]] = mapped_column(Integer)
    valor_confirmado: Mapped[Optional[int]] = mapped_column(Integer)
    confianza: Mapped[float] = mapped_column(Float, default=0.0)
    region_texto: Mapped[Optional[str]] = mapped_column(String(20))
    consenso: Mapped[Optional[bool]] = mapped_column(Boolean)
    digitos: Mapped[list] = mapped_column(JSON, default=list)
    bbox: Mapped[Optional[list]] = mapped_column(JSON)  # normalizado [x0,y0,x1,y1] sobre la imagen normalizada
    recorte: Mapped[Optional[str]] = mapped_column(String(1000))
    flags: Mapped[list] = mapped_column(JSON, default=list)
    estado_revision: Mapped[str] = mapped_column(String(20), default="pendiente")  # pendiente|confirmado|corregido
    revisado_por: Mapped[Optional[str]] = mapped_column(String(100))
    revisado_en: Mapped[Optional[datetime]] = mapped_column(DateTime)
    acta: Mapped[Acta] = relationship(back_populates="campos")
    candidato: Mapped[Optional[Candidato]] = relationship()


class HistorialCampo(Base):
    __tablename__ = "historial_campos"
    id: Mapped[int] = mapped_column(primary_key=True)
    campo_id: Mapped[int] = mapped_column(ForeignKey("campos.id", ondelete="CASCADE"), index=True)
    acta_id: Mapped[int] = mapped_column(Integer, index=True)
    clave: Mapped[str] = mapped_column(String(100))
    valor_anterior: Mapped[Optional[int]] = mapped_column(Integer)
    valor_nuevo: Mapped[Optional[int]] = mapped_column(Integer)
    accion: Mapped[str] = mapped_column(String(30))  # confirmar|corregir|reconocer|reabrir
    motivo: Mapped[Optional[str]] = mapped_column(Text)
    usuario: Mapped[Optional[str]] = mapped_column(String(100))
    fecha: Mapped[datetime] = mapped_column(DateTime, default=now)


class Auditoria(Base):
    __tablename__ = "auditoria"
    id: Mapped[int] = mapped_column(primary_key=True)
    entidad: Mapped[str] = mapped_column(String(50))
    entidad_id: Mapped[Optional[int]] = mapped_column(Integer)
    accion: Mapped[str] = mapped_column(String(50))
    detalle: Mapped[dict] = mapped_column(JSON, default=dict)
    usuario: Mapped[Optional[str]] = mapped_column(String(100))
    fecha: Mapped[datetime] = mapped_column(DateTime, default=now)
