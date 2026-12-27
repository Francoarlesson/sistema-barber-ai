import base64
from dataclasses import dataclass
from typing import Any, Optional

import httpx

from evolution_client import EVOLUTION_API_KEY, EVOLUTION_API_URL, EvolutionClient
from formatacao_whatsapp import limpar_formatacao_whatsapp
from meta_client import MetaAPIError, MetaCloudClient
from models import Barbearia
from security_utils import descriptografar_segredo

PROVEDORES_VALIDOS = {"evolution", "meta"}


@dataclass
class ProviderConfig:
    barbearia_id: int
    provider: str  # "evolution" | "meta"
    evolution_instance: Optional[str] = None
    meta_phone_number_id: Optional[str] = None
    meta_waba_id: Optional[str] = None
    meta_access_token: Optional[str] = None
    meta_template_lembrete: Optional[str] = None
    meta_template_idioma: str = "pt_BR"

    @property
    def is_meta(self) -> bool:
        return self.provider == "meta"

    @property
    def meta_configurado(self) -> bool:
        return bool(self.meta_phone_number_id and self.meta_access_token)


def mascarar_token(token: Optional[str]) -> Optional[str]:
    if not token:
        return None
    limpo = token.strip()
    if len(limpo) <= 10:
        return "*" * len(limpo)
    return f"{limpo[:4]}...{limpo[-4:]}"


def extrair_config_provedor(barbearia: Barbearia, descriptografar_token: bool = True) -> ProviderConfig:
    provider = (getattr(barbearia, "whatsapp_provider", None) or "evolution").strip().lower()
    if provider not in PROVEDORES_VALIDOS:
        provider = "evolution"

    token_plano: Optional[str] = None
    token_enc = getattr(barbearia, "meta_access_token_enc", None)
    if descriptografar_token and token_enc:
        token_plano = descriptografar_segredo(token_enc)

    return ProviderConfig(
        barbearia_id=barbearia.id,
        provider=provider,
        evolution_instance=barbearia.evolution_instance or barbearia.slug,
        meta_phone_number_id=getattr(barbearia, "meta_phone_number_id", None),
        meta_waba_id=getattr(barbearia, "meta_waba_id", None),
        meta_access_token=token_plano,
        meta_template_lembrete=getattr(barbearia, "meta_template_lembrete", None),
        meta_template_idioma=getattr(barbearia, "meta_template_idioma", None) or "pt_BR",
    )


async def enviar_texto_provedor(
    config: ProviderConfig,
    destino: str,
    texto: str,
    meta_client: Optional[MetaCloudClient] = None,
    evo_client: Optional[EvolutionClient] = None,
) -> dict[str, Any]:
    if config.is_meta:
        if not config.meta_configurado:
            raise MetaAPIError("Meta Cloud API não configurada para esta barbearia (Phone Number ID ou Token ausente).")
        client = meta_client or MetaCloudClient()
        resp = await client.enviar_texto(
            phone_number_id=config.meta_phone_number_id,  # type: ignore[arg-type]
            access_token=config.meta_access_token,  # type: ignore[arg-type]
            destino=destino,
            texto=texto,
        )
        msg_id = None
        msgs = resp.get("messages")
        if isinstance(msgs, list) and msgs and isinstance(msgs[0], dict):
            msg_id = msgs[0].get("id")
        return {"provider": "meta", "message_id": msg_id, "raw": resp}

    instancia = config.evolution_instance
    if not instancia:
        raise RuntimeError("Instância Evolution não configurada para esta barbearia.")
    evo = evo_client or EvolutionClient()
    resp = await evo.enviar_texto(instancia, destino, texto)
    msg_id = resp.get("key", {}).get("id") if isinstance(resp, dict) else None
    return {"provider": "evolution", "message_id": msg_id, "raw": resp}


def enviar_texto_provedor_sync(
    config: ProviderConfig,
    destino: str,
    texto: str,
    meta_client: Optional[MetaCloudClient] = None,
) -> dict[str, Any]:
    if config.is_meta:
        if not config.meta_configurado:
            raise MetaAPIError("Meta Cloud API não configurada para esta barbearia.")
        client = meta_client or MetaCloudClient()
        resp = client.enviar_texto_sync(
            phone_number_id=config.meta_phone_number_id,  # type: ignore[arg-type]
            access_token=config.meta_access_token,  # type: ignore[arg-type]
            destino=destino,
            texto=texto,
        )
        msg_id = None
        msgs = resp.get("messages")
        if isinstance(msgs, list) and msgs and isinstance(msgs[0], dict):
            msg_id = msgs[0].get("id")
        return {"provider": "meta", "message_id": msg_id, "raw": resp}

    instancia = config.evolution_instance
    if not instancia:
        raise RuntimeError("Instância Evolution não configurada para esta barbearia.")
    texto_limpo = limpar_formatacao_whatsapp(texto)
    url = f"{EVOLUTION_API_URL}/message/sendText/{instancia}"
    headers = {
        "apikey": EVOLUTION_API_KEY,
        "Content-Type": "application/json",
    }
    with httpx.Client(timeout=15.0) as client:
        resp = client.post(url, headers=headers, json={"number": destino, "text": texto_limpo})
        resp.raise_for_status()
        data = resp.json() if resp.content else {}
    msg_id = data.get("key", {}).get("id") if isinstance(data, dict) else None
    return {"provider": "evolution", "message_id": msg_id, "raw": data}


async def enviar_template_provedor(
    config: ProviderConfig,
    destino: str,
    template_name: str,
    body_params: Optional[list[str]] = None,
    language_code: Optional[str] = None,
    meta_client: Optional[MetaCloudClient] = None,
) -> dict[str, Any]:
    if not config.is_meta or not config.meta_configurado:
        raise MetaAPIError("Envio de template exige barbearia configurada com provedor Meta.")
    client = meta_client or MetaCloudClient()
    resp = await client.enviar_template(
        phone_number_id=config.meta_phone_number_id,  # type: ignore[arg-type]
        access_token=config.meta_access_token,  # type: ignore[arg-type]
        destino=destino,
        template_name=template_name,
        language_code=language_code or config.meta_template_idioma or "pt_BR",
        body_params=body_params,
    )
    msg_id = None
    msgs = resp.get("messages")
    if isinstance(msgs, list) and msgs and isinstance(msgs[0], dict):
        msg_id = msgs[0].get("id")
    return {"provider": "meta", "message_id": msg_id, "raw": resp}


async def baixar_midia_meta_base64(
    config: ProviderConfig,
    media_id: str,
    meta_client: Optional[MetaCloudClient] = None,
) -> tuple[str, str]:
    if not config.meta_access_token:
        raise MetaAPIError("Token da Meta ausente para download de mídia.")
    client = meta_client or MetaCloudClient()
    conteudo, mime_type = await client.baixar_midia(media_id, config.meta_access_token)
    return base64.b64encode(conteudo).decode("ascii"), mime_type


async def consultar_status_provedor(
    config: ProviderConfig,
    meta_client: Optional[MetaCloudClient] = None,
    evo_client: Optional[EvolutionClient] = None,
) -> dict[str, Any]:
    if config.is_meta:
        if not config.meta_configurado:
            return {
                "provider": "meta",
                "conectado": False,
                "estado": "nao_configurado",
                "meta_phone_number_id": config.meta_phone_number_id,
                "meta_waba_id": config.meta_waba_id,
                "meta_token_configurado": bool(config.meta_access_token),
            }
        client = meta_client or MetaCloudClient()
        info = await client.verificar_conexao(
            config.meta_phone_number_id,  # type: ignore[arg-type]
            config.meta_access_token,  # type: ignore[arg-type]
        )
        return {
            "provider": "meta",
            "conectado": True,
            "estado": "conectado_meta",
            "meta_phone_number_id": config.meta_phone_number_id,
            "meta_waba_id": config.meta_waba_id,
            "meta_token_configurado": True,
            "display_phone_number": info.get("display_phone_number"),
            "verified_name": info.get("verified_name"),
            "quality_rating": info.get("quality_rating"),
        }

    evo = evo_client or EvolutionClient()
    st = await evo.status_conexao(config.evolution_instance or "")
    return {
        "provider": "evolution",
        "instancia": config.evolution_instance,
        **st,
    }
