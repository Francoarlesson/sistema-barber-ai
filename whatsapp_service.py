import asyncio
from weakref import WeakKeyDictionary
import os
import time
from typing import Any, Optional

import redis
from dotenv import load_dotenv

from agente_barber import processar_mensagem_agente
from database import SessionLocal
from evolution_client import EvolutionClient
from expediente_service import verificar_status_expediente
from meta_client import MetaCloudClient
from midia_service import (
    MAX_AUDIO_SEGUNDOS,
    MENSAGEM_AUDIO_ERRO,
    MENSAGEM_AUDIO_LONGO,
    MENSAGEM_IMAGEM_ERRO,
    MENSAGEM_MIDIA_NAO_SUPORTADA,
    analisar_imagem_base64,
    classificar_midia,
    desembrulhar_mensagem,
    transcrever_audio_base64,
)
from models import Barbearia
from whatsapp_provider import (
    baixar_midia_meta_base64,
    enviar_texto_provedor,
    extrair_config_provedor,
)

load_dotenv(".env")

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/1")
PAUSA_HUMANA_MINUTOS = int(os.getenv("PAUSA_HUMANA_MINUTOS", "30"))
DEBOUNCE_SEGUNDOS = int(os.getenv("DEBOUNCE_SEGUNDOS", "4"))
COOLDOWN_AVISO_MIDIA_SEGUNDOS = int(os.getenv("COOLDOWN_AVISO_MIDIA_SEGUNDOS", "15"))
AVISO_FORA_EXPEDIENTE_ATIVO = os.getenv("AVISO_FORA_EXPEDIENTE_ATIVO", "true").strip().lower() in {
    "1",
    "true",
    "sim",
    "yes",
    "on",
}
COOLDOWN_AVISO_FECHADO_HORAS = int(os.getenv("COOLDOWN_AVISO_FECHADO_HORAS", "6"))
DEDUP_WAMID_SEGUNDOS = int(os.getenv("DEDUP_WAMID_SEGUNDOS", "600"))
MAX_CONCORRENCIA_IA = int(os.getenv("MAX_CONCORRENCIA_IA", "12"))
_SEMAFOROS_IA: WeakKeyDictionary = WeakKeyDictionary()


def _obter_semaforo_ia() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    sem = _SEMAFOROS_IA.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(max(1, MAX_CONCORRENCIA_IA))
        _SEMAFOROS_IA[loop] = sem
    return sem

_MEM_BUFFER: dict[str, list[str]] = {}
_MEM_TOKEN: dict[str, str] = {}
_MEM_PAUSA: dict[str, float] = {}
_MEM_BOT_IDS: dict[str, float] = {}
_MEM_AVISO_MIDIA: dict[str, float] = {}
_MEM_AVISO_FECHADO: dict[str, float] = {}
_MEM_WAMIDS: dict[str, float] = {}


def _get_redis() -> Optional[redis.Redis]:
    from redis_client import get_redis

    return get_redis()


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


def _registrar_wamid_se_novo(wamid: Optional[str]) -> bool:
    """Retorna True se o wamid ainda não foi processado; False se for duplicado."""
    if not wamid:
        return True
    chave = f"barber:wamid:{wamid}"
    r = _get_redis()
    if r:
        return bool(r.set(chave, "1", nx=True, ex=DEDUP_WAMID_SEGUNDOS))
    agora = time.time()
    if _MEM_WAMIDS.get(chave, 0) > agora:
        return False
    _MEM_WAMIDS[chave] = agora + DEDUP_WAMID_SEGUNDOS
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
    barbearia_id: int,
    telefone: str,
    destino_envio: str,
    texto: str,
) -> None:
    try:
        with SessionLocal() as db:
            barbearia = db.get(Barbearia, barbearia_id)
            if not barbearia or not barbearia.ativa:
                return
            config = extrair_config_provedor(barbearia)

        if not config.is_meta and config.evolution_instance:
            _marcar_envio_bot(config.evolution_instance, telefone)

        res = await enviar_texto_provedor(config, destino_envio, texto)
        sent_id = res.get("message_id")
        if not config.is_meta and sent_id and config.evolution_instance:
            _marcar_envio_bot(config.evolution_instance, telefone, sent_id)
    except Exception as exc:
        print(f"[WHATSAPP] Falha ao enviar mensagem (barbearia={barbearia_id}, destino={destino_envio}): {exc}")


async def _marcar_lida_meta_silencioso(barbearia_id: int, wamid: str) -> None:
    try:
        with SessionLocal() as db:
            barbearia = db.get(Barbearia, barbearia_id)
            if not barbearia or not barbearia.ativa:
                return
            config = extrair_config_provedor(barbearia)
        if config.is_meta and config.meta_configurado:
            await MetaCloudClient().marcar_como_lida(
                config.meta_phone_number_id,  # type: ignore[arg-type]
                config.meta_access_token,  # type: ignore[arg-type]
                wamid,
            )
    except Exception:
        pass


def _enfileirar_e_agendar(
    barbearia_id: int,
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
            telefone=telefone,
            destino_envio=destino_envio,
            nome_contato=nome_contato,
            token_esperado=token,
        )
    )


async def _aguardar_e_responder(
    barbearia_id: int,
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
        async with _obter_semaforo_ia():
            resposta = await asyncio.to_thread(_executar_ia)
    except Exception as exc:
        print(f"[BARBER-IA] Erro ao responder {telefone}: {exc}")
        return

    if not resposta:
        return

    await _enviar_resposta_direta(barbearia_id, telefone, destino_envio, resposta)


async def _baixar_midia_base64(
    barbearia_id: int,
    provider: str,
    mimetype_padrao: str,
    instancia: Optional[str] = None,
    key: Optional[dict] = None,
    media_id: Optional[str] = None,
    base64_inline: Optional[str] = None,
) -> tuple[Optional[str], str]:
    mimetype = mimetype_padrao
    if base64_inline:
        return base64_inline, mimetype

    if provider == "meta":
        if not media_id:
            return None, mimetype
        with SessionLocal() as db:
            barbearia = db.get(Barbearia, barbearia_id)
            if not barbearia or not barbearia.ativa:
                return None, mimetype
            config = extrair_config_provedor(barbearia)
        return await baixar_midia_meta_base64(config, media_id)

    if not instancia or not key:
        return None, mimetype

    evo = EvolutionClient()
    midia = await evo.obter_base64_midia(instancia, key)
    base64_str = None
    if isinstance(midia, dict):
        base64_str = midia.get("base64") or (
            midia.get("data", {}).get("base64")
            if isinstance(midia.get("data"), dict)
            else None
        )
        mime_resp = midia.get("mimetype")
        if isinstance(mime_resp, str) and mime_resp.strip():
            mimetype = mime_resp.split(";")[0].strip().lower()
    return base64_str, mimetype


async def _processar_audio_em_segundo_plano(
    barbearia_id: int,
    provider: str,
    telefone: str,
    destino_envio: str,
    nome_contato: Optional[str],
    info_audio: dict,
    instancia: Optional[str] = None,
    key: Optional[dict] = None,
    media_id: Optional[str] = None,
    base64_inline: Optional[str] = None,
) -> None:
    duracao = int(info_audio.get("seconds") or 0)
    if duracao > MAX_AUDIO_SEGUNDOS:
        await _enviar_resposta_direta(barbearia_id, telefone, destino_envio, MENSAGEM_AUDIO_LONGO)
        return

    mimetype = str(info_audio.get("mimetype") or "audio/ogg")
    try:
        base64_str, mimetype = await _baixar_midia_base64(
            barbearia_id=barbearia_id,
            provider=provider,
            mimetype_padrao=mimetype,
            instancia=instancia,
            key=key,
            media_id=media_id,
            base64_inline=base64_inline,
        )
    except Exception as exc:
        print(f"[AUDIO] Falha ao baixar áudio ({provider}) de {telefone}: {exc}")
        await _enviar_resposta_direta(barbearia_id, telefone, destino_envio, MENSAGEM_AUDIO_ERRO)
        return

    if not base64_str:
        print(f"[AUDIO] Base64 vazio recebido para {telefone}")
        await _enviar_resposta_direta(barbearia_id, telefone, destino_envio, MENSAGEM_AUDIO_ERRO)
        return

    try:
        transcricao = await asyncio.to_thread(transcrever_audio_base64, base64_str, mimetype)
    except Exception as exc:
        print(f"[AUDIO] Erro ao transcrever áudio de {telefone} com Gemini: {exc}")
        await _enviar_resposta_direta(barbearia_id, telefone, destino_envio, MENSAGEM_AUDIO_ERRO)
        return

    if esta_pausado(barbearia_id, telefone):
        return

    if not transcricao:
        await _enviar_resposta_direta(barbearia_id, telefone, destino_envio, MENSAGEM_AUDIO_ERRO)
        return

    print(f"[AUDIO] Transcrito ({provider}) de {telefone}: {transcricao}")
    _enfileirar_e_agendar(
        barbearia_id=barbearia_id,
        telefone=telefone,
        destino_envio=destino_envio,
        nome_contato=nome_contato,
        texto=transcricao,
    )


async def _processar_imagem_em_segundo_plano(
    barbearia_id: int,
    provider: str,
    telefone: str,
    destino_envio: str,
    nome_contato: Optional[str],
    mimetype: str = "image/jpeg",
    caption: str = "",
    instancia: Optional[str] = None,
    key: Optional[dict] = None,
    media_id: Optional[str] = None,
    base64_inline: Optional[str] = None,
) -> None:
    try:
        base64_str, mimetype = await _baixar_midia_base64(
            barbearia_id=barbearia_id,
            provider=provider,
            mimetype_padrao=mimetype,
            instancia=instancia,
            key=key,
            media_id=media_id,
            base64_inline=base64_inline,
        )
    except Exception as exc:
        print(f"[IMAGEM] Falha ao baixar imagem ({provider}) de {telefone}: {exc}")
        await _enviar_resposta_direta(barbearia_id, telefone, destino_envio, MENSAGEM_IMAGEM_ERRO)
        return

    if not base64_str:
        await _enviar_resposta_direta(barbearia_id, telefone, destino_envio, MENSAGEM_IMAGEM_ERRO)
        return

    try:
        descricao = await asyncio.to_thread(analisar_imagem_base64, base64_str, mimetype, caption or None)
    except Exception as exc:
        print(f"[IMAGEM] Erro ao analisar imagem de {telefone} com Gemini: {exc}")
        await _enviar_resposta_direta(barbearia_id, telefone, destino_envio, MENSAGEM_IMAGEM_ERRO)
        return

    if esta_pausado(barbearia_id, telefone):
        return

    if not descricao and not caption:
        await _enviar_resposta_direta(barbearia_id, telefone, destino_envio, MENSAGEM_IMAGEM_ERRO)
        return

    partes = []
    if descricao:
        partes.append(f"[Imagem enviada pelo cliente: {descricao}]")
    if caption:
        partes.append(f"Legenda do cliente: {caption}")
    texto_final = "\n".join(partes)

    print(f"[IMAGEM] Analisada ({provider}) de {telefone}: {texto_final[:140]}")
    _enfileirar_e_agendar(
        barbearia_id=barbearia_id,
        telefone=telefone,
        destino_envio=destino_envio,
        nome_contato=nome_contato,
        texto=texto_final,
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
        if (getattr(barbearia, "whatsapp_provider", "evolution") or "evolution") != "evolution":
            return {"ignorado": True, "motivo": "barbearia configurada em outro provedor"}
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
            telefone=telefone,
            destino_envio=destino_envio,
            nome_contato=nome_contato,
            texto=texto,
        )
        return {"enfileirado": True, "provider": "evolution", "barbearia_id": barbearia_id, "telefone": telefone}

    info_midia = classificar_midia(message_obj)
    tipo_midia = info_midia.get("tipo")

    if tipo_midia == "audio":
        asyncio.create_task(
            _processar_audio_em_segundo_plano(
                barbearia_id=barbearia_id,
                provider="evolution",
                telefone=telefone,
                destino_envio=destino_envio,
                nome_contato=nome_contato,
                info_audio=info_midia,
                instancia=instancia,
                key=key,
                base64_inline=_extrair_base64_inline(data),
            )
        )
        return {"processando_audio": True, "provider": "evolution", "barbearia_id": barbearia_id, "telefone": telefone}

    if tipo_midia == "imagem":
        asyncio.create_task(
            _processar_imagem_em_segundo_plano(
                barbearia_id=barbearia_id,
                provider="evolution",
                telefone=telefone,
                destino_envio=destino_envio,
                nome_contato=nome_contato,
                mimetype=str(info_midia.get("mimetype") or "image/jpeg"),
                caption=str(info_midia.get("caption") or ""),
                instancia=instancia,
                key=key,
                base64_inline=_extrair_base64_inline(data),
            )
        )
        return {"processando_imagem": True, "provider": "evolution", "barbearia_id": barbearia_id, "telefone": telefone}

    if tipo_midia == "nao_suportada":
        if _pode_enviar_aviso_midia(barbearia_id, telefone):
            asyncio.create_task(
                _enviar_resposta_direta(
                    barbearia_id,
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


def _extrair_texto_interativo_meta(msg: dict[str, Any]) -> Optional[str]:
    tipo = msg.get("type")
    if tipo == "text":
        body = (msg.get("text") or {}).get("body")
        return str(body).strip() if body else None
    if tipo == "button":
        txt = (msg.get("button") or {}).get("text")
        return str(txt).strip() if txt else None
    if tipo == "interactive":
        inter = msg.get("interactive") or {}
        if isinstance(inter.get("button_reply"), dict):
            return str(inter["button_reply"].get("title") or "").strip() or None
        if isinstance(inter.get("list_reply"), dict):
            return str(inter["list_reply"].get("title") or "").strip() or None
    return None


async def processar_webhook_meta(payload: dict[str, Any]) -> dict:
    """Roteia eventos oficiais da Meta Cloud API para a barbearia dona do phone_number_id."""
    if payload.get("object") not in (None, "whatsapp_business_account"):
        return {"ignorado": True, "motivo": "objeto não é whatsapp_business_account"}

    processadas = 0
    ignoradas = 0
    detalhes: list[dict[str, Any]] = []

    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            mensagens = value.get("messages") or []
            if not mensagens:
                continue

            metadata = value.get("metadata") or {}
            phone_number_id = str(metadata.get("phone_number_id") or "").strip()
            if not phone_number_id:
                ignoradas += len(mensagens)
                continue

            with SessionLocal() as db:
                barbearia = (
                    db.query(Barbearia)
                    .filter(
                        Barbearia.meta_phone_number_id == phone_number_id,
                        Barbearia.whatsapp_provider == "meta",
                        Barbearia.ativa.is_(True),
                    )
                    .first()
                )
                if not barbearia:
                    ignoradas += len(mensagens)
                    detalhes.append({"ignorado": True, "motivo": f"phone_number_id {phone_number_id} não vinculado"})
                    continue
                barbearia_id = barbearia.id

            nomes_por_wa_id: dict[str, str] = {}
            for contato in value.get("contacts") or []:
                wa_id = str(contato.get("wa_id") or "").strip()
                nome = str((contato.get("profile") or {}).get("name") or "").strip()
                if wa_id and nome:
                    nomes_por_wa_id[wa_id] = nome

            for msg in mensagens:
                wamid = str(msg.get("id") or "").strip()
                if not _registrar_wamid_se_novo(wamid):
                    ignoradas += 1
                    detalhes.append({"ignorado": True, "motivo": "duplicada", "wamid": wamid})
                    continue

                telefone = str(msg.get("from") or "").strip()
                if not telefone:
                    ignoradas += 1
                    continue

                if esta_pausado(barbearia_id, telefone):
                    ignoradas += 1
                    detalhes.append({"ignorado": True, "motivo": "em atendimento humano", "telefone": telefone})
                    continue

                if wamid:
                    asyncio.create_task(_marcar_lida_meta_silencioso(barbearia_id, wamid))

                nome_contato = nomes_por_wa_id.get(telefone)
                msg_type = str(msg.get("type") or "").lower()

                texto = _extrair_texto_interativo_meta(msg)
                if texto:
                    _enfileirar_e_agendar(
                        barbearia_id=barbearia_id,
                        telefone=telefone,
                        destino_envio=telefone,
                        nome_contato=nome_contato,
                        texto=texto,
                    )
                    processadas += 1
                    detalhes.append({"enfileirado": True, "provider": "meta", "barbearia_id": barbearia_id, "telefone": telefone})
                    continue

                if msg_type == "audio":
                    audio_obj = msg.get("audio") or {}
                    media_id = str(audio_obj.get("id") or "").strip()
                    if media_id:
                        asyncio.create_task(
                            _processar_audio_em_segundo_plano(
                                barbearia_id=barbearia_id,
                                provider="meta",
                                telefone=telefone,
                                destino_envio=telefone,
                                nome_contato=nome_contato,
                                info_audio={
                                    "mimetype": audio_obj.get("mime_type") or "audio/ogg",
                                    "seconds": 0,
                                },
                                media_id=media_id,
                            )
                        )
                        processadas += 1
                        detalhes.append({"processando_audio": True, "provider": "meta", "barbearia_id": barbearia_id, "telefone": telefone})
                        continue

                if msg_type == "image":
                    img_obj = msg.get("image") or {}
                    media_id = str(img_obj.get("id") or "").strip()
                    if media_id:
                        asyncio.create_task(
                            _processar_imagem_em_segundo_plano(
                                barbearia_id=barbearia_id,
                                provider="meta",
                                telefone=telefone,
                                destino_envio=telefone,
                                nome_contato=nome_contato,
                                mimetype=str(img_obj.get("mime_type") or "image/jpeg"),
                                caption=str(img_obj.get("caption") or "").strip(),
                                media_id=media_id,
                            )
                        )
                        processadas += 1
                        detalhes.append({"processando_imagem": True, "provider": "meta", "barbearia_id": barbearia_id, "telefone": telefone})
                        continue

                if msg_type in {"reaction", "system", "unsupported", "order", "errors"}:
                    ignoradas += 1
                    continue

                if _pode_enviar_aviso_midia(barbearia_id, telefone):
                    asyncio.create_task(
                        _enviar_resposta_direta(
                            barbearia_id,
                            telefone,
                            telefone,
                            MENSAGEM_MIDIA_NAO_SUPORTADA,
                        )
                    )
                    processadas += 1
                    detalhes.append({"aviso_midia_enviado": True, "provider": "meta", "tipo": msg_type, "telefone": telefone})
                else:
                    ignoradas += 1

    return {
        "ok": True,
        "provider": "meta",
        "processadas": processadas,
        "ignoradas": ignoradas,
        "detalhes": detalhes,
    }
