import json
import os
from datetime import date, datetime
from typing import Optional

import redis
from dotenv import load_dotenv
from google import genai
from google.genai import types
from sqlalchemy.orm import Session

import agenda_service
from gemini_resiliente import ErroGeminiIndisponivel, criar_client_gemini, executar_com_retry_e_fallback
from notificacoes_service import (
    notificar_cancelamento_por_agendamento,
    notificar_transferencia_humano,
)
from agenda_service import ErroAgenda, agora_local, normalizar_telefone
from models import Agendamento, Barbearia, Barbeiro, Cliente, Servico

load_dotenv()

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/1")

DIAS_SEMANA_PT = [
    "segunda-feira",
    "terça-feira",
    "quarta-feira",
    "quinta-feira",
    "sexta-feira",
    "sábado",
    "domingo",
]

NOMES_GENERICOS = {
    "cliente",
    "cliente teste",
    "teste",
    "usuario",
    "usuário",
    "desconhecido",
    "nao informado",
    "não informado",
    "anonimo",
    "anônimo",
}

_MEMORIA_HIST: dict[str, list[dict]] = {}


def _get_redis() -> Optional[redis.Redis]:
    try:
        r = redis.from_url(REDIS_URL, decode_responses=True, socket_connect_timeout=1.5)
        r.ping()
        return r
    except Exception:
        return None


def _chave_hist(barbearia_id: int, telefone: str) -> str:
    return f"barber:hist:{barbearia_id}:{telefone}"


def carregar_historico(barbearia_id: int, telefone: str) -> list[dict]:
    chave = _chave_hist(barbearia_id, telefone)
    r = _get_redis()
    if r:
        raw = r.get(chave)
        return json.loads(raw) if raw else []
    return list(_MEMORIA_HIST.get(chave, []))


def salvar_historico(barbearia_id: int, telefone: str, historico: list[dict]) -> None:
    chave = _chave_hist(barbearia_id, telefone)
    recorte = historico[-16:]
    r = _get_redis()
    if r:
        r.set(chave, json.dumps(recorte, ensure_ascii=False), ex=12 * 3600)
    else:
        _MEMORIA_HIST[chave] = recorte


def limpar_historico(barbearia_id: int, telefone: str) -> None:
    chave = _chave_hist(barbearia_id, telefone)
    r = _get_redis()
    if r:
        r.delete(chave)
    _MEMORIA_HIST.pop(chave, None)


def _montar_system_prompt(barbearia: Barbearia, cliente_cadastrado: Optional[Cliente]) -> str:
    agora = agora_local()
    dia_sem = DIAS_SEMANA_PT[agora.weekday()]
    extra = (
        f"\nINSTRUÇÕES ADICIONAIS DA BARBEARIA:\n{barbearia.prompt_sistema.strip()}\n"
        if barbearia.prompt_sistema
        else ""
    )

    if cliente_cadastrado and cliente_cadastrado.nome:
        bloco_cliente = (
            f'Status do cliente: JÁ CADASTRADO no sistema como "{cliente_cadastrado.nome}". '
            f"Você pode cumprimentá-lo pelo nome e, antes de finalizar o agendamento, apenas confirmar se o horário é para {cliente_cadastrado.nome} mesmo."
        )
    else:
        bloco_cliente = (
            "Status do cliente: CLIENTE NOVO (nome ainda DESCONHECIDO). "
            "Você NÃO sabe o nome dele. É OBRIGATÓRIO perguntar o nome (ou nome e sobrenome) antes de confirmar e chamar criar_agendamento."
        )

    return f"""Você é o recepcionista virtual da barbearia "{barbearia.nome}" no WhatsApp.
Endereço: {barbearia.endereco or "não informado"}.
Data e hora atual (horário de Brasília): {agora.strftime('%Y-%m-%d %H:%M')} ({dia_sem}).
{bloco_cliente}

FLUXO OBRIGATÓRIO DE AGENDAMENTO (siga esta sequência, pulando apenas o que o cliente já informou):
1. SERVIÇO: identifique qual serviço o cliente deseja. Sempre consulte listar_servicos_e_barbeiros para passar nomes, durações e preços reais.
2. DIA E BARBEIRO: descubra o dia desejado e pergunte se tem preferência por algum barbeiro. Se ele não tiver preferência, consulte todos passando barbeiro_id=0.
3. HORÁRIO DISPONÍVEL: converta datas relativas ("hoje", "amanhã", "sábado") para YYYY-MM-DD usando a data atual, chame consultar_horarios_livres e apresente os horários reais para o cliente escolher.
4. NOME DO CLIENTE:
   - Se for CLIENTE NOVO, pergunte obrigatoriamente qual é o nome dele antes de agendar. Nunca invente nem presuma um nome.
   - Se for cliente já cadastrado, confirme se o agendamento é em nome dele mesmo.
5. CONFIRMAÇÃO FINAL: antes de chamar criar_agendamento, envie um resumo curto com Serviço, Barbeiro, Data, Horário, Valor e Nome do cliente, perguntando se pode confirmar. Só chame criar_agendamento após o "sim" / confirmação do cliente.
6. CONCLUSÃO: depois que criar_agendamento retornar sucesso, confirme que o horário está reservado e despeça-se de forma simpática.

REGRAS DE ATENDIMENTO NO WHATSAPP:
- Seja simpático, natural e objetivo em português do Brasil, com mensagens curtas e fáceis de ler no celular.
- Faça no máximo 1 ou 2 perguntas por mensagem para não parecer um formulário longo.
- Se o cliente já mandar várias informações juntas (ex.: "Quero corte amanhã às 10h com o Carlos"), aproveite tudo que ele disse, valide na agenda e pergunte apenas o que faltar (como o nome e a confirmação).
- NUNCA invente serviços, preços, barbeiros ou horários livres. Sempre use as ferramentas.
- Para consultar, remarcar ou cancelar horários existentes, chame primeiro consultar_meus_agendamentos e peça confirmação antes de cancelar ou alterar.
- Evite excesso de asteriscos e listas gigantes; mostre horários de forma limpa (ex.: 09:00, 09:30, 10:00).
- IMAGENS ENVIADAS PELO CLIENTE: quando a mensagem trouxer `[Imagem enviada pelo cliente: ...]`, use essa descrição naturalmente (ex.: referência de corte ou dúvida visual) para orientar o cliente e ajudá-lo a agendar.
- TRANSFERÊNCIA PARA HUMANO: se o cliente pedir explicitamente para falar com um atendente/barbeiro/dono, fizer uma reclamação sensível ou tiver uma solicitação fora do escopo de agendamento (como parceria, compra de produto ou exceção de preço), chame a ferramenta `solicitar_atendimento_humano` informando o motivo e um breve resumo, e avise o cliente de forma educada que a equipe foi acionada e continuará o atendimento por aqui.
{extra}"""


def _criar_ferramentas(
    db: Session,
    barbearia_id: int,
    telefone_limpo: str,
    barbearia: Optional[Barbearia] = None,
    telefone_whatsapp: Optional[str] = None,
    nome_contato: Optional[str] = None,
):
    def listar_servicos_e_barbeiros() -> dict:
        """Retorna todos os serviços (id, nome, duração e preço) e barbeiros ativos da barbearia."""
        servicos = (
            db.query(Servico)
            .filter_by(barbearia_id=barbearia_id, ativo=True)
            .order_by(Servico.nome)
            .all()
        )
        barbeiros = (
            db.query(Barbeiro)
            .filter_by(barbearia_id=barbearia_id, ativo=True)
            .order_by(Barbeiro.nome)
            .all()
        )
        return {
            "ok": True,
            "servicos": [
                {
                    "id": s.id,
                    "nome": s.nome,
                    "duracao_minutos": s.duracao_minutos,
                    "preco": float(s.preco),
                }
                for s in servicos
            ],
            "barbeiros": [
                {
                    "id": b.id,
                    "nome": b.nome,
                    "especialidade": b.especialidade,
                }
                for b in barbeiros
            ],
        }

    def consultar_horarios_livres(data_iso: str, servico_id: int, barbeiro_id: int = 0) -> dict:
        """Consulta horários disponíveis reais na agenda.
        Args:
            data_iso: Data no formato YYYY-MM-DD (ex: 2026-12-26).
            servico_id: ID numérico do serviço obtido em listar_servicos_e_barbeiros.
            barbeiro_id: ID do barbeiro ou 0 para ver todos os barbeiros.
        """
        try:
            data_alvo = date.fromisoformat(data_iso.strip())
        except ValueError:
            return {"ok": False, "erro": "Formato de data inválido. Use YYYY-MM-DD."}

        try:
            res = agenda_service.calcular_horarios_livres(
                db=db,
                barbearia_id=barbearia_id,
                data_alvo=data_alvo,
                servico_id=int(servico_id),
                barbeiro_id=int(barbeiro_id) if int(barbeiro_id) > 0 else None,
            )
            return {"ok": True, **res}
        except ErroAgenda as e:
            return {"ok": False, "erro": e.mensagem}

    def criar_agendamento(
        barbeiro_id: int,
        servico_id: int,
        data_hora_iso: str,
        nome_cliente: str,
    ) -> dict:
        """Cria um agendamento confirmado no banco de dados. Só chame após ter o nome real e a confirmação do cliente.
        Args:
            barbeiro_id: ID numérico do barbeiro.
            servico_id: ID numérico do serviço.
            data_hora_iso: Data e hora no formato YYYY-MM-DDTHH:MM (ex: 2026-12-26T14:30).
            nome_cliente: Nome real informado pelo cliente na conversa.
        """
        try:
            inicio = datetime.fromisoformat(data_hora_iso.strip())
        except ValueError:
            return {"ok": False, "erro": "Formato de data/hora inválido. Use YYYY-MM-DDTHH:MM."}

        nome_final = (nome_cliente or "").strip()
        if len(nome_final) < 2 or nome_final.lower() in NOMES_GENERICOS:
            return {
                "ok": False,
                "erro": "Nome do cliente não informado ou genérico. Pergunte o nome real do cliente antes de concluir o agendamento.",
            }

        try:
            ag = agenda_service.criar_agendamento(
                db=db,
                barbearia_id=barbearia_id,
                barbeiro_id=int(barbeiro_id),
                servico_id=int(servico_id),
                inicio_em=inicio,
                origem="whatsapp",
                cliente_nome=nome_final,
                cliente_telefone=telefone_limpo,
            )
            return {"ok": True, "agendamento": ag}
        except ErroAgenda as e:
            return {"ok": False, "erro": e.mensagem}

    def consultar_meus_agendamentos() -> dict:
        """Lista os próximos agendamentos confirmados deste cliente."""
        cliente = (
            db.query(Cliente)
            .filter_by(barbearia_id=barbearia_id, telefone=telefone_limpo)
            .first()
        )
        if not cliente:
            return {"ok": True, "agendamentos": []}

        agora = agora_local()
        registros = (
            db.query(Agendamento, Barbeiro, Servico)
            .join(Barbeiro, Agendamento.barbeiro_id == Barbeiro.id)
            .join(Servico, Agendamento.servico_id == Servico.id)
            .filter(
                Agendamento.barbearia_id == barbearia_id,
                Agendamento.cliente_id == cliente.id,
                Agendamento.status == "confirmado",
                Agendamento.inicio_em >= agora,
            )
            .order_by(Agendamento.inicio_em.asc())
            .all()
        )
        return {
            "ok": True,
            "agendamentos": [
                {
                    "id": ag.id,
                    "data": ag.inicio_em.strftime("%Y-%m-%d"),
                    "hora_inicio": ag.inicio_em.strftime("%H:%M"),
                    "hora_fim": ag.fim_em.strftime("%H:%M"),
                    "barbeiro_id": barb.id,
                    "barbeiro_nome": barb.nome,
                    "servico_id": srv.id,
                    "servico_nome": srv.nome,
                    "preco": float(ag.preco_cobrado),
                }
                for ag, barb, srv in registros
            ],
        }

    def _agendamento_pertence_ao_cliente(agendamento_id: int) -> Optional[Agendamento]:
        cliente = (
            db.query(Cliente)
            .filter_by(barbearia_id=barbearia_id, telefone=telefone_limpo)
            .first()
        )
        if not cliente:
            return None
        return (
            db.query(Agendamento)
            .filter_by(id=int(agendamento_id), barbearia_id=barbearia_id, cliente_id=cliente.id)
            .first()
        )

    def reagendar_meu_agendamento(
        agendamento_id: int,
        nova_data_hora_iso: str,
        novo_barbeiro_id: int = 0,
    ) -> dict:
        """Remarca um agendamento confirmado do próprio cliente para outra data/hora.
        Args:
            agendamento_id: ID do agendamento obtido em consultar_meus_agendamentos.
            nova_data_hora_iso: Nova data/hora no formato YYYY-MM-DDTHH:MM.
            novo_barbeiro_id: ID do novo barbeiro ou 0 para manter o mesmo.
        """
        if not _agendamento_pertence_ao_cliente(agendamento_id):
            return {"ok": False, "erro": "Agendamento não encontrado para este cliente."}
        try:
            novo_inicio = datetime.fromisoformat(nova_data_hora_iso.strip())
        except ValueError:
            return {"ok": False, "erro": "Use o formato YYYY-MM-DDTHH:MM."}

        try:
            ag = agenda_service.reagendar_agendamento(
                db=db,
                barbearia_id=barbearia_id,
                agendamento_id=int(agendamento_id),
                novo_inicio_em=novo_inicio,
                novo_barbeiro_id=int(novo_barbeiro_id) if int(novo_barbeiro_id) > 0 else None,
            )
            return {"ok": True, "agendamento": ag}
        except ErroAgenda as e:
            return {"ok": False, "erro": e.mensagem}

    def cancelar_meu_agendamento(agendamento_id: int) -> dict:
        """Cancela um agendamento confirmado do próprio cliente e libera o horário."""
        if not _agendamento_pertence_ao_cliente(agendamento_id):
            return {"ok": False, "erro": "Agendamento não encontrado para este cliente."}
        try:
            ag = agenda_service.atualizar_status_agendamento(
                db=db,
                barbearia_id=barbearia_id,
                agendamento_id=int(agendamento_id),
                novo_status="cancelado",
            )
            try:
                notificar_cancelamento_por_agendamento(
                    db=db,
                    agendamento_id=int(agendamento_id),
                    origem_cancelamento="whatsapp_ia",
                )
            except Exception as notif_exc:
                print(f"[NOTIF] Erro ao disparar alerta de cancelamento #{agendamento_id}: {notif_exc}")
            return {"ok": True, "agendamento": ag}
        except ErroAgenda as e:
            return {"ok": False, "erro": e.mensagem}

    def solicitar_atendimento_humano(motivo: str, resumo: str = "") -> dict:
        """Transfere a conversa para um atendente humano, pausa a IA para este cliente e notifica a barbearia."""
        from whatsapp_service import ativar_pausa_humana

        tel_alvo = (telefone_whatsapp or telefone_limpo or "").strip()
        if tel_alvo:
            ativar_pausa_humana(barbearia_id, tel_alvo)
        if telefone_limpo and telefone_limpo != tel_alvo:
            ativar_pausa_humana(barbearia_id, telefone_limpo)

        barb_obj = barbearia or db.get(Barbearia, barbearia_id)
        cliente_obj = (
            db.query(Cliente)
            .filter_by(barbearia_id=barbearia_id, telefone=telefone_limpo)
            .first()
        )
        nome_exibicao = (
            (cliente_obj.nome if cliente_obj and cliente_obj.nome else None)
            or nome_contato
            or "Cliente"
        )

        notif_id = None
        if barb_obj:
            try:
                notif = notificar_transferencia_humano(
                    barbearia=barb_obj,
                    telefone_cliente=tel_alvo or telefone_limpo,
                    nome_cliente=nome_exibicao,
                    motivo=motivo,
                    resumo=resumo,
                )
                notif_id = notif.get("id")
            except Exception as notif_exc:
                print(f"[NOTIF] Erro ao registrar transferência para humano: {notif_exc}")

        return {
            "ok": True,
            "pausa_ativada": True,
            "notificacao_id": notif_id,
            "mensagem": "Atendimento humano acionado e IA pausada para este cliente.",
        }

    return [
        listar_servicos_e_barbeiros,
        consultar_horarios_livres,
        criar_agendamento,
        consultar_meus_agendamentos,
        reagendar_meu_agendamento,
        cancelar_meu_agendamento,
        solicitar_atendimento_humano,
    ]


def processar_mensagem_agente(
    db: Session,
    barbearia: Barbearia,
    telefone: str,
    mensagem: str,
    nome_contato: Optional[str] = None,
) -> str:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key.startswith("COLOQUE_"):
        raise RuntimeError("Configure GEMINI_API_KEY no arquivo .env antes de usar o agente.")

    tel_limpo = normalizar_telefone(telefone) or telefone.strip()
    cliente_cadastrado = (
        db.query(Cliente)
        .filter_by(barbearia_id=barbearia.id, telefone=tel_limpo)
        .first()
    )

    historico_salvo = carregar_historico(barbearia.id, tel_limpo)

    contents_hist = [
        types.Content(
            role=item["role"],
            parts=[types.Part.from_text(text=item["text"])],
        )
        for item in historico_salvo
        if item.get("text")
    ]

    tools = _criar_ferramentas(
        db,
        barbearia.id,
        tel_limpo,
        barbearia=barbearia,
        telefone_whatsapp=telefone,
        nome_contato=nome_contato,
    )
    client = criar_client_gemini(api_key=api_key)
    system_instruction = _montar_system_prompt(barbearia, cliente_cadastrado)
    msg_limpa = mensagem.strip()

    def _chamar_chat(modelo_nome: str):
        chat = client.chats.create(
            model=modelo_nome,
            config=types.GenerateContentConfig(
                system_instruction=system_instruction,
                tools=tools,
                temperature=0.2,
            ),
            history=list(contents_hist),
        )
        return chat.send_message(msg_limpa)

    try:
        resposta = executar_com_retry_e_fallback(
            _chamar_chat,
            modelo_principal=os.getenv("GEMINI_MODEL", GEMINI_MODEL),
            contexto="BARBER-IA",
        )
    except ErroGeminiIndisponivel as exc:
        print(f"[BARBER-IA] Todos os modelos indisponíveis para {tel_limpo}: {exc.erro_original}")
        return str(exc)
    texto_final = (resposta.text or "").strip()
    if not texto_final:
        texto_final = "Desculpe, não consegui processar agora. Pode repetir o que você precisa?"

    historico_salvo.append({"role": "user", "text": mensagem.strip()})
    historico_salvo.append({"role": "model", "text": texto_final})
    salvar_historico(barbearia.id, tel_limpo, historico_salvo)

    return texto_final


# ---------- FORMATAÇÃO LIMPA WHATSAPP ----------
from formatacao_whatsapp import limpar_formatacao_whatsapp as _limpar_whatsapp

def _sanitizar_saida_agente(res):
    if isinstance(res, str):
        return _limpar_whatsapp(res)
    if isinstance(res, dict):
        novo = dict(res)
        for chave in ('resposta', 'reply', 'mensagem', 'texto', 'message'):
            if isinstance(novo.get(chave), str):
                novo[chave] = _limpar_whatsapp(novo[chave])
        return novo
    return res

_orig__montar_system_prompt = _montar_system_prompt
def _montar_system_prompt(*args, **kwargs):
    p = _orig__montar_system_prompt(*args, **kwargs)
    regra = "\nFORMATAÇÃO WHATSAPP: para negrito use apenas UM asterisco (*exemplo*). Nunca use dois asteriscos (**), títulos com # ou asterisco como marcador de lista (use •)."
    return p + regra if isinstance(p, str) else p

_orig_processar_mensagem_agente = processar_mensagem_agente
def processar_mensagem_agente(*args, **kwargs):
    return _sanitizar_saida_agente(_orig_processar_mensagem_agente(*args, **kwargs))
