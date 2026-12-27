import hmac
import json
import os
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from agente_barber import limpar_historico, processar_mensagem_agente
from auth import exigir_perfis, get_usuario_atual
from database import get_db
from evolution_client import EvolutionClient, EvolutionError
from meta_client import MetaAPIError
from models import Barbearia, Usuario
from security_utils import (
    criptografar_segredo,
    validar_assinatura_meta,
    validar_segredo_webhook_evolution,
)
from whatsapp_provider import (
    consultar_status_provedor,
    extrair_config_provedor,
    mascarar_token,
)
from whatsapp_service import (
    ativar_pausa_humana,
    processar_webhook_evolution,
    processar_webhook_meta,
    remover_pausa_humana,
)

router = APIRouter(tags=["WhatsApp & Agente IA"])


def _resolver_barbearia(db: Session, usuario: Usuario, barbearia_id: Optional[int]) -> Barbearia:
    if usuario.perfil == "superadmin":
        if not barbearia_id:
            raise HTTPException(400, "Super Admin deve informar barbearia_id.")
        bid = barbearia_id
    else:
        bid = usuario.barbearia_id

    barbearia = db.get(Barbearia, bid)
    if not barbearia:
        raise HTTPException(404, "Barbearia não encontrada.")
    return barbearia


def _meta_webhook_publico() -> str:
    dominio = os.getenv("BARBER_DOMAIN", "").strip()
    if dominio and dominio != "localhost":
        return f"https://{dominio}/webhook/meta"
    return "/webhook/meta"


class SimularMensagemInput(BaseModel):
    telefone: str = "31999990001"
    nome_contato: Optional[str] = "Cliente Teste"
    mensagem: str
    barbearia_id: Optional[int] = None


class RetomarInput(BaseModel):
    telefone: str
    barbearia_id: Optional[int] = None


class PausarInput(BaseModel):
    telefone: str
    minutos: int = 30
    barbearia_id: Optional[int] = None


class PromptUpdateInput(BaseModel):
    prompt_sistema: Optional[str] = None
    barbearia_id: Optional[int] = None


class ProvedorUpdateInput(BaseModel):
    whatsapp_provider: Literal["evolution", "meta"] = "evolution"
    evolution_instance: Optional[str] = None
    meta_phone_number_id: Optional[str] = None
    meta_waba_id: Optional[str] = None
    meta_access_token: Optional[str] = None
    limpar_meta_token: bool = False
    meta_template_lembrete: Optional[str] = None
    meta_template_idioma: Optional[str] = "pt_BR"
    barbearia_id: Optional[int] = None


# ---------- Webhook interno da Evolution API ----------
@router.post("/webhook/whatsapp")
@router.post("/webhook/whatsapp/{evento_path:path}")
async def receber_webhook_whatsapp(
    payload: dict[str, Any],
    evento_path: str = "",
    x_webhook_secret: Optional[str] = Header(default=None, alias="X-Webhook-Secret"),
    token: Optional[str] = Query(default=None),
):
    if not validar_segredo_webhook_evolution(x_webhook_secret, token):
        raise HTTPException(status_code=401, detail="Webhook não autorizado.")
    return await processar_webhook_evolution(payload)


# ---------- Webhook oficial da Meta Cloud API (Multi-tenant) ----------
@router.get("/webhook/meta")
async def verificar_webhook_meta(
    hub_mode: Optional[str] = Query(default=None, alias="hub.mode"),
    hub_verify_token: Optional[str] = Query(default=None, alias="hub.verify_token"),
    hub_challenge: Optional[str] = Query(default=None, alias="hub.challenge"),
):
    token_esperado = os.getenv("META_WEBHOOK_VERIFY_TOKEN", "").strip()
    if (
        hub_mode == "subscribe"
        and token_esperado
        and hub_verify_token
        and hmac.compare_digest(hub_verify_token.strip(), token_esperado)
        and hub_challenge is not None
    ):
        return PlainTextResponse(content=hub_challenge, status_code=200)
    raise HTTPException(status_code=403, detail="Verificação do webhook Meta recusada.")


@router.post("/webhook/meta")
async def receber_webhook_meta(
    request: Request,
    x_hub_signature_256: Optional[str] = Header(default=None, alias="X-Hub-Signature-256"),
):
    corpo_bruto = await request.body()
    if not validar_assinatura_meta(corpo_bruto, x_hub_signature_256):
        raise HTTPException(status_code=401, detail="Assinatura Meta inválida.")

    try:
        payload = json.loads(corpo_bruto.decode("utf-8"))
    except Exception:
        raise HTTPException(status_code=400, detail="Payload JSON inválido.")

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Payload Meta inválido.")

    return await processar_webhook_meta(payload)


# ---------- Configuração de provedor por barbearia ----------
def _serializar_provedor(barbearia: Barbearia) -> dict[str, Any]:
    token_mascarado = None
    token_configurado = bool(barbearia.meta_access_token_enc)
    if token_configurado:
        try:
            cfg = extrair_config_provedor(barbearia, descriptografar_token=True)
            token_mascarado = mascarar_token(cfg.meta_access_token)
        except Exception:
            token_mascarado = "****"

    return {
        "barbearia_id": barbearia.id,
        "whatsapp_provider": barbearia.whatsapp_provider or "evolution",
        "evolution_instance": barbearia.evolution_instance or barbearia.slug,
        "meta_phone_number_id": barbearia.meta_phone_number_id or "",
        "meta_waba_id": barbearia.meta_waba_id or "",
        "meta_token_configurado": token_configurado,
        "meta_token_mascarado": token_mascarado,
        "meta_template_lembrete": barbearia.meta_template_lembrete or "",
        "meta_template_idioma": barbearia.meta_template_idioma or "pt_BR",
        "meta_webhook_url": _meta_webhook_publico(),
    }


@router.get("/whatsapp/provedor")
def obter_provedor_whatsapp(
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(exigir_perfis("superadmin", "dono")),
    db: Session = Depends(get_db),
):
    barbearia = _resolver_barbearia(db, usuario, barbearia_id)
    return _serializar_provedor(barbearia)


@router.put("/whatsapp/provedor")
def atualizar_provedor_whatsapp(
    body: ProvedorUpdateInput,
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(exigir_perfis("superadmin", "dono")),
    db: Session = Depends(get_db),
):
    barbearia = _resolver_barbearia(db, usuario, body.barbearia_id or barbearia_id)

    phone_id_limpo = (body.meta_phone_number_id or "").strip() or None
    if phone_id_limpo:
        conflito = (
            db.query(Barbearia)
            .filter(
                Barbearia.meta_phone_number_id == phone_id_limpo,
                Barbearia.id != barbearia.id,
            )
            .first()
        )
        if conflito:
            raise HTTPException(409, "Este Phone Number ID da Meta já está vinculado a outra barbearia.")

    if body.evolution_instance is not None:
        inst_limpa = body.evolution_instance.strip() or barbearia.slug
        conflito_evo = (
            db.query(Barbearia)
            .filter(
                Barbearia.evolution_instance == inst_limpa,
                Barbearia.id != barbearia.id,
            )
            .first()
        )
        if conflito_evo:
            raise HTTPException(409, "Esta instância Evolution já está vinculada a outra barbearia.")
        barbearia.evolution_instance = inst_limpa

    barbearia.whatsapp_provider = body.whatsapp_provider
    barbearia.meta_phone_number_id = phone_id_limpo
    barbearia.meta_waba_id = (body.meta_waba_id or "").strip() or None
    barbearia.meta_template_lembrete = (body.meta_template_lembrete or "").strip() or None
    barbearia.meta_template_idioma = (body.meta_template_idioma or "pt_BR").strip() or "pt_BR"

    if body.limpar_meta_token:
        barbearia.meta_access_token_enc = None
    elif body.meta_access_token and body.meta_access_token.strip():
        try:
            barbearia.meta_access_token_enc = criptografar_segredo(body.meta_access_token.strip())
        except RuntimeError as exc:
            print(f"[WHATSAPP] Erro ao criptografar token Meta: {exc}")
            raise HTTPException(500, "Chave de criptografia (ENCRYPTION_KEY) não configurada no servidor.")

    if barbearia.whatsapp_provider == "meta" and (
        not barbearia.meta_phone_number_id or not barbearia.meta_access_token_enc
    ):
        db.rollback()
        raise HTTPException(
            400,
            "Para ativar a Meta Cloud API, informe o Phone Number ID e o Access Token permanente.",
        )

    db.commit()
    db.refresh(barbearia)
    return _serializar_provedor(barbearia)


# ---------- Gestão da conexão WhatsApp ----------
@router.get("/whatsapp/status")
async def whatsapp_status(
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(exigir_perfis("superadmin", "dono")),
    db: Session = Depends(get_db),
):
    barbearia = _resolver_barbearia(db, usuario, barbearia_id)
    try:
        config = extrair_config_provedor(barbearia)
        st = await consultar_status_provedor(config)
        return {
            **st,
            "prompt_sistema": barbearia.prompt_sistema or "",
            "provedor_config": _serializar_provedor(barbearia),
        }
    except MetaAPIError as exc:
        print(f"[WHATSAPP] Erro Meta ao consultar status da barbearia {barbearia.id}: {exc}")
        return {
            "provider": "meta",
            "conectado": False,
            "estado": "erro_meta",
            "erro": "Token ou Phone Number ID inválido na Meta Cloud API.",
            "prompt_sistema": barbearia.prompt_sistema or "",
            "provedor_config": _serializar_provedor(barbearia),
        }
    except Exception as exc:
        print(f"[WHATSAPP] Erro ao consultar status da barbearia {barbearia.id}: {exc}")
        return {
            "provider": barbearia.whatsapp_provider or "evolution",
            "instancia": barbearia.evolution_instance or barbearia.slug,
            "conectado": False,
            "estado": "erro_provedor",
            "erro": "Não foi possível consultar o status do WhatsApp no momento.",
            "prompt_sistema": barbearia.prompt_sistema or "",
            "provedor_config": _serializar_provedor(barbearia),
        }


@router.post("/whatsapp/conectar")
async def whatsapp_conectar(
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(exigir_perfis("superadmin", "dono")),
    db: Session = Depends(get_db),
):
    barbearia = _resolver_barbearia(db, usuario, barbearia_id)

    if (barbearia.whatsapp_provider or "evolution") == "meta":
        try:
            config = extrair_config_provedor(barbearia)
            st = await consultar_status_provedor(config)
            if not st.get("conectado"):
                raise HTTPException(400, "Configure Phone Number ID e Token da Meta antes de testar a conexão.")
            return {**st, "qrcode_base64": None}
        except HTTPException:
            raise
        except MetaAPIError as exc:
            print(f"[WHATSAPP] Falha ao validar conexão Meta (barbearia={barbearia.id}): {exc}")
            raise HTTPException(502, "Não foi possível validar o número na Meta Cloud API. Confira o Token e o Phone Number ID.")
        except Exception as exc:
            print(f"[WHATSAPP] Erro inesperado na validação Meta: {exc}")
            raise HTTPException(502, "Erro ao validar conexão com a Meta Cloud API.")

    if not barbearia.evolution_instance:
        barbearia.evolution_instance = barbearia.slug
        db.commit()

    instancia = barbearia.evolution_instance
    webhook_url = os.getenv("BARBER_WEBHOOK_URL", "http://172.17.0.1:8001/webhook/whatsapp")
    webhook_secret = os.getenv("EVOLUTION_WEBHOOK_SECRET", "").strip() or None
    evo = EvolutionClient()

    try:
        st = await evo.status_conexao(instancia)
        if not st["existe"]:
            criado = await evo.criar_instancia(
                instancia,
                webhook_url=webhook_url,
                webhook_secret=webhook_secret,
            )
            qr_base64 = criado.get("qrcode", {}).get("base64")
            if not qr_base64:
                qr_resp = await evo.obter_qrcode(instancia)
                qr_base64 = qr_resp.get("base64")
            return {"provider": "evolution", "instancia": instancia, "conectado": False, "qrcode_base64": qr_base64}

        await evo.configurar_webhook(instancia, webhook_url, webhook_secret=webhook_secret)
        if st["conectado"]:
            return {"provider": "evolution", "instancia": instancia, "conectado": True, "qrcode_base64": None}

        qr_resp = await evo.obter_qrcode(instancia)
        return {
            "provider": "evolution",
            "instancia": instancia,
            "conectado": False,
            "qrcode_base64": qr_resp.get("base64"),
            "pairing_code": qr_resp.get("pairingCode"),
        }
    except EvolutionError as exc:
        print(f"[WHATSAPP] Erro Evolution ao conectar {instancia}: {exc}")
        raise HTTPException(502, "Falha de comunicação com o provedor WhatsApp.")
    except Exception as exc:
        print(f"[WHATSAPP] Erro inesperado ao conectar {instancia}: {exc}")
        raise HTTPException(502, "Não foi possível conectar ao provedor WhatsApp no momento.")


@router.delete("/whatsapp/desconectar")
async def whatsapp_desconectar(
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(exigir_perfis("superadmin", "dono")),
    db: Session = Depends(get_db),
):
    barbearia = _resolver_barbearia(db, usuario, barbearia_id)
    if (barbearia.whatsapp_provider or "evolution") == "meta":
        return {
            "ok": True,
            "provider": "meta",
            "mensagem": "Para desvincular a Meta Cloud API, limpe o token ou altere o provedor nas configurações.",
        }

    instancia = barbearia.evolution_instance or barbearia.slug
    evo = EvolutionClient()
    try:
        await evo.desconectar(instancia)
        return {"ok": True, "provider": "evolution", "instancia": instancia}
    except Exception as exc:
        print(f"[WHATSAPP] Erro ao desconectar {instancia}: {exc}")
        raise HTTPException(502, "Não foi possível desconectar a instância no momento.")


@router.post("/whatsapp/pausar")
def whatsapp_pausar(
    body: PausarInput,
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(get_usuario_atual),
    db: Session = Depends(get_db),
):
    barbearia = _resolver_barbearia(db, usuario, body.barbearia_id or barbearia_id)
    minutos = max(1, min(body.minutos, 1440))
    ativar_pausa_humana(barbearia.id, body.telefone, minutos=minutos)
    return {"ok": True, "telefone": body.telefone, "minutos": minutos}


@router.post("/whatsapp/retomar")
def whatsapp_retomar(
    body: RetomarInput,
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(get_usuario_atual),
    db: Session = Depends(get_db),
):
    barbearia = _resolver_barbearia(db, usuario, body.barbearia_id or barbearia_id)
    remover_pausa_humana(barbearia.id, body.telefone)
    return {"ok": True, "telefone": body.telefone}


@router.put("/whatsapp/prompt")
def atualizar_prompt(
    body: PromptUpdateInput,
    usuario: Usuario = Depends(exigir_perfis("superadmin", "dono")),
    db: Session = Depends(get_db),
):
    barbearia = _resolver_barbearia(db, usuario, body.barbearia_id)
    barbearia.prompt_sistema = (body.prompt_sistema or "").strip() or None
    db.commit()
    return {"ok": True, "prompt_sistema": barbearia.prompt_sistema or ""}


# ---------- Simulador do Agente IA (testa sem precisar do celular) ----------
@router.post("/agente/simular")
def simular_agente(
    body: SimularMensagemInput,
    usuario: Usuario = Depends(exigir_perfis("superadmin", "dono")),
    db: Session = Depends(get_db),
):
    barbearia = _resolver_barbearia(db, usuario, body.barbearia_id)
    try:
        resposta = processar_mensagem_agente(
            db=db,
            barbearia=barbearia,
            telefone=body.telefone,
            mensagem=body.mensagem,
            nome_contato=body.nome_contato,
        )
        return {"resposta": resposta}
    except Exception as exc:
        print(f"[SIMULADOR] Erro ao simular agente: {exc}")
        raise HTTPException(500, "Erro interno ao processar a simulação.")


@router.delete("/agente/simular")
def resetar_simulador(
    telefone: str = Query(default="31999990001"),
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(exigir_perfis("superadmin", "dono")),
    db: Session = Depends(get_db),
):
    barbearia = _resolver_barbearia(db, usuario, barbearia_id)
    limpar_historico(barbearia.id, telefone)
    return {"ok": True}
