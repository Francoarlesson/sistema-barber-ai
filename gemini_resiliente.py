import os
import random
import time
from typing import Any, Callable, Optional, TypeVar

from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv(".env")

T = TypeVar("T")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
GEMINI_FALLBACK_MODEL = os.getenv("GEMINI_FALLBACK_MODEL", "gemini-2.5-flash")
GEMINI_MAX_TENTATIVAS = int(os.getenv("GEMINI_MAX_TENTATIVAS", "3"))
GEMINI_TIMEOUT_SEGUNDOS = int(os.getenv("GEMINI_TIMEOUT_SEGUNDOS", "25"))

MENSAGEM_GEMINI_INDISPONIVEL = (
    "Nosso atendimento automático teve uma breve instabilidade agora. 😅\n\n"
    "Pode me mandar sua mensagem novamente daqui a alguns segundos?"
)

_CODIGOS_TRANSITORIOS = {408, 429, 500, 502, 503, 504}
_TERMOS_TRANSITORIOS = (
    "503",
    "429",
    "500",
    "502",
    "504",
    "unavailable",
    "resource_exhausted",
    "high demand",
    "overloaded",
    "deadline_exceeded",
    "timed out",
    "timeout",
    "temporarily",
    "connection reset",
    "remoteprotocolerror",
)


class ErroGeminiIndisponivel(Exception):
    """Lançada quando o modelo principal e os modelos de fallback falham."""

    def __init__(self, mensagem: str = MENSAGEM_GEMINI_INDISPONIVEL, erro_original: Optional[Exception] = None):
        super().__init__(mensagem)
        self.erro_original = erro_original


def listar_modelos_tentativa(
    modelo_principal: Optional[str] = None,
    fallback_str: Optional[str] = None,
) -> list[str]:
    """Monta lista ordenada sem duplicatas: [modelo_principal, fallback_1, fallback_2, ...]."""
    principal = (modelo_principal or os.getenv("GEMINI_MODEL", GEMINI_MODEL) or "").strip()
    bruto_fb = fallback_str if fallback_str is not None else os.getenv("GEMINI_FALLBACK_MODEL", GEMINI_FALLBACK_MODEL)

    candidatos = [principal] if principal else []
    for item in str(bruto_fb or "").split(","):
        nome = item.strip()
        if nome and nome not in candidatos:
            candidatos.append(nome)
    return candidatos


def eh_erro_transitorio(exc: Exception) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    try:
        if code is not None and int(code) in _CODIGOS_TRANSITORIOS:
            return True
    except (TypeError, ValueError):
        pass

    texto = f"{type(exc).__name__} {exc}".lower()
    return any(termo in texto for termo in _TERMOS_TRANSITORIOS)


def eh_erro_modelo_invalido(exc: Exception) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    try:
        if code is not None and int(code) == 404:
            return True
    except (TypeError, ValueError):
        pass
    texto = str(exc).lower()
    return "404 not_found" in texto or "not_found" in texto or "is not found" in texto


def executar_com_retry_e_fallback(
    fn_com_modelo: Callable[[str], T],
    modelo_principal: Optional[str] = None,
    fallback_str: Optional[str] = None,
    max_tentativas_principal: Optional[int] = None,
    contexto: str = "GEMINI",
) -> T:
    """
    Executa `fn_com_modelo(nome_modelo)` com backoff exponencial em falhas transitórias
    (503, 429, 500, timeout) e troca automaticamente para os modelos de fallback.
    """
    modelos = listar_modelos_tentativa(modelo_principal, fallback_str)
    if not modelos:
        raise ErroGeminiIndisponivel("Nenhum modelo Gemini configurado no .env.")

    tentativas_base = max(1, max_tentativas_principal or GEMINI_MAX_TENTATIVAS)
    ultimo_erro: Optional[Exception] = None

    for idx_modelo, modelo in enumerate(modelos):
        # No modelo principal tenta N vezes; nos fallbacks tenta até 2 vezes para responder rápido
        tentativas = tentativas_base if idx_modelo == 0 else min(2, tentativas_base)

        for tentativa in range(1, tentativas + 1):
            try:
                if idx_modelo > 0 and tentativa == 1:
                    print(f"[{contexto}] Usando modelo reserva (fallback): {modelo}")
                return fn_com_modelo(modelo)
            except Exception as exc:
                ultimo_erro = exc

                # Se o modelo não existe (404), pula direto para o próximo fallback
                if eh_erro_modelo_invalido(exc):
                    print(f"[{contexto}] Modelo {modelo} indisponível (404): {exc}. Tentando próximo fallback...")
                    break

                if not eh_erro_transitorio(exc):
                    raise

                if tentativa < tentativas:
                    atraso = (2 ** (tentativa - 1)) + random.uniform(0.15, 0.55)
                    print(
                        f"[{contexto}] Erro transitório em {modelo} "
                        f"(tentativa {tentativa}/{tentativas}): {exc}. "
                        f"Aguardando {atraso:.1f}s..."
                    )
                    time.sleep(atraso)
                else:
                    print(
                        f"[{contexto}] Modelo {modelo} falhou após {tentativas} tentativa(s): {exc}"
                    )

    raise ErroGeminiIndisponivel(MENSAGEM_GEMINI_INDISPONIVEL, erro_original=ultimo_erro)



def criar_client_gemini(
    api_key: Optional[str] = None,
    timeout_segundos: Optional[int] = None,
) -> genai.Client:
    chave = api_key or os.getenv("GEMINI_API_KEY", GEMINI_API_KEY)
    seg = max(5, int(timeout_segundos or os.getenv("GEMINI_TIMEOUT_SEGUNDOS", str(GEMINI_TIMEOUT_SEGUNDOS))))
    try:
        return genai.Client(
            api_key=chave,
            http_options=types.HttpOptions(timeout=seg * 1000),
        )
    except Exception:
        return genai.Client(api_key=chave)


def chamar_generate_content_resiliente(
    *,
    contents: Any,
    config: Any = None,
    modelo_principal: Optional[str] = None,
    api_key: Optional[str] = None,
    contexto: str = "GEMINI",
) -> Any:
    client = criar_client_gemini(api_key=api_key)

    def _exec(modelo: str):
        kwargs: dict[str, Any] = {"model": modelo, "contents": contents}
        if config is not None:
            kwargs["config"] = config
        return client.models.generate_content(**kwargs)

    return executar_com_retry_e_fallback(
        _exec,
        modelo_principal=modelo_principal,
        contexto=contexto,
    )
