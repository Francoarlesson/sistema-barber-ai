from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from auth import exigir_perfis
from lembretes_service import executar_ciclo_lembretes, listar_lembretes_pendentes
from models import Usuario

router = APIRouter(prefix="/lembretes", tags=["Lembretes Automáticos"])


def _resolver_bid(usuario: Usuario, barbearia_id: Optional[int]) -> Optional[int]:
    if usuario.perfil == "superadmin":
        return barbearia_id
    if not usuario.barbearia_id:
        raise HTTPException(403, "Usuário sem barbearia vinculada.")
    return usuario.barbearia_id


@router.get("/pendentes")
def ver_lembretes_pendentes(
    antecedencia_minutos: Optional[int] = Query(default=None, ge=15, le=1440),
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(exigir_perfis("superadmin", "dono")),
):
    bid = _resolver_bid(usuario, barbearia_id)
    itens = listar_lembretes_pendentes(antecedencia_minutos=antecedencia_minutos, barbearia_id=bid)
    return {"total": len(itens), "itens": itens}


@router.post("/executar")
async def disparar_lembretes_agora(
    antecedencia_minutos: Optional[int] = Query(default=None, ge=15, le=1440),
    dry_run: bool = Query(default=False),
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(exigir_perfis("superadmin", "dono")),
):
    bid = _resolver_bid(usuario, barbearia_id)
    return await executar_ciclo_lembretes(
        antecedencia_minutos=antecedencia_minutos,
        barbearia_id=bid,
        dry_run=dry_run,
    )
