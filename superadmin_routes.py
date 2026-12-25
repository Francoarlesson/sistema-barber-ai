import base64
import json
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from auth import exigir_perfis
from database import SessionLocal, get_db
from models import Agendamento, Barbearia, Barbeiro, Usuario

router = APIRouter(prefix="/superadmin", tags=["Super Admin"])

MSG_SUSPENSA = (
    "Acesso suspenso por pendência administrativa. "
    "Entre em contato com o suporte para regularizar."
)


class BarbeariaStatusInput(BaseModel):
    ativa: bool


def _decodificar_payload_jwt(token: str) -> dict:
    try:
        partes = token.split(".")
        if len(partes) != 3:
            return {}
        payload_b64 = partes[1]
        padding = "=" * (-len(payload_b64) % 4)
        raw = base64.urlsafe_b64decode(payload_b64 + padding)
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return {}


def _email_de_barbearia_suspensa(email: str) -> bool:
    with SessionLocal() as db:
        usuario = (
            db.query(Usuario)
            .filter(func.lower(Usuario.email) == email.strip().lower())
            .first()
        )
        if not usuario or usuario.perfil == "superadmin" or not usuario.barbearia_id:
            return False
        barbearia = db.get(Barbearia, usuario.barbearia_id)
        return bool(barbearia and not barbearia.ativa)


def _token_de_barbearia_suspensa(token: str) -> bool:
    payload = _decodificar_payload_jwt(token)
    if not payload or payload.get("perfil") == "superadmin":
        return False

    sub = payload.get("sub") or payload.get("user_id") or payload.get("id")
    bid_payload = payload.get("barbearia_id")

    with SessionLocal() as db:
        usuario: Optional[Usuario] = None
        if sub is not None:
            sub_str = str(sub).strip()
            if sub_str.isdigit():
                usuario = db.get(Usuario, int(sub_str))
            elif "@" in sub_str:
                usuario = (
                    db.query(Usuario)
                    .filter(func.lower(Usuario.email) == sub_str.lower())
                    .first()
                )

        if usuario:
            if usuario.perfil == "superadmin" or not usuario.barbearia_id:
                return False
            barbearia = db.get(Barbearia, usuario.barbearia_id)
            return bool(barbearia and not barbearia.ativa)

        if bid_payload is not None and str(bid_payload).isdigit():
            barbearia = db.get(Barbearia, int(bid_payload))
            return bool(barbearia and not barbearia.ativa)

    return False


class BloqueioBarbeariaSuspensaMiddleware:
    """Middleware ASGI que impede acesso de contas vinculadas a barbearias suspensas."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        method = scope.get("method", "").upper()

        if path == "/auth/login" and method == "POST":
            chunks = []
            more_body = True
            while more_body:
                message = await receive()
                chunks.append(message.get("body", b""))
                more_body = message.get("more_body", False)
            full_body = b"".join(chunks)

            email = None
            try:
                body_json = json.loads(full_body.decode("utf-8"))
                email = (body_json.get("email") or "").strip().lower()
            except Exception:
                email = None

            if email and _email_de_barbearia_suspensa(email):
                resp = JSONResponse(status_code=403, content={"detail": MSG_SUSPENSA})
                await resp(scope, receive, send)
                return

            body_sent = False

            async def replay_receive():
                nonlocal body_sent
                if not body_sent:
                    body_sent = True
                    return {"type": "http.request", "body": full_body, "more_body": False}
                return await receive()

            await self.app(scope, replay_receive, send)
            return

        headers = dict(scope.get("headers") or [])
        auth_header = headers.get(b"authorization", b"").decode("latin1")
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()
            if _token_de_barbearia_suspensa(token):
                resp = JSONResponse(status_code=403, content={"detail": MSG_SUSPENSA})
                await resp(scope, receive, send)
                return

        await self.app(scope, receive, send)


@router.get("/barbearias")
def listar_barbearias_superadmin(
    _: Usuario = Depends(exigir_perfis("superadmin")),
    db: Session = Depends(get_db),
):
    barbearias = db.query(Barbearia).order_by(Barbearia.id.desc()).all()

    donos = (
        db.query(Usuario)
        .filter(Usuario.perfil == "dono", Usuario.barbearia_id.isnot(None))
        .all()
    )
    mapa_donos = {u.barbearia_id: u for u in donos}

    contagem_barbeiros = dict(
        db.query(Barbeiro.barbearia_id, func.count(Barbeiro.id))
        .filter(Barbeiro.ativo.is_(True))
        .group_by(Barbeiro.barbearia_id)
        .all()
    )
    contagem_agendamentos = dict(
        db.query(Agendamento.barbearia_id, func.count(Agendamento.id))
        .group_by(Agendamento.barbearia_id)
        .all()
    )

    resultado = []
    for b in barbearias:
        dono = mapa_donos.get(b.id)
        resultado.append(
            {
                "id": b.id,
                "nome": b.nome,
                "slug": b.slug,
                "telefone": b.telefone,
                "endereco": b.endereco,
                "ativa": bool(b.ativa),
                "evolution_instance": b.evolution_instance or b.slug,
                "dono_nome": dono.nome if dono else None,
                "dono_email": dono.email if dono else None,
                "barbeiros_ativos": int(contagem_barbeiros.get(b.id, 0)),
                "total_agendamentos": int(contagem_agendamentos.get(b.id, 0)),
            }
        )
    return resultado


@router.patch("/barbearias/{barbearia_id}/status")
def alterar_status_barbearia(
    barbearia_id: int,
    body: BarbeariaStatusInput,
    _: Usuario = Depends(exigir_perfis("superadmin")),
    db: Session = Depends(get_db),
):
    barbearia = db.get(Barbearia, barbearia_id)
    if not barbearia:
        raise HTTPException(404, "Barbearia não encontrada.")

    barbearia.ativa = bool(body.ativa)
    db.commit()
    db.refresh(barbearia)

    return {
        "id": barbearia.id,
        "nome": barbearia.nome,
        "ativa": bool(barbearia.ativa),
    }
