from datetime import date, datetime, time, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from agenda_service import ErroAgenda
from models import Agendamento, Barbeiro, Cliente, Servico


def gerar_relatorio_periodo(
    db: Session,
    barbearia_id: int,
    data_inicio: date,
    data_fim: date,
    barbeiro_id: Optional[int] = None,
) -> dict:
    if data_inicio > data_fim:
        raise ErroAgenda("A data inicial não pode ser maior que a data final.", 400)
    if (data_fim - data_inicio).days > 366:
        raise ErroAgenda("O intervalo máximo por consulta é de 366 dias.", 400)

    inicio_dt = datetime.combine(data_inicio, time.min)
    fim_dt = datetime.combine(data_fim + timedelta(days=1), time.min)

    query = (
        db.query(Agendamento, Barbeiro, Cliente, Servico)
        .join(Barbeiro, Agendamento.barbeiro_id == Barbeiro.id)
        .join(Cliente, Agendamento.cliente_id == Cliente.id)
        .join(Servico, Agendamento.servico_id == Servico.id)
        .filter(
            Agendamento.barbearia_id == barbearia_id,
            Agendamento.inicio_em >= inicio_dt,
            Agendamento.inicio_em < fim_dt,
        )
    )
    if barbeiro_id is not None:
        query = query.filter(Agendamento.barbeiro_id == barbeiro_id)

    registros = query.order_by(Agendamento.inicio_em.desc()).all()

    total = len(registros)
    confirmados = 0
    concluidos = 0
    cancelados = 0
    faltas = 0
    faturamento_concluido = 0.0
    faturamento_previsto = 0.0
    valor_perdido = 0.0

    origens = {
        "whatsapp": {"quantidade": 0, "concluidos": 0, "faturamento": 0.0},
        "balcao": {"quantidade": 0, "concluidos": 0, "faturamento": 0.0},
    }

    mapa_barbeiros: dict[int, dict] = {}
    if barbeiro_id is None:
        barbeiros_ativos = (
            db.query(Barbeiro)
            .filter_by(barbearia_id=barbearia_id, ativo=True)
            .order_by(Barbeiro.nome)
            .all()
        )
        for b in barbeiros_ativos:
            mapa_barbeiros[b.id] = {
                "barbeiro_id": b.id,
                "barbeiro_nome": b.nome,
                "ativo": True,
                "total": 0,
                "concluidos": 0,
                "confirmados": 0,
                "cancelados": 0,
                "faltas": 0,
                "faturamento_concluido": 0.0,
                "faturamento_previsto": 0.0,
            }

    mapa_servicos: dict[int, dict] = {}
    ocorrencias: list[dict] = []

    for ag, barb, cli, srv in registros:
        valor = float(ag.preco_cobrado or 0)
        origem = ag.origem if ag.origem in origens else "balcao"
        origens[origem]["quantidade"] += 1

        b_item = mapa_barbeiros.setdefault(
            barb.id,
            {
                "barbeiro_id": barb.id,
                "barbeiro_nome": barb.nome,
                "ativo": bool(barb.ativo),
                "total": 0,
                "concluidos": 0,
                "confirmados": 0,
                "cancelados": 0,
                "faltas": 0,
                "faturamento_concluido": 0.0,
                "faturamento_previsto": 0.0,
            },
        )
        b_item["total"] += 1

        s_item = mapa_servicos.setdefault(
            srv.id,
            {
                "servico_id": srv.id,
                "servico_nome": srv.nome,
                "ativo": bool(srv.ativo),
                "total": 0,
                "concluidos": 0,
                "confirmados": 0,
                "cancelados": 0,
                "faltas": 0,
                "faturamento_concluido": 0.0,
            },
        )
        s_item["total"] += 1

        if ag.status == "concluido":
            concluidos += 1
            faturamento_concluido += valor
            faturamento_previsto += valor
            origens[origem]["concluidos"] += 1
            origens[origem]["faturamento"] += valor
            b_item["concluidos"] += 1
            b_item["faturamento_concluido"] += valor
            b_item["faturamento_previsto"] += valor
            s_item["concluidos"] += 1
            s_item["faturamento_concluido"] += valor
        elif ag.status == "confirmado":
            confirmados += 1
            faturamento_previsto += valor
            b_item["confirmados"] += 1
            b_item["faturamento_previsto"] += valor
            s_item["confirmados"] += 1
        elif ag.status == "cancelado":
            cancelados += 1
            valor_perdido += valor
            b_item["cancelados"] += 1
            s_item["cancelados"] += 1
            ocorrencias.append(
                {
                    "id": ag.id,
                    "data": ag.inicio_em.strftime("%Y-%m-%d"),
                    "hora_inicio": ag.inicio_em.strftime("%H:%M"),
                    "status": ag.status,
                    "origem": ag.origem,
                    "cliente_nome": cli.nome,
                    "barbeiro_nome": barb.nome,
                    "servico_nome": srv.nome,
                    "preco_cobrado": round(valor, 2),
                }
            )
        elif ag.status == "faltou":
            faltas += 1
            valor_perdido += valor
            b_item["faltas"] += 1
            s_item["faltas"] += 1
            ocorrencias.append(
                {
                    "id": ag.id,
                    "data": ag.inicio_em.strftime("%Y-%m-%d"),
                    "hora_inicio": ag.inicio_em.strftime("%H:%M"),
                    "status": ag.status,
                    "origem": ag.origem,
                    "cliente_nome": cli.nome,
                    "barbeiro_nome": barb.nome,
                    "servico_nome": srv.nome,
                    "preco_cobrado": round(valor, 2),
                }
            )

    for dados in origens.values():
        dados["faturamento"] = round(dados["faturamento"], 2)

    por_barbeiro = sorted(
        mapa_barbeiros.values(),
        key=lambda x: (-x["faturamento_concluido"], -x["concluidos"], x["barbeiro_nome"].lower()),
    )
    for item in por_barbeiro:
        item["faturamento_concluido"] = round(item["faturamento_concluido"], 2)
        item["faturamento_previsto"] = round(item["faturamento_previsto"], 2)

    por_servico = sorted(
        mapa_servicos.values(),
        key=lambda x: (-x["faturamento_concluido"], -x["concluidos"], x["servico_nome"].lower()),
    )
    for item in por_servico:
        item["faturamento_concluido"] = round(item["faturamento_concluido"], 2)

    ticket_medio = round(faturamento_concluido / concluidos, 2) if concluidos > 0 else 0.0
    taxa_perda_pct = round(((cancelados + faltas) / total) * 100, 1) if total > 0 else 0.0

    return {
        "periodo": {
            "data_inicio": data_inicio.isoformat(),
            "data_fim": data_fim.isoformat(),
        },
        "resumo": {
            "total_agendamentos": total,
            "confirmados": confirmados,
            "concluidos": concluidos,
            "cancelados": cancelados,
            "faltas": faltas,
            "faturamento_concluido": round(faturamento_concluido, 2),
            "faturamento_previsto": round(faturamento_previsto, 2),
            "valor_perdido": round(valor_perdido, 2),
            "ticket_medio": ticket_medio,
            "taxa_perda_pct": taxa_perda_pct,
        },
        "origens": origens,
        "por_barbeiro": por_barbeiro,
        "por_servico": por_servico,
        "ocorrencias": ocorrencias[:50],
    }
