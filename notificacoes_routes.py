from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

import notificacoes_service
from auth import get_usuario_atual
from models import Usuario

router = APIRouter(prefix="/notificacoes", tags=["Notificações"])


class MarcarLidasInput(BaseModel):
    ids: Optional[list[str]] = None


def _resolver_escopo(usuario: Usuario, barbearia_id: Optional[int]) -> tuple[int, Optional[int]]:
    if usuario.perfil == "superadmin":
        if not barbearia_id:
            raise HTTPException(400, "Super Admin deve informar barbearia_id.")
        return barbearia_id, None
    if not usuario.barbearia_id:
        raise HTTPException(403, "Usuário sem barbearia vinculada.")
    barbeiro_efetivo = usuario.barbeiro_id if usuario.perfil == "barbeiro" else None
    return usuario.barbearia_id, barbeiro_efetivo


@router.get("")
def obter_notificacoes(
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(get_usuario_atual),
):
    bid, barb_id = _resolver_escopo(usuario, barbearia_id)
    return notificacoes_service.listar_notificacoes_nao_lidas(
        barbearia_id=bid,
        usuario_id=usuario.id,
        barbeiro_id=barb_id,
    )


@router.post("/ler")
def ler_notificacoes(
    body: Optional[MarcarLidasInput] = None,
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(get_usuario_atual),
):
    bid, barb_id = _resolver_escopo(usuario, barbearia_id)
    ids = body.ids if body else None
    marcadas = notificacoes_service.marcar_notificacoes_lidas(
        barbearia_id=bid,
        usuario_id=usuario.id,
        ids=ids,
        barbeiro_id=barb_id,
    )
    return {"marcadas": marcadas}
