from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from auth import criar_token, exigir_perfis, gerar_hash_senha, get_usuario_atual, verificar_senha
from database import get_db, init_db
from models import Barbearia, Barbeiro, EXPEDIENTE_PADRAO, Servico, Usuario


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title="Sistema Barber AI", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory="static"), name="static")


def _resolver_barbearia_id(usuario: Usuario, barbearia_id: Optional[int] = None) -> int:
    if usuario.perfil == "superadmin":
        if not barbearia_id:
            raise HTTPException(400, "Super Admin deve informar barbearia_id.")
        return barbearia_id
    if not usuario.barbearia_id:
        raise HTTPException(403, "Usuário sem barbearia vinculada.")
    return usuario.barbearia_id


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


# ---------- Health & Auth ----------
@app.get("/health")
def health(db: Session = Depends(get_db)):
    total_barbearias = db.query(Barbearia).count()
    return {"status": "online", "sistema": "sistema-barber-ai", "barbearias": total_barbearias}


@app.post("/auth/login")
def login(body: LoginInput, db: Session = Depends(get_db)):
    email = body.email.strip().lower()
    usuario = db.query(Usuario).filter(Usuario.email == email, Usuario.ativo.is_(True)).first()
    if not usuario or not verificar_senha(body.senha, usuario.senha_hash):
        raise HTTPException(401, "E-mail ou senha inválidos.")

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
        {
            "id": b.id,
            "nome": b.nome,
            "slug": b.slug,
            "telefone": b.telefone,
            "ativa": b.ativa,
        }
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
        {
            "id": s.id,
            "nome": s.nome,
            "duracao_minutos": s.duracao_minutos,
            "preco": float(s.preco),
        }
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
