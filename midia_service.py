import base64
import os
from typing import Any, Optional

from dotenv import load_dotenv
from google.genai import types

from gemini_resiliente import chamar_generate_content_resiliente

load_dotenv(".env")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_AUDIO_MODEL = os.getenv("GEMINI_AUDIO_MODEL") or os.getenv("GEMINI_MODEL", "gemini-2.5-flash-lite")
GEMINI_VISION_MODEL = os.getenv("GEMINI_VISION_MODEL") or os.getenv("GEMINI_MODEL", "gemini-2.5-flash-lite")
MAX_AUDIO_SEGUNDOS = int(os.getenv("MAX_AUDIO_SEGUNDOS", "120"))
MAX_AUDIO_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_IMAGEM_BYTES = 8 * 1024 * 1024  # 8 MB

MENSAGEM_MIDIA_NAO_SUPORTADA = (
    "Recebi sua mídia, mas por aqui eu consigo atender apenas por *texto*, *áudio* ou *imagem*. 😊\n\n"
    "Pode me escrever, mandar um áudio rapidinho ou uma foto de referência dizendo como posso te ajudar?"
)

MENSAGEM_AUDIO_LONGO = (
    "Esse áudio ficou um pouquinho longo para eu processar por aqui. 😅\n\n"
    "Pode resumir em um áudio mais curtinho (até 2 minutos) ou mandar por texto?"
)

MENSAGEM_AUDIO_ERRO = (
    "Não consegui entender muito bem esse áudio. 😅\n\n"
    "Pode tentar mandar novamente ou escrever por texto como posso te ajudar?"
)

MENSAGEM_IMAGEM_ERRO = (
    "Não consegui abrir essa imagem por aqui. 😅\n\n"
    "Pode tentar enviar novamente ou me contar por texto o que precisa?"
)

_CHAVES_MIDIA_NAO_SUPORTADA = {
    "videoMessage": "video",
    "ptvMessage": "video",
    "stickerMessage": "figurinha",
    "documentMessage": "documento",
    "locationMessage": "localizacao",
    "liveLocationMessage": "localizacao",
    "contactMessage": "contato",
    "contactsArrayMessage": "contato",
}


def desembrulhar_mensagem(message_obj: Any) -> dict:
    """Remove envelopes comuns do WhatsApp (temporárias, viewOnce, etc.)."""
    atual = message_obj if isinstance(message_obj, dict) else {}
    for _ in range(4):
        proximo = None
        for wrapper in (
            "ephemeralMessage",
            "viewOnceMessage",
            "viewOnceMessageV2",
            "viewOnceMessageV2Extension",
            "documentWithCaptionMessage",
        ):
            bloco = atual.get(wrapper)
            if isinstance(bloco, dict) and isinstance(bloco.get("message"), dict):
                proximo = bloco["message"]
                break
        if not proximo:
            break
        atual = proximo
    return atual


def classificar_midia(message_obj: Any) -> dict:
    """
    Classifica mensagens Evolution que não são texto puro em:
      - {"tipo": "audio", "mimetype": ..., "seconds": ...}
      - {"tipo": "imagem", "mimetype": ..., "caption": ...}
      - {"tipo": "nao_suportada", "detalhe": "video|figurinha|documento|..."}
      - {"tipo": "ignorar"}  (reações, protocolMessage, etc.)
    """
    msg = desembrulhar_mensagem(message_obj)
    if not msg:
        return {"tipo": "ignorar"}

    audio = msg.get("audioMessage")
    if isinstance(audio, dict):
        mimetype = str(audio.get("mimetype") or "audio/ogg").split(";")[0].strip().lower()
        seconds = audio.get("seconds")
        try:
            seconds_int = int(seconds) if seconds is not None else 0
        except (TypeError, ValueError):
            seconds_int = 0
        return {
            "tipo": "audio",
            "mimetype": mimetype or "audio/ogg",
            "seconds": seconds_int,
        }

    imagem = msg.get("imageMessage")
    if isinstance(imagem, dict):
        mimetype = str(imagem.get("mimetype") or "image/jpeg").split(";")[0].strip().lower()
        caption = str(imagem.get("caption") or "").strip()
        return {
            "tipo": "imagem",
            "mimetype": mimetype or "image/jpeg",
            "caption": caption,
        }

    for chave, detalhe in _CHAVES_MIDIA_NAO_SUPORTADA.items():
        if isinstance(msg.get(chave), dict):
            return {"tipo": "nao_suportada", "detalhe": detalhe}

    return {"tipo": "ignorar"}


def _decodificar_base64(base64_str: str) -> bytes:
    conteudo_b64 = base64_str.strip()
    if "," in conteudo_b64 and conteudo_b64.lower().startswith("data:"):
        conteudo_b64 = conteudo_b64.split(",", 1)[1]
    return base64.b64decode(conteudo_b64)


def transcrever_audio_base64(base64_str: str, mime_type: str = "audio/ogg") -> Optional[str]:
    if not base64_str or not GEMINI_API_KEY:
        return None

    audio_bytes = _decodificar_base64(base64_str)
    if not audio_bytes or len(audio_bytes) > MAX_AUDIO_BYTES:
        return None

    mime_limpo = (mime_type or "audio/ogg").split(";")[0].strip().lower() or "audio/ogg"
    resp = chamar_generate_content_resiliente(
        api_key=GEMINI_API_KEY,
        modelo_principal=GEMINI_AUDIO_MODEL,
        contexto="AUDIO",
        contents=[
            types.Part.from_bytes(data=audio_bytes, mime_type=mime_limpo),
            (
                "Transcreva exatamente o que o cliente falou neste áudio em português do Brasil. "
                "Retorne apenas o texto transcrito, sem aspas, sem explicações e sem inventar palavras. "
                "Se não houver fala compreensível, retorne apenas vazio."
            ),
        ],
    )

    texto = (getattr(resp, "text", None) or "").strip()
    return texto or None


def analisar_imagem_base64(
    base64_str: str,
    mime_type: str = "image/jpeg",
    legenda: Optional[str] = None,
) -> Optional[str]:
    if not base64_str or not GEMINI_API_KEY:
        return None

    img_bytes = _decodificar_base64(base64_str)
    if not img_bytes or len(img_bytes) > MAX_IMAGEM_BYTES:
        return None

    mime_limpo = (mime_type or "image/jpeg").split(";")[0].strip().lower() or "image/jpeg"
    contexto_legenda = f"\nLegenda enviada pelo cliente junto com a foto: {legenda.strip()}" if legenda else ""

    resp = chamar_generate_content_resiliente(
        api_key=GEMINI_API_KEY,
        modelo_principal=GEMINI_VISION_MODEL,
        contexto="IMAGEM",
        contents=[
            types.Part.from_bytes(data=img_bytes, mime_type=mime_limpo),
            (
                "Você está analisando uma imagem enviada por um cliente no WhatsApp de uma barbearia. "
                "Descreva de forma objetiva e curta em português do Brasil o que aparece na imagem "
                "(por exemplo: referência de corte de cabelo/barba, print de conversa/horário, comprovante ou dúvida). "
                "Não invente informações que não estejam visíveis e responda em no máximo 3 frases curtas."
                f"{contexto_legenda}"
            ),
        ],
    )

    texto = (getattr(resp, "text", None) or "").strip()
    return texto or None
