import os
from datetime import timedelta
from typing import Optional

import redis
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from dotenv import load_dotenv

from agenda_service import agora_local, normalizar_telefone
from database import SessionLocal
from evolution_client import EvolutionClient
from models import Agendamento, Barbearia, Barbeiro, Cliente, Servico
from whatsapp_service import _marcar_envio_bot

load_dotenv()

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/1")
LEMBRETES_ATIVOS = os.getenv("LEMBRETES_ATIVOS", "true").lower() == "true"
LEMBRETE_ANTECEDENCIA_MINUTOS = int(os.getenv("LEMBRETE_ANTECEDENCIA_MINUTOS", "120"))
LEMBRETE_INTERVALO_MINUTOS = int(os.getenv("LEMBRETE_INTERVALO_MINUTOS", "5"))

_scheduler: Optional[AsyncIOScheduler] = None


def _get_redis() -> Optional[redis.Redis]:
    try:
        r = redis.from_url(REDIS_URL, decode_responses=True, socket_connect_timeout=1.5)
        r.ping()
        return r
    except Exception:
        return None


def _adquirir_trava(agendamento_id: int) -> bool:
    r = _get_redis()
    if not r:
        return True
    return bool(r.set(f"barber:lock:lembrete:{agendamento_id}", "1", nx=True, ex=600))


def _formatar_destino_whatsapp(telefone: Optional[str]) -> Optional[str]:
    digitos = normalizar_telefone(telefone)
    if not digitos or len(digitos) < 10:
        return None
    if len(digitos) in (10, 11) and not digitos.startswith("55"):
        return f"55{digitos}"
    return digitos


def _montar_texto_lembrete(item: dict) -> str:
    endereco_linha = f"\nEndereço: {item['endereco']}" if item.get("endereco") else ""
    return (
        f"Olá, {item['cliente_nome']}! Passando para lembrar do seu horário hoje "
        f"na *{item['barbearia_nome']}*:\n\n"
        f"• Serviço: {item['servico_nome']}\n"
        f"• Barbeiro: {item['barbeiro_nome']}\n"
        f"• Horário: *{item['hora_inicio']}*"
        f"{endereco_linha}\n\n"
        f"Se precisar remarcar ou cancelar, é só responder por aqui mesmo!"
    )


def listar_lembretes_pendentes(
    antecedencia_minutos: Optional[int] = None,
    barbearia_id: Optional[int] = None,
) -> list[dict]:
    minutos = antecedencia_minutos or LEMBRETE_ANTECEDENCIA_MINUTOS
    agora = agora_local()
    limite_minimo = agora + timedelta(minutes=10)
    limite_maximo = agora + timedelta(minutes=minutos)

    with SessionLocal() as db:
        query = (
            db.query(Agendamento, Barbearia, Barbeiro, Cliente, Servico)
            .join(Barbearia, Agendamento.barbearia_id == Barbearia.id)
            .join(Barbeiro, Agendamento.barbeiro_id == Barbeiro.id)
            .join(Cliente, Agendamento.cliente_id == Cliente.id)
            .join(Servico, Agendamento.servico_id == Servico.id)
            .filter(
                Barbearia.ativa.is_(True),
                Agendamento.status == "confirmado",
                Agendamento.lembrete_enviado.is_(False),
                Agendamento.inicio_em >= limite_minimo,
                Agendamento.inicio_em <= limite_maximo,
            )
            .order_by(Agendamento.inicio_em.asc())
        )
        if barbearia_id is not None:
            query = query.filter(Agendamento.barbearia_id == barbearia_id)

        pendentes = []
        for ag, barb_shop, barbeiro, cliente, servico in query.all():
            destino = _formatar_destino_whatsapp(cliente.telefone)
            instancia = barb_shop.evolution_instance or barb_shop.slug
            if not destino or not instancia:
                continue
            pendentes.append(
                {
                    "agendamento_id": ag.id,
                    "barbearia_id": barb_shop.id,
                    "barbearia_nome": barb_shop.nome,
                    "endereco": barb_shop.endereco,
                    "instancia": instancia,
                    "cliente_nome": cliente.nome,
                    "destino": destino,
                    "barbeiro_nome": barbeiro.nome,
                    "servico_nome": servico.nome,
                    "inicio_em": ag.inicio_em.isoformat(timespec="minutes"),
                    "hora_inicio": ag.inicio_em.strftime("%H:%M"),
                }
            )
        return pendentes


async def executar_ciclo_lembretes(
    antecedencia_minutos: Optional[int] = None,
    barbearia_id: Optional[int] = None,
    dry_run: bool = False,
) -> dict:
    pendentes = listar_lembretes_pendentes(
        antecedencia_minutos=antecedencia_minutos,
        barbearia_id=barbearia_id,
    )
    if dry_run:
        return {
            "dry_run": True,
            "encontrados": len(pendentes),
            "enviados": 0,
            "erros": [],
            "itens": pendentes,
        }

    evo = EvolutionClient()
    enviados = 0
    erros: list[dict] = []

    for item in pendentes:
        ag_id = item["agendamento_id"]
        if not _adquirir_trava(ag_id):
            continue

        texto = _montar_texto_lembrete(item)
        instancia = item["instancia"]
        destino = item["destino"]

        # Marca envio do bot antes para o webhook não ativar pausa humana
        _marcar_envio_bot(instancia, destino)
        try:
            resp = await evo.enviar_texto(instancia, destino, texto)
            sent_id = resp.get("key", {}).get("id") if isinstance(resp, dict) else None
            if sent_id:
                _marcar_envio_bot(instancia, destino, sent_id)

            with SessionLocal() as db:
                ag = db.get(Agendamento, ag_id)
                if ag:
                    ag.lembrete_enviado = True
                    db.commit()

            enviados += 1
            print(f"[LEMBRETE] Enviado para {item['cliente_nome']} ({destino}) - {item['hora_inicio']}")
        except Exception as exc:
            msg_erro = str(exc)
            print(f"[LEMBRETE] Falha no agendamento #{ag_id} ({destino}): {msg_erro}")
            erros.append({"agendamento_id": ag_id, "destino": destino, "erro": msg_erro})

    return {
        "dry_run": False,
        "encontrados": len(pendentes),
        "enviados": enviados,
        "erros": erros,
    }


def iniciar_agendador_lembretes() -> None:
    global _scheduler
    if not LEMBRETES_ATIVOS:
        print("[LEMBRETE] Agendador desativado por LEMBRETES_ATIVOS=false.")
        return
    if _scheduler and _scheduler.running:
        return

    _scheduler = AsyncIOScheduler(timezone="America/Sao_Paulo")
    _scheduler.add_job(
        executar_ciclo_lembretes,
        trigger="interval",
        minutes=LEMBRETE_INTERVALO_MINUTOS,
        id="lembretes_whatsapp_2h",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
    _scheduler.start()
    print(
        f"[LEMBRETE] Agendador ativo: rodando a cada {LEMBRETE_INTERVALO_MINUTOS} min "
        f"(antecedência de {LEMBRETE_ANTECEDENCIA_MINUTOS} min)."
    )


def parar_agendador_lembretes() -> None:
    global _scheduler
    if _scheduler and _scheduler.running:
        _scheduler.shutdown(wait=False)
        _scheduler = None
        print("[LEMBRETE] Agendador encerrado.")
