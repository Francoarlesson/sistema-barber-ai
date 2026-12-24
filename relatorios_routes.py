from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

import relatorios_service
from auth import get_usuario_atual
from database import get_db
from models import Usuario

router = APIRouter(tags=["Relatórios"])


@router.get("/relatorios/resumo")
def obter_relatorio_resumo(
    data_inicio: date = Query(..., description="Data inicial YYYY-MM-DD"),
    data_fim: date = Query(..., description="Data final YYYY-MM-DD"),
    barbeiro_id: Optional[int] = Query(default=None),
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(get_usuario_atual),
    db: Session = Depends(get_db),
):
    if usuario.perfil == "superadmin":
        if not barbearia_id:
            raise HTTPException(400, "Super Admin deve informar barbearia_id.")
        bid = barbearia_id
    else:
        if not usuario.barbearia_id:
            raise HTTPException(403, "Usuário sem barbearia vinculada.")
        bid = usuario.barbearia_id

    barbeiro_efetivo = usuario.barbeiro_id if usuario.perfil == "barbeiro" else barbeiro_id

    return relatorios_service.gerar_relatorio_periodo(
        db=db,
        barbearia_id=bid,
        data_inicio=data_inicio,
        data_fim=data_fim,
        barbeiro_id=barbeiro_efetivo,
    )
