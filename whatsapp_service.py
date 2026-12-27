import asyncio
import os
import time
from typing import Any, Optional

import redis
from dotenv import load_dotenv

from agente_barber import processar_mensagem_agente
from database import SessionLocal
from evolution_client import EvolutionClient
from expediente_service import verificar_status_expediente
from midia_service import (
    MAX_AUDIO_SEGUNDOS,
    MENSAGEM_AUDIO_ERRO,
    MENSAGEM_AUDIO_LONGO,
    MENSAGEM_MIDIA_NAO_SUPORTADA,
    classificar_midia,
    desembrulhar_mensagem,
    transcrever_audio_base64,
)
from models import Barbearia

load_dotenv(".env")

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/1")
PAUSA_HUMANA_MINUTOS = int(os.getenv("PAUSA_HUMANA_MINUTOS", "30"))
DEBOUNCE_SEGUNDOS = int(os.getenv("DEBOUNCE_SEGUNDOS", "4"))
COOLDOWN_AVISO_MIDIA_SEGUNDOS = int(os.getenv("COOLDOWN_AVISO_MIDIA_SEGUNDOS", "15"))
AVISO_FORA_EXPEDIENTE_ATIVO = os.getenv("AVISO_FORA_EXPEDIENTE_ATIVO", "true").strip().lower() in {"1", "true", "sim", "yes", "on"}
COOLDOWN_AVISO_FECHADO_HORAS = int(os.getenv("COOLDOWN_AVISO_FECHADO_HORAS", "6"))

_MEM_BUFFER: dict[str, list[str]] = {}
_MEM_TOKEN: dict[str, str] = {}
_MEM_PAUSA: dict[str, float] = {}
_MEM_BOT_IDS: dict[str, float] = {}
_MEM_AVISO_MIDIA: dict[str, float] = {}
_MEM_AVISO_FECHADO: dict[str, float] = {}


def _get_redis() -> Optional[redis.Redis]:
    try:
        r = redis.from_url(REDIS_URL, decode_responses=True, socket_connect_timeout=1.5)
        r.ping()
        return r
    except Exception:
        return None


def _chave_pausa(barbearia_id: int, telefone: str) -> str:
    return f"barber:pausa:{barbearia_id}:{telefone}"


def esta_pausado(barbearia_id: int, telefone: str) -> bool:
    chave = _chave_pausa(barbearia_id, telefone)
    r = _get_redis()
    if r:
        return bool(r.exists(chave))
    exp = _MEM_PAUSA.get(chave, 0)
    return exp > time.time()


def ativar_pausa_humana(barbearia_id: int, telefone: str, minutos: int = PAUSA_HUMANA_MINUTOS) -> None:
    chave = _chave_pausa(barbearia_id, telefone)
    r = _get_redis()
    if r:
        r.set(chave, "1", ex=minutos * 60)
    else:
        _MEM_PAUSA[chave] = time.time() + minutos * 60


def remover_pausa_humana(barbearia_id: int, telefone: str) -> None:
    chave = _chave_pausa(barbearia_id, telefone)
    r = _get_redis()
    if r:
        r.delete(chave)
    _MEM_PAUSA.pop(chave, None)


def _marcar_envio_bot(instancia: str, telefone: str, msg_id: Optional[str] = None) -> None:
    r = _get_redis()
    chave_env = f"barber:bot_sending:{instancia}:{telefone}"
    if r:
        r.set(chave_env, "1", ex=10)
        if msg_id:
            r.set(f"barber:bot_msg:{msg_id}", "1", ex=120)
    else:
        _MEM_BOT_IDS[chave_env] = time.time() + 10
        if msg_id:
            _MEM_BOT_IDS[msg_id] = time.time() + 120


def _foi_enviado_pelo_bot(instancia: str, telefone: str, msg_id: Optional[str]) -> bool:
    r = _get_redis()
    chave_env = f"barber:bot_sending:{instancia}:{telefone}"
    if r:
        if msg_id and r.exists(f"barber:bot_msg:{msg_id}"):
            return True
        return bool(r.exists(chave_env))
    agora = time.time()
    if msg_id and _MEM_BOT_IDS.get(msg_id, 0) > agora:
        return True
    return _MEM_BOT_IDS.get(chave_env, 0) > agora


def _pode_enviar_aviso_midia(
    barbearia_id: int,
    telefone: str,
    cooldown_seg: int = COOLDOWN_AVISO_MIDIA_SEGUNDOS,
) -> bool:
    chave = f"barber:aviso_midia:{barbearia_id}:{telefone}"
    r = _get_redis()
    if r:
        return bool(r.set(chave, "1", nx=True, ex=cooldown_seg))
    agora = time.time()
    if _MEM_AVISO_MIDIA.get(chave, 0) > agora:
        return False
    _MEM_AVISO_MIDIA[chave] = agora + cooldown_seg
    return True


def _pode_enviar_aviso_fechado(
    barbearia_id: int,
    telefone: str,
    cooldown_horas: int = COOLDOWN_AVISO_FECHADO_HORAS,
) -> bool:
    if not AVISO_FORA_EXPEDIENTE_ATIVO:
        return False
    cooldown_seg = max(60, cooldown_horas * 3600)
    chave = f"barber:aviso_fechado:{barbearia_id}:{telefone}"
    r = _get_redis()
    if r:
        return bool(r.set(chave, "1", nx=True, ex=cooldown_seg))
    agora = time.time()
    if _MEM_AVISO_FECHADO.get(chave, 0) > agora:
        return False
    _MEM_AVISO_FECHADO[chave] = agora + cooldown_seg
    return True


def _extrair_texto(message_obj: dict) -> Optional[str]:
    msg = desembrulhar_mensagem(message_obj)
    if not msg:
        return None
    if msg.get("conversation"):
        return str(msg["conversation"]).strip()
    ext = msg.get("extendedTextMessage")
    if isinstance(ext, dict) and ext.get("text"):
        return str(ext["text"]).strip()
    return None


def _extrair_base64_inline(data: dict) -> Optional[str]:
    if not isinstance(data, dict):
        return None
    if isinstance(data.get("base64"), str) and data["base64"].strip():
        return data["base64"].strip()
    msg = data.get("message")
    if isinstance(msg, dict) and isinstance(msg.get("base64"), str) and msg["base64"].strip():
        return msg["base64"].strip()
    return None


def _extrair_telefone(key: dict) -> tuple[Optional[str], Optional[str]]:
    remote_jid = str(key.get("remoteJid") or "")
    if not remote_jid or remote_jid.endswith("@g.us") or remote_jid == "status@broadcast":
        return None, None

    jid_para_tel = remote_jid
    if remote_jid.endswith("@lid") and key.get("remoteJidAlt"):
        jid_para_tel = str(key["remoteJidAlt"])

    telefone = jid_para_tel.split("@")[0].split(":")[0]
    destino_envio = telefone if telefone.isdigit() else remote_jid
    return telefone, destino_envio


async def _enviar_resposta_direta(
    instancia: str,
    telefone: str,
    destino_envio: str,
    texto: str,
) -> None:
    evo = EvolutionClient()
    _marcar_envio_bot(instancia, telefone)
    try:
        enviado = await evo.enviar_texto(instancia, destino_envio, texto)
        sent_id = enviado.get("key", {}).get("id") if isinstance(enviado, dict) else None
        if sent_id:
            _marcar_envio_bot(instancia, telefone, sent_id)
    except Exception as exc:
        print(f"[EVOLUTION] Falha ao enviar mensagem para {destino_envio}: {exc}")


def _enfileirar_e_agendar(
    barbearia_id: int,
    instancia: str,
    telefone: str,
    destino_envio: str,
    nome_contato: Optional[str],
    texto: str,
) -> None:
    token = f"{time.time_ns()}"
    chave_buf = f"barber:buf:{barbearia_id}:{telefone}"
    chave_tok = f"barber:tok:{barbearia_id}:{telefone}"

    r = _get_redis()
    if r:
        r.rpush(chave_buf, texto)
        r.expire(chave_buf, 60)
        r.set(chave_tok, token, ex=60)
    else:
        _MEM_BUFFER.setdefault(chave_buf, []).append(texto)
        _MEM_TOKEN[chave_tok] = token

    asyncio.create_task(
        _aguardar_e_responder(
            barbearia_id=barbearia_id,
            instancia=instancia,
            telefone=telefone,
            destino_envio=destino_envio,
            nome_contato=nome_contato,
            token_esperado=token,
        )
    )


async def _aguardar_e_responder(
    barbearia_id: int,
    instancia: str,
    telefone: str,
    destino_envio: str,
    nome_contato: Optional[str],
    token_esperado: str,
) -> None:
    await asyncio.sleep(DEBOUNCE_SEGUNDOS)

    chave_buf = f"barber:buf:{barbearia_id}:{telefone}"
    chave_tok = f"barber:tok:{barbearia_id}:{telefone}"
    r = _get_redis()

    if r:
        if r.get(chave_tok) != token_esperado:
            return
        itens = r.lrange(chave_buf, 0, -1)
        r.delete(chave_buf, chave_tok)
    else:
        if _MEM_TOKEN.get(chave_tok) != token_esperado:
            return
        itens = _MEM_BUFFER.pop(chave_buf, [])
        _MEM_TOKEN.pop(chave_tok, None)

    texto_combinado = "\n".join(i for i in itens if i).strip()
    if not texto_combinado or esta_pausado(barbearia_id, telefone):
        return

    def _executar_ia() -> str:
        with SessionLocal() as db:
            barbearia = db.get(Barbearia, barbearia_id)
            if not barbearia or not barbearia.ativa:
                return ""
            resposta_ia = processar_mensagem_agente(
                db=db,
                barbearia=barbearia,
                telefone=telefone,
                mensagem=texto_combinado,
                nome_contato=nome_contato,
            )
            if not resposta_ia:
                return ""
            aberta, aviso_fechado = verificar_status_expediente(db, barbearia)
            if not aberta and aviso_fechado and _pode_enviar_aviso_fechado(barbearia_id, telefone):
                return f"{aviso_fechado}\n\n{resposta_ia}"
            return resposta_ia

    try:
        resposta = await asyncio.to_thread(_executar_ia)
    except Exception as exc:
        print(f"[BARBER-IA] Erro ao responder {telefone}: {exc}")
        return

    if not resposta:
        return

    await _enviar_resposta_direta(instancia, telefone, destino_envio, resposta)


async def _processar_audio_em_segundo_plano(
    barbearia_id: int,
    instancia: str,
    telefone: str,
    destino_envio: str,
    nome_contato: Optional[str],
    key: dict,
    info_audio: dict,
    base64_inline: Optional[str] = None,
) -> None:
    duracao = int(info_audio.get("seconds") or 0)
    if duracao > MAX_AUDIO_SEGUNDOS:
        await _enviar_resposta_direta(instancia, telefone, destino_envio, MENSAGEM_AUDIO_LONGO)
        return

    mimetype = str(info_audio.get("mimetype") or "audio/ogg")
    base64_str = base64_inline

    if not base64_str:
        evo = EvolutionClient()
        try:
            midia = await evo.obter_base64_midia(instancia, key)
            if isinstance(midia, dict):
                base64_str = midia.get("base64") or (
                    midia.get("data", {}).get("base64")
                    if isinstance(midia.get("data"), dict)
                    else None
                )
                mime_resp = midia.get("mimetype")
                if isinstance(mime_resp, str) and mime_resp.strip():
                    mimetype = mime_resp.split(";")[0].strip().lower()
        except Exception as exc:
            print(f"[AUDIO] Falha ao baixar áudio de {telefone} na Evolution: {exc}")
            await _enviar_resposta_direta(instancia, telefone, destino_envio, MENSAGEM_AUDIO_ERRO)
            return

    if not base64_str:
        print(f"[AUDIO] Base64 vazio recebido para {telefone}")
        await _enviar_resposta_direta(instancia, telefone, destino_envio, MENSAGEM_AUDIO_ERRO)
        return

    try:
        transcricao = await asyncio.to_thread(transcrever_audio_base64, base64_str, mimetype)
    except Exception as exc:
        print(f"[AUDIO] Erro ao transcrever áudio de {telefone} com Gemini: {exc}")
        await _enviar_resposta_direta(instancia, telefone, destino_envio, MENSAGEM_AUDIO_ERRO)
        return

    if esta_pausado(barbearia_id, telefone):
        return

    if not transcricao:
        await _enviar_resposta_direta(instancia, telefone, destino_envio, MENSAGEM_AUDIO_ERRO)
        return

    print(f"[AUDIO] Transcrito de {telefone}: {transcricao}")
    _enfileirar_e_agendar(
        barbearia_id=barbearia_id,
        instancia=instancia,
        telefone=telefone,
        destino_envio=destino_envio,
        nome_contato=nome_contato,
        texto=transcricao,
    )


async def processar_webhook_evolution(payload: dict[str, Any]) -> dict:
    evento = str(payload.get("event") or "").lower().replace("_", ".")
    if evento and evento != "messages.upsert":
        return {"ignorado": True, "motivo": f"evento {evento}"}

    instancia = str(payload.get("instance") or "").strip()
    data = payload.get("data") or {}
    if isinstance(data, list):
        data = data[0] if data else {}

    key = data.get("key") or {}
    telefone, destino_envio = _extrair_telefone(key)
    if not instancia or not telefone or not destino_envio:
        return {"ignorado": True, "motivo": "grupo ou remetente inválido"}

    with SessionLocal() as db:
        barbearia = (
            db.query(Barbearia)
            .filter(Barbearia.evolution_instance == instancia, Barbearia.ativa.is_(True))
            .first()
        )
        if not barbearia:
            return {"ignorado": True, "motivo": f"instância {instancia} não vinculada"}
        barbearia_id = barbearia.id

    msg_id = key.get("id")
    if key.get("fromMe"):
        if not _foi_enviado_pelo_bot(instancia, telefone, msg_id):
            ativar_pausa_humana(barbearia_id, telefone)
            return {"pausa_humana_ativada": True, "telefone": telefone}
        return {"ignorado": True, "motivo": "eco do próprio bot"}

    if esta_pausado(barbearia_id, telefone):
        return {"ignorado": True, "motivo": "em atendimento humano"}

    message_obj = data.get("message") or {}
    nome_contato = data.get("pushName")
    texto = _extrair_texto(message_obj)

    if texto:
        _enfileirar_e_agendar(
            barbearia_id=barbearia_id,
            instancia=instancia,
            telefone=telefone,
            destino_envio=destino_envio,
            nome_contato=nome_contato,
            texto=texto,
        )
        return {"enfileirado": True, "barbearia_id": barbearia_id, "telefone": telefone}

    info_midia = classificar_midia(message_obj)
    tipo_midia = info_midia.get("tipo")

    if tipo_midia == "audio":
        asyncio.create_task(
            _processar_audio_em_segundo_plano(
                barbearia_id=barbearia_id,
                instancia=instancia,
                telefone=telefone,
                destino_envio=destino_envio,
                nome_contato=nome_contato,
                key=key,
                info_audio=info_midia,
                base64_inline=_extrair_base64_inline(data),
            )
        )
        return {"processando_audio": True, "barbearia_id": barbearia_id, "telefone": telefone}

    if tipo_midia == "nao_suportada":
        if _pode_enviar_aviso_midia(barbearia_id, telefone):
            asyncio.create_task(
                _enviar_resposta_direta(
                    instancia,
                    telefone,
                    destino_envio,
                    MENSAGEM_MIDIA_NAO_SUPORTADA,
                )
            )
            return {
                "aviso_midia_enviado": True,
                "tipo": info_midia.get("detalhe"),
                "telefone": telefone,
            }
        return {"ignorado": True, "motivo": "aviso de mídia em cooldown"}

    return {"ignorado": True, "motivo": "mensagem sem texto ou reação"}
