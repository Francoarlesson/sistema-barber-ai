import os
from datetime import datetime, time
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from models import Barbearia, Barbeiro, EXPEDIENTE_PADRAO

FUSO_HORARIO = os.getenv("FUSO_HORARIO", "America/Sao_Paulo")

DIAS_SEMANA_ARTIGO = {
    0: "na segunda-feira",
    1: "na terça-feira",
    2: "na quarta-feira",
    3: "na quinta-feira",
    4: "na sexta-feira",
    5: "no sábado",
    6: "no domingo",
}


def _agora_local(fuso: str = FUSO_HORARIO) -> datetime:
    try:
        return datetime.now(ZoneInfo(fuso))
    except Exception:
        return datetime.now()


def _parse_hora(valor: Optional[str]) -> Optional[time]:
    if not valor or not isinstance(valor, str):
        return None
    partes = valor.strip().split(":")
    if len(partes) != 2:
        return None
    try:
        return time(int(partes[0]), int(partes[1]))
    except ValueError:
        return None


def _obter_expedientes_barbearia(db: Session, barbearia_id: int) -> list[dict]:
    barbeiros = (
        db.query(Barbeiro)
        .filter(Barbeiro.barbearia_id == barbearia_id, Barbeiro.ativo.is_(True))
        .all()
    )
    expedientes = [b.expediente for b in barbeiros if isinstance(b.expediente, dict)]
    return expedientes if expedientes else [EXPEDIENTE_PADRAO]


def _intervalos_do_dia(expedientes: list[dict], dia_semana: int) -> list[tuple[time, time]]:
    chave = str(dia_semana)
    intervalos: list[tuple[time, time]] = []
    for exp in expedientes:
        dia = exp.get(chave)
        if not isinstance(dia, dict):
            continue
        inicio = _parse_hora(dia.get("inicio"))
        fim = _parse_hora(dia.get("fim"))
        if inicio and fim and inicio < fim:
            intervalos.append((inicio, fim))
    return intervalos


def avaliar_expedientes(
    expedientes: list[dict],
    nome_barbearia: str,
    agora: Optional[datetime] = None,
) -> tuple[bool, Optional[str]]:
    momento = agora or _agora_local()
    hora_atual = momento.time().replace(tzinfo=None)
    dia_hoje = momento.weekday()

    for inicio, fim in _intervalos_do_dia(expedientes, dia_hoje):
        if inicio <= hora_atual < fim:
            return True, None

    detalhe_retorno = ""
    for deslocamento in range(0, 7):
        dia_alvo = (dia_hoje + deslocamento) % 7
        intervalos = _intervalos_do_dia(expedientes, dia_alvo)
        if deslocamento == 0:
            candidatos = [ini for ini, _ in intervalos if ini > hora_atual]
        else:
            candidatos = [ini for ini, _ in intervalos]

        if candidatos:
            proximo_inicio = min(candidatos).strftime("%H:%M")
            if deslocamento == 0:
                detalhe_retorno = f" (abrimos hoje às {proximo_inicio})"
            elif deslocamento == 1:
                detalhe_retorno = f" (voltamos amanhã às {proximo_inicio})"
            else:
                detalhe_retorno = f" (voltamos {DIAS_SEMANA_ARTIGO[dia_alvo]} às {proximo_inicio})"
            break

    aviso = (
        f"🕒 *Aviso:* No momento a *{nome_barbearia}* está fora do expediente{detalhe_retorno}, "
        f"mas já posso te ajudar a agendar seu horário por aqui!"
    )
    return False, aviso


def verificar_status_expediente(
    db: Session,
    barbearia: Barbearia,
    agora: Optional[datetime] = None,
) -> tuple[bool, Optional[str]]:
    expedientes = _obter_expedientes_barbearia(db, barbearia.id)
    return avaliar_expedientes(expedientes, barbearia.nome, agora=agora)
