import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models import Agendamento, Barbeiro, BloqueioAgenda, Cliente, Servico

FUSO_BRASIL = ZoneInfo("America/Sao_Paulo")
STATUS_VALIDOS = {"confirmado", "concluido", "cancelado", "faltou"}


class ErroAgenda(Exception):
    def __init__(self, mensagem: str, status_code: int = 400):
        super().__init__(mensagem)
        self.mensagem = mensagem
        self.status_code = status_code


def agora_local() -> datetime:
    return datetime.now(FUSO_BRASIL).replace(tzinfo=None, second=0, microsecond=0)


def para_local_naive(dt: datetime) -> datetime:
    if dt.tzinfo is not None:
        dt = dt.astimezone(FUSO_BRASIL).replace(tzinfo=None)
    return dt.replace(second=0, microsecond=0)


def normalizar_telefone(telefone: Optional[str]) -> Optional[str]:
    if not telefone:
        return None
    digitos = re.sub(r"\D+", "", telefone)
    return digitos or None


def _parse_hora(hora_str: str) -> time:
    partes = hora_str.strip().split(":")
    return time(int(partes[0]), int(partes[1]))


def _intervalos_sobrepostos(inicio_a: datetime, fim_a: datetime, inicio_b: datetime, fim_b: datetime) -> bool:
    return inicio_a < fim_b and fim_a > inicio_b


def _serializar_agendamento(
    ag: Agendamento,
    barbeiro: Barbeiro,
    cliente: Cliente,
    servico: Servico,
) -> dict:
    return {
        "id": ag.id,
        "barbearia_id": ag.barbearia_id,
        "barbeiro_id": ag.barbeiro_id,
        "barbeiro_nome": barbeiro.nome,
        "cliente_id": ag.cliente_id,
        "cliente_nome": cliente.nome,
        "cliente_telefone": cliente.telefone,
        "servico_id": ag.servico_id,
        "servico_nome": servico.nome,
        "duracao_minutos": servico.duracao_minutos,
        "inicio_em": ag.inicio_em.isoformat(timespec="minutes"),
        "fim_em": ag.fim_em.isoformat(timespec="minutes"),
        "hora_inicio": ag.inicio_em.strftime("%H:%M"),
        "hora_fim": ag.fim_em.strftime("%H:%M"),
        "origem": ag.origem,
        "status": ag.status,
        "preco_cobrado": float(ag.preco_cobrado),
        "observacoes": ag.observacoes,
    }


# ---------- Clientes ----------
def obter_ou_criar_cliente(
    db: Session,
    barbearia_id: int,
    nome: str,
    telefone: Optional[str] = None,
    observacoes: Optional[str] = None,
) -> Cliente:
    nome_limpo = nome.strip()
    if not nome_limpo:
        raise ErroAgenda("Nome do cliente é obrigatório.", 400)

    tel_limpo = normalizar_telefone(telefone)
    if tel_limpo:
        existente = (
            db.query(Cliente)
            .filter_by(barbearia_id=barbearia_id, telefone=tel_limpo)
            .first()
        )
        if existente:
            if not existente.nome and nome_limpo:
                existente.nome = nome_limpo
            return existente

    cliente = Cliente(
        barbearia_id=barbearia_id,
        nome=nome_limpo,
        telefone=tel_limpo,
        observacoes=observacoes,
    )
    db.add(cliente)
    db.flush()
    return cliente


def listar_clientes(db: Session, barbearia_id: int, busca: Optional[str] = None) -> list[dict]:
    query = db.query(Cliente).filter_by(barbearia_id=barbearia_id)
    if busca and busca.strip():
        termo = f"%{busca.strip()}%"
        digitos = normalizar_telefone(busca)
        condicoes = [Cliente.nome.ilike(termo)]
        if digitos:
            condicoes.append(Cliente.telefone.ilike(f"%{digitos}%"))
        query = query.filter(or_(*condicoes))

    clientes = query.order_by(Cliente.nome).limit(100).all()
    return [
        {
            "id": c.id,
            "nome": c.nome,
            "telefone": c.telefone,
            "observacoes": c.observacoes,
        }
        for c in clientes
    ]


def remover_cliente(db: Session, barbearia_id: int, cliente_id: int) -> None:
    cliente = db.query(Cliente).filter_by(id=cliente_id, barbearia_id=barbearia_id).first()
    if not cliente:
        raise ErroAgenda("Cliente não encontrado.", 404)

    ag_confirmado = (
        db.query(Agendamento)
        .filter_by(barbearia_id=barbearia_id, cliente_id=cliente.id, status="confirmado")
        .first()
    )
    if ag_confirmado:
        raise ErroAgenda(
            "Este cliente possui agendamento confirmado. Cancele ou conclua o horário antes de excluir.",
            409,
        )

    db.query(Agendamento).filter_by(barbearia_id=barbearia_id, cliente_id=cliente.id).delete()
    db.delete(cliente)
    db.commit()


def remover_barbeiro(db: Session, barbearia_id: int, barbeiro_id: int) -> None:
    from models import Usuario

    barbeiro = (
        db.query(Barbeiro)
        .filter_by(id=barbeiro_id, barbearia_id=barbearia_id, ativo=True)
        .first()
    )
    if not barbeiro:
        raise ErroAgenda("Barbeiro não encontrado.", 404)

    ag_confirmado = (
        db.query(Agendamento)
        .filter_by(barbearia_id=barbearia_id, barbeiro_id=barbeiro.id, status="confirmado")
        .first()
    )
    if ag_confirmado:
        raise ErroAgenda(
            "Este barbeiro possui agendamento confirmado. Cancele, conclua ou reagende os horários antes de excluir.",
            409,
        )

    barbeiro.ativo = False
    db.query(Usuario).filter_by(barbearia_id=barbearia_id, barbeiro_id=barbeiro.id).update({"ativo": False})
    db.query(BloqueioAgenda).filter_by(barbearia_id=barbearia_id, barbeiro_id=barbeiro.id).delete()
    db.commit()


def remover_servico(db: Session, barbearia_id: int, servico_id: int) -> None:
    servico = (
        db.query(Servico)
        .filter_by(id=servico_id, barbearia_id=barbearia_id, ativo=True)
        .first()
    )
    if not servico:
        raise ErroAgenda("Serviço não encontrado.", 404)

    ag_confirmado = (
        db.query(Agendamento)
        .filter_by(barbearia_id=barbearia_id, servico_id=servico.id, status="confirmado")
        .first()
    )
    if ag_confirmado:
        raise ErroAgenda(
            "Este serviço possui agendamento confirmado. Cancele ou conclua os horários antes de excluir.",
            409,
        )

    servico.ativo = False
    db.commit()


# ---------- Disponibilidade ----------
def calcular_horarios_livres(
    db: Session,
    barbearia_id: int,
    data_alvo: date,
    servico_id: int,
    barbeiro_id: Optional[int] = None,
    passo_minutos: Optional[int] = None,
) -> dict:
    servico = (
        db.query(Servico)
        .filter_by(id=servico_id, barbearia_id=barbearia_id, ativo=True)
        .first()
    )
    if not servico:
        raise ErroAgenda("Serviço não encontrado ou inativo nesta barbearia.", 404)

    query_barbeiros = db.query(Barbeiro).filter_by(barbearia_id=barbearia_id, ativo=True)
    if barbeiro_id is not None:
        query_barbeiros = query_barbeiros.filter_by(id=barbeiro_id)
    barbeiros = query_barbeiros.order_by(Barbeiro.nome).all()

    if barbeiro_id is not None and not barbeiros:
        raise ErroAgenda("Barbeiro não encontrado ou inativo nesta barbearia.", 404)

    passo = passo_minutos or (30 if servico.duracao_minutos % 30 == 0 else 15)
    duracao = timedelta(minutes=servico.duracao_minutos)
    delta_passo = timedelta(minutes=passo)

    inicio_janela_dia = datetime.combine(data_alvo, time.min)
    fim_janela_dia = datetime.combine(data_alvo + timedelta(days=1), time.min)
    agora = agora_local()
    dia_semana_chave = str(data_alvo.weekday())

    resultado_barbeiros = []
    for barbeiro in barbeiros:
        expediente_dia = (barbeiro.expediente or {}).get(dia_semana_chave)
        if not expediente_dia or not expediente_dia.get("inicio") or not expediente_dia.get("fim"):
            resultado_barbeiros.append(
                {
                    "barbeiro_id": barbeiro.id,
                    "barbeiro_nome": barbeiro.nome,
                    "atende_no_dia": False,
                    "horarios": [],
                }
            )
            continue

        inicio_exp = datetime.combine(data_alvo, _parse_hora(expediente_dia["inicio"]))
        fim_exp = datetime.combine(data_alvo, _parse_hora(expediente_dia["fim"]))

        ocupados: list[tuple[datetime, datetime]] = []

        if expediente_dia.get("almoco_inicio") and expediente_dia.get("almoco_fim"):
            ocupados.append(
                (
                    datetime.combine(data_alvo, _parse_hora(expediente_dia["almoco_inicio"])),
                    datetime.combine(data_alvo, _parse_hora(expediente_dia["almoco_fim"])),
                )
            )

        agendamentos = (
            db.query(Agendamento)
            .filter(
                Agendamento.barbearia_id == barbearia_id,
                Agendamento.barbeiro_id == barbeiro.id,
                Agendamento.status == "confirmado",
                Agendamento.inicio_em < fim_janela_dia,
                Agendamento.fim_em > inicio_janela_dia,
            )
            .all()
        )
        for ag in agendamentos:
            ocupados.append((ag.inicio_em, ag.fim_em))

        bloqueios = (
            db.query(BloqueioAgenda)
            .filter(
                BloqueioAgenda.barbearia_id == barbearia_id,
                BloqueioAgenda.barbeiro_id == barbeiro.id,
                BloqueioAgenda.inicio_em < fim_janela_dia,
                BloqueioAgenda.fim_em > inicio_janela_dia,
            )
            .all()
        )
        for bl in bloqueios:
            ocupados.append((bl.inicio_em, bl.fim_em))

        livres = []
        cursor = inicio_exp
        while cursor + duracao <= fim_exp:
            fim_slot = cursor + duracao
            if data_alvo == agora.date() and cursor < agora:
                cursor += delta_passo
                continue

            conflito = any(
                _intervalos_sobrepostos(cursor, fim_slot, oc_ini, oc_fim)
                for oc_ini, oc_fim in ocupados
            )
            if not conflito:
                livres.append(
                    {
                        "hora": cursor.strftime("%H:%M"),
                        "inicio_em": cursor.isoformat(timespec="minutes"),
                        "fim_em": fim_slot.isoformat(timespec="minutes"),
                    }
                )
            cursor += delta_passo

        resultado_barbeiros.append(
            {
                "barbeiro_id": barbeiro.id,
                "barbeiro_nome": barbeiro.nome,
                "atende_no_dia": True,
                "horarios": livres,
            }
        )

    return {
        "data": data_alvo.isoformat(),
        "servico": {
            "id": servico.id,
            "nome": servico.nome,
            "duracao_minutos": servico.duracao_minutos,
            "preco": float(servico.preco),
        },
        "barbeiros": resultado_barbeiros,
    }


# ---------- Validação e Agendamentos ----------
def validar_horario_disponivel(
    db: Session,
    barbearia_id: int,
    barbeiro: Barbeiro,
    inicio_em: datetime,
    fim_em: datetime,
    ignorar_expediente: bool = False,
    ignorar_agendamento_id: Optional[int] = None,
) -> None:
    if inicio_em >= fim_em:
        raise ErroAgenda("O horário final precisa ser maior que o inicial.", 400)
    if inicio_em.date() != fim_em.date():
        raise ErroAgenda("O agendamento deve começar e terminar no mesmo dia.", 400)

    if not ignorar_expediente:
        exp_dia = (barbeiro.expediente or {}).get(str(inicio_em.weekday()))
        if not exp_dia or not exp_dia.get("inicio") or not exp_dia.get("fim"):
            raise ErroAgenda(f"{barbeiro.nome} não atende nesse dia da semana.", 400)

        inicio_exp = datetime.combine(inicio_em.date(), _parse_hora(exp_dia["inicio"]))
        fim_exp = datetime.combine(inicio_em.date(), _parse_hora(exp_dia["fim"]))
        if inicio_em < inicio_exp or fim_em > fim_exp:
            raise ErroAgenda(
                f"Horário fora do expediente de {barbeiro.nome} ({exp_dia['inicio']} às {exp_dia['fim']}).",
                400,
            )

        if exp_dia.get("almoco_inicio") and exp_dia.get("almoco_fim"):
            alm_ini = datetime.combine(inicio_em.date(), _parse_hora(exp_dia["almoco_inicio"]))
            alm_fim = datetime.combine(inicio_em.date(), _parse_hora(exp_dia["almoco_fim"]))
            if _intervalos_sobrepostos(inicio_em, fim_em, alm_ini, alm_fim):
                raise ErroAgenda(
                    f"Horário coincide com o intervalo de almoço de {barbeiro.nome} ({exp_dia['almoco_inicio']} às {exp_dia['almoco_fim']}).",
                    409,
                )

    bloqueio = (
        db.query(BloqueioAgenda)
        .filter(
            BloqueioAgenda.barbearia_id == barbearia_id,
            BloqueioAgenda.barbeiro_id == barbeiro.id,
            BloqueioAgenda.inicio_em < fim_em,
            BloqueioAgenda.fim_em > inicio_em,
        )
        .first()
    )
    if bloqueio:
        motivo = f" ({bloqueio.motivo})" if bloqueio.motivo else ""
        raise ErroAgenda(f"Horário bloqueado na agenda de {barbeiro.nome}{motivo}.", 409)

    query_conflito = db.query(Agendamento).filter(
        Agendamento.barbearia_id == barbearia_id,
        Agendamento.barbeiro_id == barbeiro.id,
        Agendamento.status == "confirmado",
        Agendamento.inicio_em < fim_em,
        Agendamento.fim_em > inicio_em,
    )
    if ignorar_agendamento_id is not None:
        query_conflito = query_conflito.filter(Agendamento.id != ignorar_agendamento_id)

    if query_conflito.first():
        raise ErroAgenda(f"Já existe um agendamento confirmado nesse horário para {barbeiro.nome}.", 409)


def criar_agendamento(
    db: Session,
    barbearia_id: int,
    barbeiro_id: int,
    servico_id: int,
    inicio_em: datetime,
    origem: str = "balcao",
    cliente_id: Optional[int] = None,
    cliente_nome: Optional[str] = None,
    cliente_telefone: Optional[str] = None,
    observacoes: Optional[str] = None,
    ignorar_expediente: bool = False,
) -> dict:
    barbeiro = db.query(Barbeiro).filter_by(id=barbeiro_id, barbearia_id=barbearia_id, ativo=True).first()
    if not barbeiro:
        raise ErroAgenda("Barbeiro não encontrado ou inativo.", 404)

    servico = db.query(Servico).filter_by(id=servico_id, barbearia_id=barbearia_id, ativo=True).first()
    if not servico:
        raise ErroAgenda("Serviço não encontrado ou inativo.", 404)

    if cliente_id is not None:
        cliente = db.query(Cliente).filter_by(id=cliente_id, barbearia_id=barbearia_id).first()
        if not cliente:
            raise ErroAgenda("Cliente não encontrado nesta barbearia.", 404)
    elif cliente_nome:
        cliente = obter_ou_criar_cliente(db, barbearia_id, cliente_nome, cliente_telefone)
    else:
        raise ErroAgenda("Informe cliente_id ou cliente_nome para agendar.", 400)

    inicio_local = para_local_naive(inicio_em)
    fim_local = inicio_local + timedelta(minutes=servico.duracao_minutos)

    validar_horario_disponivel(
        db=db,
        barbearia_id=barbearia_id,
        barbeiro=barbeiro,
        inicio_em=inicio_local,
        fim_em=fim_local,
        ignorar_expediente=ignorar_expediente,
    )

    agendamento = Agendamento(
        barbearia_id=barbearia_id,
        barbeiro_id=barbeiro.id,
        cliente_id=cliente.id,
        servico_id=servico.id,
        inicio_em=inicio_local,
        fim_em=fim_local,
        origem=origem if origem in ("whatsapp", "balcao") else "balcao",
        status="confirmado",
        preco_cobrado=Decimal(servico.preco),
        observacoes=observacoes,
    )
    db.add(agendamento)

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if "uq_agendamento_sem_conflito" in str(exc.orig):
            raise ErroAgenda("Esse horário acabou de ser reservado por outro cliente.", 409)
        raise ErroAgenda("Não foi possível salvar o agendamento por conflito de dados.", 409)

    db.refresh(agendamento)
    return _serializar_agendamento(agendamento, barbeiro, cliente, servico)


def listar_agendamentos_dia(
    db: Session,
    barbearia_id: int,
    data_alvo: date,
    barbeiro_id: Optional[int] = None,
    status: Optional[str] = None,
) -> dict:
    inicio_dia = datetime.combine(data_alvo, time.min)
    fim_dia = datetime.combine(data_alvo + timedelta(days=1), time.min)

    query = (
        db.query(Agendamento, Barbeiro, Cliente, Servico)
        .join(Barbeiro, Agendamento.barbeiro_id == Barbeiro.id)
        .join(Cliente, Agendamento.cliente_id == Cliente.id)
        .join(Servico, Agendamento.servico_id == Servico.id)
        .filter(
            Agendamento.barbearia_id == barbearia_id,
            Agendamento.inicio_em >= inicio_dia,
            Agendamento.inicio_em < fim_dia,
        )
    )
    if barbeiro_id is not None:
        query = query.filter(Agendamento.barbeiro_id == barbeiro_id)
    if status:
        query = query.filter(Agendamento.status == status)

    registros = query.order_by(Agendamento.inicio_em.asc()).all()
    itens = [_serializar_agendamento(ag, barb, cli, serv) for ag, barb, cli, serv in registros]

    faturamento_concluido = sum(i["preco_cobrado"] for i in itens if i["status"] == "concluido")
    faturamento_previsto = sum(i["preco_cobrado"] for i in itens if i["status"] in ("confirmado", "concluido"))

    return {
        "data": data_alvo.isoformat(),
        "resumo": {
            "total": len(itens),
            "confirmados": sum(1 for i in itens if i["status"] == "confirmado"),
            "concluidos": sum(1 for i in itens if i["status"] == "concluido"),
            "cancelados": sum(1 for i in itens if i["status"] == "cancelado"),
            "faltas": sum(1 for i in itens if i["status"] == "faltou"),
            "faturamento_concluido": round(faturamento_concluido, 2),
            "faturamento_previsto": round(faturamento_previsto, 2),
        },
        "itens": itens,
    }


def atualizar_status_agendamento(
    db: Session,
    barbearia_id: int,
    agendamento_id: int,
    novo_status: str,
    barbeiro_restrito_id: Optional[int] = None,
) -> dict:
    if novo_status not in STATUS_VALIDOS:
        raise ErroAgenda(f"Status inválido. Use um de: {', '.join(sorted(STATUS_VALIDOS))}.", 400)

    registro = (
        db.query(Agendamento, Barbeiro, Cliente, Servico)
        .join(Barbeiro, Agendamento.barbeiro_id == Barbeiro.id)
        .join(Cliente, Agendamento.cliente_id == Cliente.id)
        .join(Servico, Agendamento.servico_id == Servico.id)
        .filter(Agendamento.id == agendamento_id, Agendamento.barbearia_id == barbearia_id)
        .first()
    )
    if not registro:
        raise ErroAgenda("Agendamento não encontrado.", 404)

    ag, barbeiro, cliente, servico = registro
    if barbeiro_restrito_id is not None and ag.barbeiro_id != barbeiro_restrito_id:
        raise ErroAgenda("Você só pode alterar agendamentos da sua própria agenda.", 403)

    if novo_status == "confirmado" and ag.status != "confirmado":
        validar_horario_disponivel(
            db=db,
            barbearia_id=barbearia_id,
            barbeiro=barbeiro,
            inicio_em=ag.inicio_em,
            fim_em=ag.fim_em,
            ignorar_expediente=True,
            ignorar_agendamento_id=ag.id,
        )

    ag.status = novo_status
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ErroAgenda("Não foi possível reconfirmar: outro agendamento já ocupou esse horário.", 409)

    db.refresh(ag)
    return _serializar_agendamento(ag, barbeiro, cliente, servico)


def reagendar_agendamento(
    db: Session,
    barbearia_id: int,
    agendamento_id: int,
    novo_inicio_em: datetime,
    novo_barbeiro_id: Optional[int] = None,
    barbeiro_restrito_id: Optional[int] = None,
    ignorar_expediente: bool = False,
) -> dict:
    registro = (
        db.query(Agendamento, Barbeiro, Cliente, Servico)
        .join(Barbeiro, Agendamento.barbeiro_id == Barbeiro.id)
        .join(Cliente, Agendamento.cliente_id == Cliente.id)
        .join(Servico, Agendamento.servico_id == Servico.id)
        .filter(Agendamento.id == agendamento_id, Agendamento.barbearia_id == barbearia_id)
        .first()
    )
    if not registro:
        raise ErroAgenda("Agendamento não encontrado.", 404)

    ag, barbeiro_atual, cliente, servico = registro
    if barbeiro_restrito_id is not None and ag.barbeiro_id != barbeiro_restrito_id:
        raise ErroAgenda("Você só pode reagendar horários da sua própria agenda.", 403)
    if ag.status != "confirmado":
        raise ErroAgenda("Apenas agendamentos confirmados podem ser reagendados.", 400)

    barbeiro_destino = barbeiro_atual
    if novo_barbeiro_id is not None and novo_barbeiro_id != ag.barbeiro_id:
        barbeiro_destino = (
            db.query(Barbeiro)
            .filter_by(id=novo_barbeiro_id, barbearia_id=barbearia_id, ativo=True)
            .first()
        )
        if not barbeiro_destino:
            raise ErroAgenda("Barbeiro de destino não encontrado ou inativo.", 404)

    inicio_local = para_local_naive(novo_inicio_em)
    fim_local = inicio_local + timedelta(minutes=servico.duracao_minutos)

    validar_horario_disponivel(
        db=db,
        barbearia_id=barbearia_id,
        barbeiro=barbeiro_destino,
        inicio_em=inicio_local,
        fim_em=fim_local,
        ignorar_expediente=ignorar_expediente,
        ignorar_agendamento_id=ag.id,
    )

    ag.barbeiro_id = barbeiro_destino.id
    ag.inicio_em = inicio_local
    ag.fim_em = fim_local
    ag.lembrete_enviado = False

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ErroAgenda("O novo horário acabou de ser ocupado por outro cliente.", 409)

    db.refresh(ag)
    return _serializar_agendamento(ag, barbeiro_destino, cliente, servico)


# ---------- Bloqueios de Agenda ----------
def criar_bloqueio(
    db: Session,
    barbearia_id: int,
    barbeiro_id: int,
    inicio_em: datetime,
    fim_em: datetime,
    motivo: Optional[str] = None,
) -> dict:
    barbeiro = db.query(Barbeiro).filter_by(id=barbeiro_id, barbearia_id=barbearia_id, ativo=True).first()
    if not barbeiro:
        raise ErroAgenda("Barbeiro não encontrado ou inativo.", 404)

    inicio_local = para_local_naive(inicio_em)
    fim_local = para_local_naive(fim_em)
    if inicio_local >= fim_local:
        raise ErroAgenda("O fim do bloqueio deve ser maior que o início.", 400)

    conflito = (
        db.query(Agendamento)
        .filter(
            Agendamento.barbearia_id == barbearia_id,
            Agendamento.barbeiro_id == barbeiro.id,
            Agendamento.status == "confirmado",
            Agendamento.inicio_em < fim_local,
            Agendamento.fim_em > inicio_local,
        )
        .first()
    )
    if conflito:
        raise ErroAgenda(
            f"Existe um agendamento confirmado às {conflito.inicio_em.strftime('%H:%M')}. Cancele ou reagende antes de bloquear.",
            409,
        )

    bloqueio = BloqueioAgenda(
        barbearia_id=barbearia_id,
        barbeiro_id=barbeiro.id,
        inicio_em=inicio_local,
        fim_em=fim_local,
        motivo=motivo.strip() if motivo else None,
    )
    db.add(bloqueio)
    db.commit()
    db.refresh(bloqueio)
    return {
        "id": bloqueio.id,
        "barbeiro_id": bloqueio.barbeiro_id,
        "barbeiro_nome": barbeiro.nome,
        "inicio_em": bloqueio.inicio_em.isoformat(timespec="minutes"),
        "fim_em": bloqueio.fim_em.isoformat(timespec="minutes"),
        "hora_inicio": bloqueio.inicio_em.strftime("%H:%M"),
        "hora_fim": bloqueio.fim_em.strftime("%H:%M"),
        "motivo": bloqueio.motivo,
    }


def listar_bloqueios_dia(
    db: Session,
    barbearia_id: int,
    data_alvo: date,
    barbeiro_id: Optional[int] = None,
) -> list[dict]:
    inicio_dia = datetime.combine(data_alvo, time.min)
    fim_dia = datetime.combine(data_alvo + timedelta(days=1), time.min)

    query = (
        db.query(BloqueioAgenda, Barbeiro)
        .join(Barbeiro, BloqueioAgenda.barbeiro_id == Barbeiro.id)
        .filter(
            BloqueioAgenda.barbearia_id == barbearia_id,
            BloqueioAgenda.inicio_em < fim_dia,
            BloqueioAgenda.fim_em > inicio_dia,
        )
    )
    if barbeiro_id is not None:
        query = query.filter(BloqueioAgenda.barbeiro_id == barbeiro_id)

    registros = query.order_by(BloqueioAgenda.inicio_em.asc()).all()
    return [
        {
            "id": bl.id,
            "barbeiro_id": bl.barbeiro_id,
            "barbeiro_nome": barb.nome,
            "inicio_em": bl.inicio_em.isoformat(timespec="minutes"),
            "fim_em": bl.fim_em.isoformat(timespec="minutes"),
            "hora_inicio": bl.inicio_em.strftime("%H:%M"),
            "hora_fim": bl.fim_em.strftime("%H:%M"),
            "motivo": bl.motivo,
        }
        for bl, barb in registros
    ]


def remover_bloqueio(
    db: Session,
    barbearia_id: int,
    bloqueio_id: int,
    barbeiro_restrito_id: Optional[int] = None,
) -> None:
    bloqueio = db.query(BloqueioAgenda).filter_by(id=bloqueio_id, barbearia_id=barbearia_id).first()
    if not bloqueio:
        raise ErroAgenda("Bloqueio não encontrado.", 404)
    if barbeiro_restrito_id is not None and bloqueio.barbeiro_id != barbeiro_restrito_id:
        raise ErroAgenda("Você só pode remover bloqueios da sua própria agenda.", 403)
    db.delete(bloqueio)
    db.commit()
