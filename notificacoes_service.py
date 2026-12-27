import json
import os
import threading
import time
import uuid
from typing import Optional

import redis
from dotenv import load_dotenv
from sqlalchemy.orm import Session

from agenda_service import agora_local, normalizar_telefone
from models import Agendamento, Barbearia, Barbeiro, Cliente, Servico
from whatsapp_provider import ProviderConfig, enviar_texto_provedor_sync, extrair_config_provedor

load_dotenv(".env")

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/1")
NOTIFICAR_WHATSAPP_CANCELAMENTO = os.getenv("NOTIFICAR_WHATSAPP_CANCELAMENTO", "true").lower() == "true"
NOTIFICAR_WHATSAPP_TRANSBORDO = os.getenv("NOTIFICAR_WHATSAPP_TRANSBORDO", "true").lower() == "true"

TTL_NOTIFICACOES_SEG = 48 * 3600
TTL_LIDAS_SEG = 7 * 24 * 3600

_MEM_NOTIFS: dict[int, list[dict]] = {}
_MEM_LIDAS: dict[int, set[str]] = {}


def _get_redis() -> Optional[redis.Redis]:
    try:
        r = redis.from_url(REDIS_URL, decode_responses=True, socket_connect_timeout=1.5)
        r.ping()
        return r
    except Exception:
        return None


def _formatar_destino_whatsapp(telefone: Optional[str]) -> Optional[str]:
    digitos = normalizar_telefone(telefone)
    if not digitos or len(digitos) < 10:
        return None
    if len(digitos) in (10, 11) and not digitos.startswith("55"):
        return f"55{digitos}"
    return digitos


def _enviar_whatsapp_background(config: ProviderConfig, destino: str, texto: str, contexto: str = "alerta") -> None:
    if not destino:
        return

    try:
        from whatsapp_service import _marcar_envio_bot
    except Exception:
        _marcar_envio_bot = None

    if not config.is_meta and _marcar_envio_bot and config.evolution_instance:
        _marcar_envio_bot(config.evolution_instance, destino)

    try:
        res = enviar_texto_provedor_sync(config, destino, texto)
        sent_id = res.get("message_id")
        if not config.is_meta and sent_id and _marcar_envio_bot and config.evolution_instance:
            _marcar_envio_bot(config.evolution_instance, destino, sent_id)
        print(f"[NOTIF] Alerta ({contexto}) enviado via {res['provider']} para {destino}")
    except Exception as exc:
        print(f"[NOTIF] Falha ao enviar alerta ({contexto}) para {destino}: {exc}")


def _salvar_notificacao_painel(barbearia_id: int, notif: dict) -> None:
    chave = f"barber:notifs:{barbearia_id}"
    r = _get_redis()
    if r:
        r.lpush(chave, json.dumps(notif, ensure_ascii=False))
        r.ltrim(chave, 0, 49)
        r.expire(chave, TTL_NOTIFICACOES_SEG)
    else:
        lista = _MEM_NOTIFS.setdefault(barbearia_id, [])
        lista.insert(0, notif)
        del lista[50:]


def notificar_cancelamento_por_agendamento(
    db: Session,
    agendamento_id: int,
    origem_cancelamento: str = "whatsapp_ia",
) -> Optional[dict]:
    """Registra notificação no painel e dispara aviso no WhatsApp do barbeiro."""
    row = (
        db.query(Agendamento, Barbearia, Barbeiro, Cliente, Servico)
        .join(Barbearia, Agendamento.barbearia_id == Barbearia.id)
        .join(Barbeiro, Agendamento.barbeiro_id == Barbeiro.id)
        .join(Cliente, Agendamento.cliente_id == Cliente.id)
        .join(Servico, Agendamento.servico_id == Servico.id)
        .filter(Agendamento.id == agendamento_id)
        .first()
    )
    if not row:
        return None

    ag, barb_shop, barbeiro, cliente, servico = row
    agora = agora_local()
    data_iso = ag.inicio_em.strftime("%Y-%m-%d")
    data_br = ag.inicio_em.strftime("%d/%m/%Y")
    hora_ini = ag.inicio_em.strftime("%H:%M")

    notif = {
        "id": uuid.uuid4().hex[:12],
        "tipo": "cancelamento_ia",
        "agendamento_id": ag.id,
        "barbearia_id": barb_shop.id,
        "barbeiro_id": barbeiro.id,
        "barbeiro_nome": barbeiro.nome,
        "cliente_nome": cliente.nome,
        "cliente_telefone": cliente.telefone,
        "servico_nome": servico.nome,
        "preco_cobrado": round(float(ag.preco_cobrado or 0), 2),
        "data": data_iso,
        "data_br": data_br,
        "hora_inicio": hora_ini,
        "origem_cancelamento": origem_cancelamento,
        "criado_em": agora.isoformat(timespec="seconds"),
        "criado_hora": agora.strftime("%H:%M"),
        "criado_ts": int(time.time()),
    }

    _salvar_notificacao_painel(barb_shop.id, notif)

    destino = _formatar_destino_whatsapp(barbeiro.telefone) or _formatar_destino_whatsapp(barb_shop.telefone)
    if NOTIFICAR_WHATSAPP_CANCELAMENTO and destino:
        try:
            config = extrair_config_provedor(barb_shop)
            texto_alerta = (
                f"⚠️ *Agendamento cancelado pelo cliente*\n\n"
                f"• Barbeiro: {barbeiro.nome}\n"
                f"• Cliente: {cliente.nome}\n"
                f"• Serviço: {servico.nome}\n"
                f"• Data: *{data_br} às {hora_ini}*\n\n"
                f"O horário já foi liberado automaticamente na agenda."
            )
            threading.Thread(
                target=_enviar_whatsapp_background,
                args=(config, destino, texto_alerta, "cancelamento"),
                daemon=True,
            ).start()
        except Exception as exc:
            print(f"[NOTIF] Erro ao preparar alerta de cancelamento: {exc}")

    return notif


def notificar_transferencia_humano(
    barbearia: Barbearia,
    telefone_cliente: str,
    nome_cliente: Optional[str],
    motivo: str,
    resumo: str = "",
) -> dict:
    """Registra pedido de atendimento humano no painel e avisa o número da barbearia."""
    agora = agora_local()
    cliente_exibicao = (nome_cliente or "Cliente").strip()
    notif = {
        "id": uuid.uuid4().hex[:12],
        "tipo": "atendimento_humano",
        "agendamento_id": None,
        "barbearia_id": barbearia.id,
        "barbeiro_id": None,
        "barbeiro_nome": "Recepção / Dono",
        "cliente_nome": cliente_exibicao,
        "cliente_telefone": telefone_cliente,
        "servico_nome": motivo.strip() or "Atendimento humano solicitado",
        "resumo": resumo.strip(),
        "preco_cobrado": 0.0,
        "data": agora.strftime("%Y-%m-%d"),
        "data_br": agora.strftime("%d/%m/%Y"),
        "hora_inicio": agora.strftime("%H:%M"),
        "origem_cancelamento": "transbordo_ia",
        "criado_em": agora.isoformat(timespec="seconds"),
        "criado_hora": agora.strftime("%H:%M"),
        "criado_ts": int(time.time()),
    }

    _salvar_notificacao_painel(barbearia.id, notif)

    destino = _formatar_destino_whatsapp(barbearia.telefone)
    if NOTIFICAR_WHATSAPP_TRANSBORDO and destino and destino != _formatar_destino_whatsapp(telefone_cliente):
        try:
            config = extrair_config_provedor(barbearia)
            bloco_resumo = f"\n• Resumo: {resumo.strip()}" if resumo.strip() else ""
            texto_alerta = (
                f"🙋 *Solicitação de atendimento humano*\n\n"
                f"• Cliente: {cliente_exibicao}\n"
                f"• WhatsApp: {telefone_cliente}\n"
                f"• Motivo: {motivo.strip() or 'Solicitado pelo cliente'}"
                f"{bloco_resumo}\n\n"
                f"A IA foi pausada automaticamente para este número. "
                f"Quando finalizar o atendimento, retome a IA pelo painel."
            )
            threading.Thread(
                target=_enviar_whatsapp_background,
                args=(config, destino, texto_alerta, "transbordo"),
                daemon=True,
            ).start()
        except Exception as exc:
            print(f"[NOTIF] Erro ao preparar alerta de atendimento humano: {exc}")

    return notif


def _carregar_todas_notificacoes(barbearia_id: int) -> list[dict]:
    chave = f"barber:notifs:{barbearia_id}"
    r = _get_redis()
    if r:
        brutos = r.lrange(chave, 0, 49)
        itens = []
        for raw in brutos:
            try:
                itens.append(json.loads(raw))
            except Exception:
                continue
        return itens
    return list(_MEM_NOTIFS.get(barbearia_id, []))


def _carregar_ids_lidos(usuario_id: int) -> set[str]:
    chave = f"barber:notifs_lidas:{usuario_id}"
    r = _get_redis()
    if r:
        return set(r.smembers(chave) or set())
    return set(_MEM_LIDAS.get(usuario_id, set()))


def listar_notificacoes_nao_lidas(
    barbearia_id: int,
    usuario_id: int,
    barbeiro_id: Optional[int] = None,
) -> dict:
    todas = _carregar_todas_notificacoes(barbearia_id)
    lidas = _carregar_ids_lidos(usuario_id)

    nao_lidas = []
    for n in todas:
        if n.get("id") in lidas:
            continue
        if barbeiro_id is not None and n.get("barbeiro_id") not in (None, barbeiro_id):
            continue
        nao_lidas.append(n)

    return {"total": len(nao_lidas), "itens": nao_lidas}


def marcar_notificacoes_lidas(
    barbearia_id: int,
    usuario_id: int,
    ids: Optional[list[str]] = None,
    barbeiro_id: Optional[int] = None,
) -> int:
    alvo_ids = [str(i) for i in (ids or []) if i]
    if not alvo_ids:
        atual = listar_notificacoes_nao_lidas(barbearia_id, usuario_id, barbeiro_id)
        alvo_ids = [n["id"] for n in atual["itens"] if n.get("id")]

    if not alvo_ids:
        return 0

    chave = f"barber:notifs_lidas:{usuario_id}"
    r = _get_redis()
    if r:
        r.sadd(chave, *alvo_ids)
        r.expire(chave, TTL_LIDAS_SEG)
    else:
        _MEM_LIDAS.setdefault(usuario_id, set()).update(alvo_ids)

    return len(alvo_ids)
