from datetime import datetime, time
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from agenda_service import agora_local
from auth import get_usuario_atual
from database import get_db
from models import Agendamento, Barbeiro, Cliente, Servico, Usuario

router = APIRouter(tags=["Pendências"])


@router.get("/pendencias-agenda")
def listar_pendencias_agenda(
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
    inicio_hoje = datetime.combine(agora_local().date(), time.min)

    query = (
        db.query(Agendamento, Barbeiro, Cliente, Servico)
        .join(Barbeiro, Agendamento.barbeiro_id == Barbeiro.id)
        .join(Cliente, Agendamento.cliente_id == Cliente.id)
        .join(Servico, Agendamento.servico_id == Servico.id)
        .filter(
            Agendamento.barbearia_id == bid,
            Agendamento.status == "confirmado",
            Agendamento.inicio_em < inicio_hoje,
        )
    )
    if barbeiro_efetivo is not None:
        query = query.filter(Agendamento.barbeiro_id == barbeiro_efetivo)

    registros = query.order_by(Agendamento.inicio_em.desc()).all()

    itens = []
    valor_total = 0.0
    for ag, barb, cli, srv in registros:
        valor = float(ag.preco_cobrado or 0)
        valor_total += valor
        itens.append(
            {
                "id": ag.id,
                "data": ag.inicio_em.strftime("%Y-%m-%d"),
                "hora_inicio": ag.inicio_em.strftime("%H:%M"),
                "hora_fim": ag.fim_em.strftime("%H:%M"),
                "barbeiro_id": barb.id,
                "barbeiro_nome": barb.nome,
                "cliente_nome": cli.nome,
                "cliente_telefone": cli.telefone,
                "servico_nome": srv.nome,
                "preco_cobrado": round(valor, 2),
                "origem": ag.origem,
                "observacoes": ag.observacoes,
            }
        )

    return {
        "total": len(itens),
        "valor_total": round(valor_total, 2),
        "itens": itens,
    }
