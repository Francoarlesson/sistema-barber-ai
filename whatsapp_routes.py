import os
from typing import Any, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from agente_barber import limpar_historico, processar_mensagem_agente
from auth import exigir_perfis, get_usuario_atual
from database import get_db
from evolution_client import EvolutionClient, EvolutionError
from models import Barbearia, Usuario
from security_utils import validar_segredo_webhook_evolution
from whatsapp_service import processar_webhook_evolution, remover_pausa_humana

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


class SimularMensagemInput(BaseModel):
    telefone: str = "31999990001"
    nome_contato: Optional[str] = "Cliente Teste"
    mensagem: str
    barbearia_id: Optional[int] = None


class RetomarInput(BaseModel):
    telefone: str
    barbearia_id: Optional[int] = None


class PromptUpdateInput(BaseModel):
    prompt_sistema: Optional[str] = None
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


# ---------- Gestão da conexão WhatsApp ----------
@router.get("/whatsapp/status")
async def whatsapp_status(
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(exigir_perfis("superadmin", "dono")),
    db: Session = Depends(get_db),
):
    barbearia = _resolver_barbearia(db, usuario, barbearia_id)
    instancia = barbearia.evolution_instance or barbearia.slug
    evo = EvolutionClient()
    try:
        st = await evo.status_conexao(instancia)
    except Exception as exc:
        print(f"[WHATSAPP] Erro ao consultar status de {instancia}: {exc}")
        return {
            "instancia": instancia,
            "conectado": False,
            "estado": "erro_evolution",
            "erro": "Não foi possível consultar o status do WhatsApp no momento.",
            "prompt_sistema": barbearia.prompt_sistema or "",
        }
    return {
        "instancia": instancia,
        **st,
        "prompt_sistema": barbearia.prompt_sistema or "",
    }


@router.post("/whatsapp/conectar")
async def whatsapp_conectar(
    barbearia_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(exigir_perfis("superadmin", "dono")),
    db: Session = Depends(get_db),
):
    barbearia = _resolver_barbearia(db, usuario, barbearia_id)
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
            return {"instancia": instancia, "conectado": False, "qrcode_base64": qr_base64}

        await evo.configurar_webhook(instancia, webhook_url, webhook_secret=webhook_secret)
        if st["conectado"]:
            return {"instancia": instancia, "conectado": True, "qrcode_base64": None}

        qr_resp = await evo.obter_qrcode(instancia)
        return {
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
    instancia = barbearia.evolution_instance or barbearia.slug
    evo = EvolutionClient()
    try:
        await evo.desconectar(instancia)
        return {"ok": True, "instancia": instancia}
    except Exception as exc:
        print(f"[WHATSAPP] Erro ao desconectar {instancia}: {exc}")
        raise HTTPException(502, "Não foi possível desconectar a instância no momento.")


@router.post("/whatsapp/retomar")
def whatsapp_retomar(
    body: RetomarInput,
    usuario: Usuario = Depends(get_usuario_atual),
    db: Session = Depends(get_db),
):
    barbearia = _resolver_barbearia(db, usuario, body.barbearia_id)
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
