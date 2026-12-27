from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import relationship

from database import Base

# 0=Segunda ... 5=Sábado, 6=Domingo (None = folga)
EXPEDIENTE_PADRAO = {
    "0": {"inicio": "09:00", "fim": "19:00", "almoco_inicio": "12:00", "almoco_fim": "13:00"},
    "1": {"inicio": "09:00", "fim": "19:00", "almoco_inicio": "12:00", "almoco_fim": "13:00"},
    "2": {"inicio": "09:00", "fim": "19:00", "almoco_inicio": "12:00", "almoco_fim": "13:00"},
    "3": {"inicio": "09:00", "fim": "19:00", "almoco_inicio": "12:00", "almoco_fim": "13:00"},
    "4": {"inicio": "09:00", "fim": "19:00", "almoco_inicio": "12:00", "almoco_fim": "13:00"},
    "5": {"inicio": "09:00", "fim": "17:00", "almoco_inicio": None, "almoco_fim": None},
    "6": None,
}


class Barbearia(Base):
    __tablename__ = "barbearias"

    id = Column(Integer, primary_key=True, index=True)
    nome = Column(String(120), nullable=False)
    slug = Column(String(80), unique=True, nullable=False, index=True)
    telefone = Column(String(30), nullable=True)
    endereco = Column(String(255), nullable=True)
    evolution_instance = Column(String(80), unique=True, nullable=True)
    whatsapp_provider = Column(String(20), nullable=False, default="evolution", server_default="evolution")
    meta_phone_number_id = Column(String(80), unique=True, nullable=True, index=True)
    meta_waba_id = Column(String(80), nullable=True)
    meta_access_token_enc = Column(Text, nullable=True)
    meta_template_lembrete = Column(String(120), nullable=True)
    meta_template_idioma = Column(String(20), nullable=False, default="pt_BR", server_default="pt_BR")
    prompt_sistema = Column(Text, nullable=True)
    ativa = Column(Boolean, default=True, nullable=False)
    criado_em = Column(DateTime, server_default=func.now(), nullable=False)

    barbeiros = relationship("Barbeiro", back_populates="barbearia", cascade="all, delete-orphan")
    servicos = relationship("Servico", back_populates="barbearia", cascade="all, delete-orphan")
    clientes = relationship("Cliente", back_populates="barbearia", cascade="all, delete-orphan")


class Barbeiro(Base):
    __tablename__ = "barbeiros"

    id = Column(Integer, primary_key=True, index=True)
    barbearia_id = Column(Integer, ForeignKey("barbearias.id", ondelete="CASCADE"), nullable=False, index=True)
    nome = Column(String(100), nullable=False)
    telefone = Column(String(30), nullable=True)
    especialidade = Column(String(120), nullable=True)
    expediente = Column(JSON, nullable=False, default=lambda: dict(EXPEDIENTE_PADRAO))
    ativo = Column(Boolean, default=True, nullable=False)
    criado_em = Column(DateTime, server_default=func.now(), nullable=False)

    barbearia = relationship("Barbearia", back_populates="barbeiros")


class Usuario(Base):
    __tablename__ = "usuarios"

    id = Column(Integer, primary_key=True, index=True)
    barbearia_id = Column(Integer, ForeignKey("barbearias.id", ondelete="CASCADE"), nullable=True, index=True)
    barbeiro_id = Column(Integer, ForeignKey("barbeiros.id", ondelete="SET NULL"), nullable=True)
    nome = Column(String(120), nullable=False)
    email = Column(String(150), unique=True, nullable=False, index=True)
    senha_hash = Column(String(255), nullable=False)
    perfil = Column(String(20), nullable=False, default="dono")  # superadmin | dono | barbeiro
    ativo = Column(Boolean, default=True, nullable=False)
    criado_em = Column(DateTime, server_default=func.now(), nullable=False)


class Servico(Base):
    __tablename__ = "servicos"

    id = Column(Integer, primary_key=True, index=True)
    barbearia_id = Column(Integer, ForeignKey("barbearias.id", ondelete="CASCADE"), nullable=False, index=True)
    nome = Column(String(100), nullable=False)
    duracao_minutos = Column(Integer, nullable=False, default=30)
    preco = Column(Numeric(10, 2), nullable=False)
    ativo = Column(Boolean, default=True, nullable=False)

    barbearia = relationship("Barbearia", back_populates="servicos")


class Cliente(Base):
    __tablename__ = "clientes"
    __table_args__ = (
        UniqueConstraint("barbearia_id", "telefone", name="uq_cliente_barbearia_telefone"),
    )

    id = Column(Integer, primary_key=True, index=True)
    barbearia_id = Column(Integer, ForeignKey("barbearias.id", ondelete="CASCADE"), nullable=False, index=True)
    nome = Column(String(120), nullable=False)
    telefone = Column(String(30), nullable=True, index=True)
    observacoes = Column(Text, nullable=True)
    criado_em = Column(DateTime, server_default=func.now(), nullable=False)

    barbearia = relationship("Barbearia", back_populates="clientes")


class Agendamento(Base):
    __tablename__ = "agendamentos"

    id = Column(Integer, primary_key=True, index=True)
    barbearia_id = Column(Integer, ForeignKey("barbearias.id", ondelete="CASCADE"), nullable=False, index=True)
    barbeiro_id = Column(Integer, ForeignKey("barbeiros.id", ondelete="CASCADE"), nullable=False, index=True)
    cliente_id = Column(Integer, ForeignKey("clientes.id", ondelete="CASCADE"), nullable=False, index=True)
    servico_id = Column(Integer, ForeignKey("servicos.id", ondelete="RESTRICT"), nullable=False)
    inicio_em = Column(DateTime, nullable=False, index=True)
    fim_em = Column(DateTime, nullable=False)
    origem = Column(String(20), nullable=False, default="balcao")  # whatsapp | balcao
    status = Column(String(20), nullable=False, default="confirmado")  # confirmado | concluido | cancelado | faltou
    preco_cobrado = Column(Numeric(10, 2), nullable=False)
    observacoes = Column(Text, nullable=True)
    lembrete_enviado = Column(Boolean, default=False, nullable=False)
    criado_em = Column(DateTime, server_default=func.now(), nullable=False)


class BloqueioAgenda(Base):
    __tablename__ = "bloqueios_agenda"

    id = Column(Integer, primary_key=True, index=True)
    barbearia_id = Column(Integer, ForeignKey("barbearias.id", ondelete="CASCADE"), nullable=False, index=True)
    barbeiro_id = Column(Integer, ForeignKey("barbeiros.id", ondelete="CASCADE"), nullable=False, index=True)
    inicio_em = Column(DateTime, nullable=False, index=True)
    fim_em = Column(DateTime, nullable=False)
    motivo = Column(String(160), nullable=True)
    criado_em = Column(DateTime, server_default=func.now(), nullable=False)
