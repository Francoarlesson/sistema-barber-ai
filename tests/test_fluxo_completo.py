import asyncio
import hashlib
import hmac
import json
import os
from datetime import timedelta

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ.setdefault("ENCRYPTION_KEY", Fernet.generate_key().decode())
os.environ["META_APP_SECRET"] = "app_secret_e2e_teste"
os.environ["META_WEBHOOK_VERIFY_TOKEN"] = "verify_token_e2e_teste"
os.environ["EVOLUTION_WEBHOOK_SECRET"] = "evo_secret_e2e_teste"
os.environ["NOTIFICAR_WHATSAPP_TRANSBORDO"] = "false"

import agente_barber as ab
import lembretes_service as ls
import notificacoes_service as ns
import security_utils as su
import whatsapp_routes as wr
import whatsapp_service as ws
from auth import get_usuario_atual
from database import Base, get_db
from models import Agendamento, Barbearia, Barbeiro, Cliente, Servico, Usuario
from security_utils import criptografar_segredo


@pytest.fixture()
def ambiente(monkeypatch):
    """Cria banco SQLite isolado em memória com duas barbearias (Meta + Evolution)."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    # Isola Redis para testes determinísticos em memória
    monkeypatch.setattr(ws, "_get_redis", lambda: None)
    monkeypatch.setattr(ns, "_get_redis", lambda: None)
    monkeypatch.setattr(ls, "_get_redis", lambda: None)
    monkeypatch.setattr(su, "_get_redis", lambda: None)
    monkeypatch.setattr(ws, "SessionLocal", TestSession)
    monkeypatch.setattr(ls, "SessionLocal", TestSession)
    monkeypatch.setattr(ws, "DEBOUNCE_SEGUNDOS", 0.02)

    ws._MEM_BUFFER.clear()
    ws._MEM_TOKEN.clear()
    ws._MEM_PAUSA.clear()
    ws._MEM_BOT_IDS.clear()
    ws._MEM_AVISO_MIDIA.clear()
    ws._MEM_AVISO_FECHADO.clear()
    ws._MEM_WAMIDS.clear()
    ns._MEM_NOTIFS.clear()
    ns._MEM_LIDAS.clear()
    su._MEM_LOGIN_TENTATIVAS.clear()

    with TestSession() as db:
        b_meta = Barbearia(
            nome="Barbearia Oficial Meta",
            slug="barber-meta",
            telefone="31999991111",
            evolution_instance="barber-meta",
            whatsapp_provider="meta",
            meta_phone_number_id="PHONE_ID_META_01",
            meta_waba_id="WABA_01",
            meta_access_token_enc=criptografar_segredo("EAAG_TOKEN_META_01"),
            meta_template_lembrete="lembrete_horario_confirmado",
            meta_template_idioma="pt_BR",
            ativa=True,
        )
        b_evo = Barbearia(
            nome="Barbearia Evolution",
            slug="barber-evo",
            telefone="31999992222",
            evolution_instance="barber-evo",
            whatsapp_provider="evolution",
            ativa=True,
        )
        db.add_all([b_meta, b_evo])
        db.flush()

        for b in (b_meta, b_evo):
            db.add(Barbeiro(barbearia_id=b.id, nome="João Barbeiro", ativo=True))
            db.add(Servico(barbearia_id=b.id, nome="Corte Degradê", duracao_minutos=30, preco=45.0, ativo=True))

        db.commit()
        meta_id, evo_id = b_meta.id, b_evo.id

    app_teste = FastAPI()
    app_teste.include_router(wr.router)

    def _override_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    app_teste.dependency_overrides[get_db] = _override_db
    app_teste.dependency_overrides[get_usuario_atual] = lambda: Usuario(
        id=1,
        nome="Super Admin",
        email="admin@teste.com",
        senha_hash="x",
        perfil="superadmin",
        ativo=True,
    )

    return {
        "session": TestSession,
        "client": TestClient(app_teste),
        "meta_id": meta_id,
        "evo_id": evo_id,
    }


def _assinar_meta(payload: dict) -> tuple[bytes, dict]:
    raw = json.dumps(payload).encode("utf-8")
    sig = "sha256=" + hmac.new(b"app_secret_e2e_teste", raw, hashlib.sha256).hexdigest()
    return raw, {"X-Hub-Signature-256": sig, "Content-Type": "application/json"}


def test_seguranca_webhooks_e_provedor(ambiente):
    client = ambiente["client"]
    evo_id = ambiente["evo_id"]

    # Evolution sem segredo -> 401
    assert client.post("/webhook/whatsapp", json={"event": "connection.update"}).status_code == 401
    # Evolution com segredo -> 200
    r_evo = client.post(
        "/webhook/whatsapp",
        json={"event": "connection.update"},
        headers={"X-Webhook-Secret": "evo_secret_e2e_teste"},
    )
    assert r_evo.status_code == 200

    # Meta handshake inválido e válido
    assert client.get("/webhook/meta?hub.mode=subscribe&hub.verify_token=errado&hub.challenge=abc").status_code == 403
    r_get = client.get("/webhook/meta?hub.mode=subscribe&hub.verify_token=verify_token_e2e_teste&hub.challenge=XYZ987")
    assert r_get.status_code == 200 and r_get.text == "XYZ987"

    # Meta POST com assinatura inválida -> 401
    assert client.post("/webhook/meta", content=b"{}", headers={"X-Hub-Signature-256": "sha256=bad"}).status_code == 401

    # Conflito de phone_number_id já usado em outra barbearia -> 409
    r_dup = client.put(
        "/whatsapp/provedor",
        json={
            "barbearia_id": evo_id,
            "whatsapp_provider": "meta",
            "meta_phone_number_id": "PHONE_ID_META_01",
            "meta_access_token": "EAAG_OUTRO",
        },
    )
    assert r_dup.status_code == 409


def test_atendimento_texto_debounce_dedup_e_fora_expediente(ambiente, monkeypatch):
    enviados = []
    recebidos_ia = []

    async def fake_enviar(config, destino, texto, **kw):
        enviados.append({"provider": config.provider, "barbearia_id": config.barbearia_id, "destino": destino, "texto": texto})
        return {"provider": config.provider, "message_id": f"msg_{len(enviados)}"}

    def fake_ia(db, barbearia, telefone, mensagem, nome_contato=None):
        recebidos_ia.append({"barbearia_id": barbearia.id, "telefone": telefone, "mensagem": mensagem, "nome": nome_contato})
        return "Temos horário amanhã às 10:00!"

    monkeypatch.setattr(ws, "enviar_texto_provedor", fake_enviar)
    monkeypatch.setattr(ws, "processar_mensagem_agente", fake_ia)
    monkeypatch.setattr(ws, "verificar_status_expediente", lambda db, b: (False, "🕒 *Aviso:* Estamos fora do expediente."))

    async def fake_lida(bid, wid):
        return None

    monkeypatch.setattr(ws, "_marcar_lida_meta_silencioso", fake_lida)

    async def rodar():
        # Duas mensagens rápidas do mesmo cliente na Meta devem ser agrupadas no debounce
        p1 = {
            "object": "whatsapp_business_account",
            "entry": [{
                "changes": [{
                    "value": {
                        "metadata": {"phone_number_id": "PHONE_ID_META_01"},
                        "contacts": [{"wa_id": "5531988881111", "profile": {"name": "Pedro"}}],
                        "messages": [{"from": "5531988881111", "id": "wamid.TXT1", "type": "text", "text": {"body": "Oi"}}],
                    }
                }]
            }],
        }
        p2 = {
            "object": "whatsapp_business_account",
            "entry": [{
                "changes": [{
                    "value": {
                        "metadata": {"phone_number_id": "PHONE_ID_META_01"},
                        "contacts": [{"wa_id": "5531988881111", "profile": {"name": "Pedro"}}],
                        "messages": [{"from": "5531988881111", "id": "wamid.TXT2", "type": "text", "text": {"body": "Quero corte amanhã"}}],
                    }
                }]
            }],
        }
        r1 = await ws.processar_webhook_meta(p1)
        r1_dup = await ws.processar_webhook_meta(p1)  # duplicado
        r2 = await ws.processar_webhook_meta(p2)
        assert r1["processadas"] == 1
        assert r1_dup["ignoradas"] == 1
        assert r2["processadas"] == 1

        await asyncio.sleep(0.08)

        # Segunda rodada: cooldown do aviso fora do expediente não deve repetir o aviso
        p3 = {
            "object": "whatsapp_business_account",
            "entry": [{
                "changes": [{
                    "value": {
                        "metadata": {"phone_number_id": "PHONE_ID_META_01"},
                        "messages": [{"from": "5531988881111", "id": "wamid.TXT3", "type": "text", "text": {"body": "Pode marcar"}}],
                    }
                }]
            }],
        }
        await ws.processar_webhook_meta(p3)
        await asyncio.sleep(0.08)

    asyncio.run(rodar())

    assert len(recebidos_ia) == 2
    assert recebidos_ia[0]["mensagem"] == "Oi\nQuero corte amanhã"
    assert recebidos_ia[0]["barbearia_id"] == ambiente["meta_id"]
    assert len(enviados) == 2
    assert enviados[0]["provider"] == "meta"
    assert enviados[0]["texto"].startswith("🕒 *Aviso:* Estamos fora do expediente.")
    assert "fora do expediente" not in enviados[1]["texto"]


def test_audio_e_imagem_nos_dois_provedores(ambiente, monkeypatch):
    enviados = []
    recebidos_ia = []

    async def fake_enviar(config, destino, texto, **kw):
        enviados.append({"provider": config.provider, "destino": destino, "texto": texto})
        return {"provider": config.provider, "message_id": f"m_{len(enviados)}"}

    async def fake_baixar_meta(config, media_id, **kw):
        if media_id == "MEDIA_AUDIO_1":
            return "T2dnUw==", "audio/ogg"
        return "LzlqLzRB", "image/jpeg"

    class FakeEvoClient:
        async def obter_base64_midia(self, instancia, key):
            return {"base64": "LzlqLzRB", "mimetype": "image/jpeg"}

    monkeypatch.setattr(ws, "enviar_texto_provedor", fake_enviar)
    monkeypatch.setattr(ws, "baixar_midia_meta_base64", fake_baixar_meta)
    monkeypatch.setattr(ws, "EvolutionClient", FakeEvoClient)
    monkeypatch.setattr(ws, "transcrever_audio_base64", lambda b64, mime: "Quero agendar barba sexta às 16h")
    monkeypatch.setattr(ws, "analisar_imagem_base64", lambda b64, mime, leg=None: "Foto de referência de corte degradê baixo.")
    monkeypatch.setattr(ws, "verificar_status_expediente", lambda db, b: (True, None))
    monkeypatch.setattr(ws, "_marcar_lida_meta_silencioso", lambda bid, wid: asyncio.sleep(0))

    def fake_ia(db, barbearia, telefone, mensagem, nome_contato=None):
        recebidos_ia.append({"provider": barbearia.whatsapp_provider, "mensagem": mensagem})
        return "Perfeito, entendi!"

    monkeypatch.setattr(ws, "processar_mensagem_agente", fake_ia)

    async def rodar():
        # 1. Áudio via Meta
        p_audio_meta = {
            "object": "whatsapp_business_account",
            "entry": [{
                "changes": [{
                    "value": {
                        "metadata": {"phone_number_id": "PHONE_ID_META_01"},
                        "messages": [{"from": "5531977771111", "id": "wamid.AUD1", "type": "audio", "audio": {"id": "MEDIA_AUDIO_1", "mime_type": "audio/ogg"}}],
                    }
                }]
            }],
        }
        await ws.processar_webhook_meta(p_audio_meta)

        # 2. Imagem com legenda via Meta
        p_img_meta = {
            "object": "whatsapp_business_account",
            "entry": [{
                "changes": [{
                    "value": {
                        "metadata": {"phone_number_id": "PHONE_ID_META_01"},
                        "messages": [{"from": "5531977772222", "id": "wamid.IMG1", "type": "image", "image": {"id": "MEDIA_IMG_1", "mime_type": "image/jpeg", "caption": "Fazem esse corte?"}}],
                    }
                }]
            }],
        }
        await ws.processar_webhook_meta(p_img_meta)

        # 3. Imagem via Evolution
        p_img_evo = {
            "event": "messages.upsert",
            "instance": "barber-evo",
            "data": {
                "key": {"remoteJid": "5531977773333@s.whatsapp.net", "id": "EVO_IMG_1", "fromMe": False},
                "pushName": "Marcos",
                "message": {"imageMessage": {"mimetype": "image/jpeg", "caption": "Modelo de barba"}},
            },
        }
        await ws.processar_webhook_evolution(p_img_evo)

        # 4. Áudio longo (>120s) via Evolution deve avisar direto sem chamar IA
        p_audio_longo = {
            "event": "messages.upsert",
            "instance": "barber-evo",
            "data": {
                "key": {"remoteJid": "5531977774444@s.whatsapp.net", "id": "EVO_AUD_LONG", "fromMe": False},
                "message": {"audioMessage": {"mimetype": "audio/ogg", "seconds": 180}},
            },
        }
        await ws.processar_webhook_evolution(p_audio_longo)

        # 5. Mídia não suportada (vídeo) na Meta
        p_video_meta = {
            "object": "whatsapp_business_account",
            "entry": [{
                "changes": [{
                    "value": {
                        "metadata": {"phone_number_id": "PHONE_ID_META_01"},
                        "messages": [{"from": "5531977775555", "id": "wamid.VID1", "type": "video", "video": {"id": "V1"}}],
                    }
                }]
            }],
        }
        await ws.processar_webhook_meta(p_video_meta)

        await asyncio.sleep(0.1)

    asyncio.run(rodar())

    msgs_ia = [r["mensagem"] for r in recebidos_ia]
    assert "Quero agendar barba sexta às 16h" in msgs_ia
    assert any("Foto de referência de corte degradê baixo." in m and "Fazem esse corte?" in m for m in msgs_ia)
    assert any("Modelo de barba" in m for m in msgs_ia)
    assert any("pouquinho longo" in e["texto"] for e in enviados)
    assert any("apenas por *texto*, *áudio* ou *imagem*" in e["texto"] for e in enviados)


def test_transferencia_humano_e_retomada(ambiente):
    TestSession = ambiente["session"]
    client = ambiente["client"]
    meta_id = ambiente["meta_id"]
    tel = "5531966661111"

    with TestSession() as db:
        barb = db.get(Barbearia, meta_id)
        tools = ab._criar_ferramentas(db, meta_id, tel, barbearia=barb, telefone_whatsapp=tel, nome_contato="Rafael")
        fn_humano = [t for t in tools if t.__name__ == "solicitar_atendimento_humano"][0]
        res = fn_humano(motivo="Reclamação de atendimento", resumo="Cliente pediu para falar com o gerente.")
        assert res["ok"] is True and res["pausa_ativada"] is True

    # Enquanto pausado, webhook Meta ignora
    payload = {
        "object": "whatsapp_business_account",
        "entry": [{
            "changes": [{
                "value": {
                    "metadata": {"phone_number_id": "PHONE_ID_META_01"},
                    "messages": [{"from": tel, "id": "wamid.HOLD1", "type": "text", "text": {"body": "Alô?"}}],
                }
            }]
        }],
    }
    raw, headers = _assinar_meta(payload)
    r_hold = client.post("/webhook/meta", content=raw, headers=headers)
    assert r_hold.status_code == 200 and r_hold.json()["processadas"] == 0 and r_hold.json()["ignoradas"] == 1

    # Notificação registrada para o painel
    notifs = ns.listar_notificacoes_nao_lidas(meta_id, usuario_id=1)
    assert any(n["tipo"] == "atendimento_humano" and n["cliente_nome"] == "Rafael" for n in notifs["itens"])

    # Retoma IA via API
    r_ret = client.post(f"/whatsapp/retomar?barbearia_id={meta_id}", json={"telefone": tel})
    assert r_ret.status_code == 200
    assert ws.esta_pausado(meta_id, tel) is False


def test_lembretes_multi_provedor_template_e_texto(ambiente, monkeypatch):
    TestSession = ambiente["session"]
    envios_template = []
    envios_texto = []

    async def fake_tpl(config, destino, template_name, body_params=None, **kw):
        envios_template.append({"barbearia_id": config.barbearia_id, "destino": destino, "template": template_name, "params": body_params})
        return {"provider": "meta", "message_id": "wamid.TPL1"}

    async def fake_txt(config, destino, texto, **kw):
        envios_texto.append({"barbearia_id": config.barbearia_id, "destino": destino, "texto": texto})
        return {"provider": "evolution", "message_id": "EVO_TXT1"}

    monkeypatch.setattr(ls, "enviar_template_provedor", fake_tpl)
    monkeypatch.setattr(ls, "enviar_texto_provedor", fake_txt)

    inicio = ls.agora_local() + timedelta(minutes=45)
    fim = inicio + timedelta(minutes=30)

    with TestSession() as db:
        for bid, tel_cli in ((ambiente["meta_id"], "31988880001"), (ambiente["evo_id"], "31988880002")):
            barbeiro = db.query(Barbeiro).filter_by(barbearia_id=bid).first()
            servico = db.query(Servico).filter_by(barbearia_id=bid).first()
            cli = Cliente(barbearia_id=bid, nome="Cliente Lembrete", telefone=tel_cli)
            db.add(cli)
            db.flush()
            db.add(
                Agendamento(
                    barbearia_id=bid,
                    barbeiro_id=barbeiro.id,
                    cliente_id=cli.id,
                    servico_id=servico.id,
                    inicio_em=inicio,
                    fim_em=fim,
                    status="confirmado",
                    preco_cobrado=45.0,
                    lembrete_enviado=False,
                )
            )
        db.commit()

    res = asyncio.run(ls.executar_ciclo_lembretes(antecedencia_minutos=120))
    assert res["encontrados"] == 2
    assert res["enviados"] == 2
    assert res["erros"] == []
    assert len(envios_template) == 1 and envios_template[0]["template"] == "lembrete_horario_confirmado"
    assert len(envios_texto) == 1 and "Cliente Lembrete" in envios_texto[0]["texto"]
