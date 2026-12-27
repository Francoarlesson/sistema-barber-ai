import os
from contextlib import asynccontextmanager
from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

import agenda_service
from agenda_service import ErroAgenda
from auth import criar_token, exigir_perfis, gerar_hash_senha, get_usuario_atual, verificar_senha
from database import get_db, init_db
from lembretes_service import iniciar_agendador_lembretes, parar_agendador_lembretes
from models import Barbearia, Barbeiro, EXPEDIENTE_PADRAO, Servico, Usuario
from security_utils import (
    is_production,
    limpar_falhas_login,
    login_esta_bloqueado,
    registrar_falha_login,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    iniciar_agendador_lembretes()
    try:
        yield
    finally:
        parar_agendador_lembretes()


_docs_ativos = os.getenv(
    "DOCS_ENABLED", "false" if is_production() else "true"
).strip().lower() in {"1", "true", "sim", "yes"}

app = FastAPI(
    title="Sistema Barber AI",
    version="0.2.0",
    lifespan=lifespan,
    docs_url="/docs" if _docs_ativos else None,
    redoc_url="/redoc" if _docs_ativos else None,
    openapi_url="/openapi.json" if _docs_ativos else None,
)


def _origens_cors() -> list[str]:
    bruto = os.getenv("CORS_ORIGINS", "").strip()
    if bruto:
        return [o.strip().rstrip("/") for o in bruto.split(",") if o.strip()]
    dominio = os.getenv("BARBER_DOMAIN", "").strip()
    if dominio and dominio != "localhost":
        return [f"https://{dominio}"]
    return ["http://localhost:8001", "http://127.0.0.1:8001", "http://localhost:3000"]


app.add_middleware(
    CORSMiddleware,
    allow_origins=_origens_cors(),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)

app.mount("/static", StaticFiles(directory="static"), name="static")

@app.get("/", include_in_schema=False)
def painel_web():
    return FileResponse("static/index.html")


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><text y="50" font-size="48">💈</text></svg>'
    return Response(content=svg, media_type="image/svg+xml")



@app.exception_handler(ErroAgenda)
async def erro_agenda_handler(_: Request, exc: ErroAgenda):
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.mensagem})


def _resolver_barbearia_id(usuario: Usuario, barbearia_id: Optional[int] = None) -> int:
    if usuario.perfil == "superadmin":
        if not barbearia_id:
            raise HTTPException(400, "Super Admin deve informar barbearia_id.")
        return barbearia_id
    if not usuario.barbearia_id:
        raise HTTPException(403, "Usuário sem barbearia vinculada.")
    return usuario.barbearia_id


def _barbeiro_restrito(usuario: Usuario) -> Optional[int]:
    if usuario.perfil == "barbeiro":
        return usuario.barbeiro_id
    return None


# ---------- Schemas ----------
class LoginInput(BaseModel):
    email: str
    senha: str


class BarbeariaCreate(BaseModel):
    nome: str
    slug: str
    telefone: Optional[str] = None
    endereco: Optional[str] = None
    dono_nome: str
    dono_email: str
    dono_senha: str = Field(min_length=6)


class BarbeiroCreate(BaseModel):
    nome: str
    telefone: Optional[str] = None
    especialidade: Optional[str] = None
    expediente: Optional[dict] = None
    barbearia_id: Optional[int] = None


class ServicoCreate(BaseModel):
    nome: str
    duracao_minutos: int = Field(gt=0, le=240)
    preco: float = Field(ge=0)
    barbearia_id: Optional[int] = None


class ClienteCreate(BaseModel):
    nome: str
    telefone: Optional[str] = None
    observacoes: Optional[str] = None
    barbearia_id: Optional[int] = None


class AgendamentoCreate(BaseModel):
    barbeiro_id: int
    servico_id: int
    inicio_em: datetime
    origem: Literal["balcao", "whatsapp"] = "balcao"
    cliente_id: Optional[int] = None
    cliente_nome: Optional[str] = None
    cliente_telefone: Optional[str] = None
    observacoes: Optional[str] = None
    ignorar_expediente: bool = False
    barbearia_id: Optional[int] = None


class StatusUpdate(BaseModel):
    status: Literal["confirmado", "concluido", "cancelado", "faltou"]
    barbearia_id: Optional[int] = None


class ReagendarInput(BaseModel):
    inicio_em: datetime
    barbeiro_id: Optional[int] = None
    ignorar_expediente: bool = False
    barbearia_id: Optional[int] = None


class BloqueioCreate(BaseModel):
    barbeiro_id: int
    inicio_em: datetime
    fim_em: datetime
    motivo: Optional[str] = None
    barbearia_id: Optional[int] = None


# ---------- Health & Auth ----------
def _ip_cliente(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


@app.get("/health")
def health(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"status": "online", "sistema": "sistema-barber-ai"}


@app.post("/auth/login")
def login(body: LoginInput, request: Request, db: Session = Depends(get_db)):
    email = body.email.strip().lower()
    ip = _ip_cliente(request)

    bloqueado, retry_after = login_esta_bloqueado(ip, email)
    if bloqueado:
        raise HTTPException(
            status_code=429,
            detail=f"Muitas tentativas de login. Tente novamente em {max(1, retry_after // 60)} minuto(s).",
            headers={"Retry-After": str(retry_after)},
        )

    usuario = db.query(Usuario).filter(Usuario.email == email, Usuario.ativo.is_(True)).first()
    if not usuario or not verificar_senha(body.senha, usuario.senha_hash):
        registrar_falha_login(ip, email)
        raise HTTPException(401, "E-mail ou senha inválidos.")

    limpar_falhas_login(ip, email)
    return {
        "access_token": criar_token(usuario),
        "token_type": "bearer",
        "usuario": {
            "id": usuario.id,
            "nome": usuario.nome,
            "email": usuario.email,
            "perfil": usuario.perfil,
            "barbearia_id": usuario.barbearia_id,
            "barbeiro_id": usuario.barbeiro_id,
        },
    }


@app.get("/auth/me")
def me(usuario: Usuario = Depends(get_usuario_atual)):
    return {
        "id": usuario.id,
        "nome": usuario.nome,
        "email": usuario.email,
        "perfil": usuario.perfil,
        "barbearia_id": usuario.barbearia_id,
        "barbeiro_id": usuario.barbeiro_id,
    }


# ---------- Barbearias (Super Admin) ----------
@app.get("/barbearias")
def listar_barbearias(
    _: Usuario = Depends(exigir_perfis("superadmin")),
    db: Session = Depends(get_db),
):
    itens = db.query(Barbearia).order_by(Barbearia.id).all()
    return [
        {"id": b.id, "nome": b.nome, "slug": b.slug, "telefone": b.telefone, "ativa": b.ativa}
        for b in itens
    ]


@app.post("/barbearias", status_code=201)
def criar_barbearia(
    body: BarbeariaCreate,
    _: Usuario = Depends(exigir_perfis("superadmin")),
    db: Session = Depends(get_db),
):
    slug = body.slug.strip().lower()
    email = body.dono_email.strip().lower()
    if db.query(Barbearia).filter_by(slug=slug).first():
        raise HTTPException(409, "Já existe uma barbearia com esse slug.")
    if db.query(Usuario).filter_by(email=email).first():
        raise HTTPException(409, "Já existe um usuário com esse e-mail.")

    barbearia = Barbearia(
        nome=body.nome.strip(),
        slug=slug,
        telefone=body.telefone,
        endereco=body.endereco,
        evolution_instance=slug,
    )
    db.add(barbearia)
    db.flush()

    dono = Usuario(
        barbearia_id=barbearia.id,
        nome=body.dono_nome.strip(),
        email=email,
        senha_hash=gerar_hash_senha(body.dono_senha),
        perfil="dono",
    )
    db.add(dono)
    db.commit()
    return {"id": barbearia.id, "nome": barbearia.nome, "slug": barbearia.slug}


# ---------- Barbeiros ----------
@app.get("/barbeiros")
def listar_barbeiros(
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(get_usuario_atual),
    db: Session = Depends(get_db),
):
    bid = _resolver_barbearia_id(usuario, barbearia_id)
    barbeiros = db.query(Barbeiro).filter_by(barbearia_id=bid, ativo=True).order_by(Barbeiro.nome).all()
    return [
        {
            "id": b.id,
            "nome": b.nome,
            "telefone": b.telefone,
            "especialidade": b.especialidade,
            "expediente": b.expediente,
        }
        for b in barbeiros
    ]


@app.post("/barbeiros", status_code=201)
def criar_barbeiro(
    body: BarbeiroCreate,
    usuario: Usuario = Depends(exigir_perfis("superadmin", "dono")),
    db: Session = Depends(get_db),
):
    bid = _resolver_barbearia_id(usuario, body.barbearia_id)
    barbeiro = Barbeiro(
        barbearia_id=bid,
        nome=body.nome.strip(),
        telefone=body.telefone,
        especialidade=body.especialidade,
        expediente=body.expediente or dict(EXPEDIENTE_PADRAO),
    )
    db.add(barbeiro)
    db.commit()
    db.refresh(barbeiro)
    return {"id": barbeiro.id, "nome": barbeiro.nome, "barbearia_id": barbeiro.barbearia_id}


@app.delete("/barbeiros/{barbeiro_id}", status_code=204)
def deletar_barbeiro(
    barbeiro_id: int,
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(exigir_perfis("superadmin", "dono")),
    db: Session = Depends(get_db),
):
    bid = _resolver_barbearia_id(usuario, barbearia_id)
    agenda_service.remover_barbeiro(db=db, barbearia_id=bid, barbeiro_id=barbeiro_id)


# ---------- Serviços ----------
@app.get("/servicos")
def listar_servicos(
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(get_usuario_atual),
    db: Session = Depends(get_db),
):
    bid = _resolver_barbearia_id(usuario, barbearia_id)
    servicos = db.query(Servico).filter_by(barbearia_id=bid, ativo=True).order_by(Servico.nome).all()
    return [
        {"id": s.id, "nome": s.nome, "duracao_minutos": s.duracao_minutos, "preco": float(s.preco)}
        for s in servicos
    ]


@app.post("/servicos", status_code=201)
def criar_servico(
    body: ServicoCreate,
    usuario: Usuario = Depends(exigir_perfis("superadmin", "dono")),
    db: Session = Depends(get_db),
):
    bid = _resolver_barbearia_id(usuario, body.barbearia_id)
    servico = Servico(
        barbearia_id=bid,
        nome=body.nome.strip(),
        duracao_minutos=body.duracao_minutos,
        preco=Decimal(str(body.preco)),
    )
    db.add(servico)
    db.commit()
    db.refresh(servico)
    return {
        "id": servico.id,
        "nome": servico.nome,
        "duracao_minutos": servico.duracao_minutos,
        "preco": float(servico.preco),
    }


@app.delete("/servicos/{servico_id}", status_code=204)
def deletar_servico(
    servico_id: int,
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(exigir_perfis("superadmin", "dono")),
    db: Session = Depends(get_db),
):
    bid = _resolver_barbearia_id(usuario, barbearia_id)
    agenda_service.remover_servico(db=db, barbearia_id=bid, servico_id=servico_id)


# ---------- Clientes ----------
@app.get("/clientes")
def listar_clientes(
    busca: Optional[str] = Query(default=None),
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(get_usuario_atual),
    db: Session = Depends(get_db),
):
    bid = _resolver_barbearia_id(usuario, barbearia_id)
    return agenda_service.listar_clientes(db, bid, busca)


@app.post("/clientes", status_code=201)
def criar_cliente(
    body: ClienteCreate,
    usuario: Usuario = Depends(get_usuario_atual),
    db: Session = Depends(get_db),
):
    bid = _resolver_barbearia_id(usuario, body.barbearia_id)
    cliente = agenda_service.obter_ou_criar_cliente(
        db=db,
        barbearia_id=bid,
        nome=body.nome,
        telefone=body.telefone,
        observacoes=body.observacoes,
    )
    db.commit()
    db.refresh(cliente)
    return {
        "id": cliente.id,
        "nome": cliente.nome,
        "telefone": cliente.telefone,
        "observacoes": cliente.observacoes,
    }


@app.delete("/clientes/{cliente_id}", status_code=204)
def deletar_cliente(
    cliente_id: int,
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(exigir_perfis("superadmin", "dono")),
    db: Session = Depends(get_db),
):
    bid = _resolver_barbearia_id(usuario, barbearia_id)
    agenda_service.remover_cliente(db=db, barbearia_id=bid, cliente_id=cliente_id)


# ---------- Disponibilidade ----------
@app.get("/disponibilidade")
def consultar_disponibilidade(
    data: date = Query(..., description="Data no formato YYYY-MM-DD"),
    servico_id: int = Query(...),
    barbeiro_id: Optional[int] = Query(default=None),
    passo_minutos: Optional[int] = Query(default=None, ge=5, le=60),
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(get_usuario_atual),
    db: Session = Depends(get_db),
):
    bid = _resolver_barbearia_id(usuario, barbearia_id)
    return agenda_service.calcular_horarios_livres(
        db=db,
        barbearia_id=bid,
        data_alvo=data,
        servico_id=servico_id,
        barbeiro_id=barbeiro_id,
        passo_minutos=passo_minutos,
    )


# ---------- Agendamentos ----------
@app.get("/agendamentos")
def listar_agendamentos(
    data: date = Query(..., description="Data no formato YYYY-MM-DD"),
    barbeiro_id: Optional[int] = Query(default=None),
    status: Optional[str] = Query(default=None),
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(get_usuario_atual),
    db: Session = Depends(get_db),
):
    bid = _resolver_barbearia_id(usuario, barbearia_id)
    return agenda_service.listar_agendamentos_dia(
        db=db,
        barbearia_id=bid,
        data_alvo=data,
        barbeiro_id=barbeiro_id,
        status=status,
    )


@app.post("/agendamentos", status_code=201)
def criar_agendamento(
    body: AgendamentoCreate,
    usuario: Usuario = Depends(get_usuario_atual),
    db: Session = Depends(get_db),
):
    bid = _resolver_barbearia_id(usuario, body.barbearia_id)
    return agenda_service.criar_agendamento(
        db=db,
        barbearia_id=bid,
        barbeiro_id=body.barbeiro_id,
        servico_id=body.servico_id,
        inicio_em=body.inicio_em,
        origem=body.origem,
        cliente_id=body.cliente_id,
        cliente_nome=body.cliente_nome,
        cliente_telefone=body.cliente_telefone,
        observacoes=body.observacoes,
        ignorar_expediente=body.ignorar_expediente,
    )


@app.patch("/agendamentos/{agendamento_id}/status")
def alterar_status_agendamento(
    agendamento_id: int,
    body: StatusUpdate,
    usuario: Usuario = Depends(get_usuario_atual),
    db: Session = Depends(get_db),
):
    bid = _resolver_barbearia_id(usuario, body.barbearia_id)
    return agenda_service.atualizar_status_agendamento(
        db=db,
        barbearia_id=bid,
        agendamento_id=agendamento_id,
        novo_status=body.status,
        barbeiro_restrito_id=_barbeiro_restrito(usuario),
    )


@app.patch("/agendamentos/{agendamento_id}/reagendar")
def reagendar(
    agendamento_id: int,
    body: ReagendarInput,
    usuario: Usuario = Depends(get_usuario_atual),
    db: Session = Depends(get_db),
):
    bid = _resolver_barbearia_id(usuario, body.barbearia_id)
    return agenda_service.reagendar_agendamento(
        db=db,
        barbearia_id=bid,
        agendamento_id=agendamento_id,
        novo_inicio_em=body.inicio_em,
        novo_barbeiro_id=body.barbeiro_id,
        barbeiro_restrito_id=_barbeiro_restrito(usuario),
        ignorar_expediente=body.ignorar_expediente,
    )


# ---------- Bloqueios ----------
@app.get("/bloqueios")
def listar_bloqueios(
    data: date = Query(..., description="Data no formato YYYY-MM-DD"),
    barbeiro_id: Optional[int] = Query(default=None),
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(get_usuario_atual),
    db: Session = Depends(get_db),
):
    bid = _resolver_barbearia_id(usuario, barbearia_id)
    return agenda_service.listar_bloqueios_dia(db=db, barbearia_id=bid, data_alvo=data, barbeiro_id=barbeiro_id)


@app.post("/bloqueios", status_code=201)
def criar_bloqueio(
    body: BloqueioCreate,
    usuario: Usuario = Depends(get_usuario_atual),
    db: Session = Depends(get_db),
):
    bid = _resolver_barbearia_id(usuario, body.barbearia_id)
    restrito = _barbeiro_restrito(usuario)
    if restrito is not None and body.barbeiro_id != restrito:
        raise HTTPException(403, "Barbeiro só pode criar bloqueios na própria agenda.")
    return agenda_service.criar_bloqueio(
        db=db,
        barbearia_id=bid,
        barbeiro_id=body.barbeiro_id,
        inicio_em=body.inicio_em,
        fim_em=body.fim_em,
        motivo=body.motivo,
    )


@app.delete("/bloqueios/{bloqueio_id}", status_code=204)
def deletar_bloqueio(
    bloqueio_id: int,
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(get_usuario_atual),
    db: Session = Depends(get_db),
):
    bid = _resolver_barbearia_id(usuario, barbearia_id)
    agenda_service.remover_bloqueio(
        db=db,
        barbearia_id=bid,
        bloqueio_id=bloqueio_id,
        barbeiro_restrito_id=_barbeiro_restrito(usuario),
    )

from whatsapp_routes import router as whatsapp_router
app.include_router(whatsapp_router)

from relatorios_routes import router as relatorios_router
app.include_router(relatorios_router)

from lembretes_routes import router as lembretes_router
app.include_router(lembretes_router)

from superadmin_routes import (
    BloqueioBarbeariaSuspensaMiddleware,
    router as superadmin_router,
)
app.add_middleware(BloqueioBarbeariaSuspensaMiddleware)
app.include_router(superadmin_router)

from pendencias_routes import router as pendencias_router
app.include_router(pendencias_router)

from notificacoes_routes import router as notificacoes_router
app.include_router(notificacoes_router)
