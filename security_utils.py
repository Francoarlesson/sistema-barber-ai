import hashlib
import hmac
import os
import time
from typing import Optional

import redis
from cryptography.fernet import Fernet, InvalidToken
from dotenv import load_dotenv

load_dotenv(".env")

APP_ENV = os.getenv("APP_ENV", "development").strip().lower()
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/1")
LOGIN_MAX_TENTATIVAS = int(os.getenv("LOGIN_MAX_TENTATIVAS", "10"))
LOGIN_JANELA_SEGUNDOS = int(os.getenv("LOGIN_JANELA_SEGUNDOS", "900"))

_MEM_LOGIN_TENTATIVAS: dict[str, tuple[int, float]] = {}


def is_production() -> bool:
    return os.getenv("APP_ENV", "development").strip().lower() in {"prod", "production"}


def _get_redis() -> Optional[redis.Redis]:
    try:
        r = redis.from_url(REDIS_URL, decode_responses=True, socket_connect_timeout=1.5)
        r.ping()
        return r
    except Exception:
        return None


# ---------- Criptografia de segredos em repouso (tokens da Meta no banco) ----------
def _obter_fernet() -> Fernet:
    chave = os.getenv("ENCRYPTION_KEY", "").strip()
    if not chave:
        raise RuntimeError(
            "ENCRYPTION_KEY não configurada. Gere com: "
            "python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'"
        )
    try:
        return Fernet(chave.encode("utf-8"))
    except Exception as exc:
        raise RuntimeError("ENCRYPTION_KEY inválida (deve ser uma chave Fernet base64 de 32 bytes).") from exc


def criptografar_segredo(valor_plano: Optional[str]) -> Optional[str]:
    if valor_plano is None:
        return None
    texto = valor_plano.strip()
    if not texto:
        return None
    return _obter_fernet().encrypt(texto.encode("utf-8")).decode("utf-8")


def descriptografar_segredo(valor_cifrado: Optional[str]) -> Optional[str]:
    if not valor_cifrado:
        return None
    try:
        return _obter_fernet().decrypt(valor_cifrado.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise RuntimeError("Não foi possível descriptografar o segredo (ENCRYPTION_KEY incorreta ou dado corrompido).") from exc


# ---------- Validação de Webhooks ----------
def validar_segredo_webhook_evolution(
    header_secret: Optional[str] = None,
    query_token: Optional[str] = None,
) -> bool:
    segredo_esperado = os.getenv("EVOLUTION_WEBHOOK_SECRET", "").strip()
    if not segredo_esperado:
        # Em desenvolvimento local sem segredo definido, permite testes; em produção, bloqueia.
        return not is_production()

    candidato = (header_secret or query_token or "").strip()
    if not candidato:
        return False
    return hmac.compare_digest(candidato, segredo_esperado)


def validar_assinatura_meta(corpo_bruto: bytes, assinatura_header: Optional[str], app_secret: Optional[str] = None) -> bool:
    segredo = (app_secret if app_secret is not None else os.getenv("META_APP_SECRET", "")).strip()
    if not segredo or not assinatura_header:
        return False

    prefixo = "sha256="
    if not assinatura_header.startswith(prefixo):
        return False

    assinatura_recebida = assinatura_header[len(prefixo):].strip().lower()
    assinatura_esperada = hmac.new(
        segredo.encode("utf-8"),
        corpo_bruto,
        hashlib.sha256,
    ).hexdigest().lower()
    return hmac.compare_digest(assinatura_recebida, assinatura_esperada)


# ---------- Rate limit contra força bruta no /auth/login ----------
def _chave_login(identificador: str) -> str:
    digest = hashlib.sha256(identificador.strip().lower().encode("utf-8")).hexdigest()[:24]
    return f"barber:login_fail:{digest}"


def login_esta_bloqueado(ip: str, email: str) -> tuple[bool, int]:
    chaves = [_chave_login(f"ip:{ip}"), _chave_login(f"email:{email}")]
    r = _get_redis()
    if r:
        for ch in chaves:
            atual = r.get(ch)
            if atual and int(atual) >= LOGIN_MAX_TENTATIVAS:
                ttl = max(1, int(r.ttl(ch) or LOGIN_JANELA_SEGUNDOS))
                return True, ttl
        return False, 0

    agora = time.time()
    for ch in chaves:
        contagem, exp = _MEM_LOGIN_TENTATIVAS.get(ch, (0, 0.0))
        if exp > agora and contagem >= LOGIN_MAX_TENTATIVAS:
            return True, max(1, int(exp - agora))
    return False, 0


def registrar_falha_login(ip: str, email: str) -> None:
    chaves = [_chave_login(f"ip:{ip}"), _chave_login(f"email:{email}")]
    r = _get_redis()
    if r:
        for ch in chaves:
            pipe = r.pipeline()
            pipe.incr(ch)
            pipe.expire(ch, LOGIN_JANELA_SEGUNDOS)
            pipe.execute()
        return

    agora = time.time()
    for ch in chaves:
        contagem, exp = _MEM_LOGIN_TENTATIVAS.get(ch, (0, 0.0))
        if exp <= agora:
            _MEM_LOGIN_TENTATIVAS[ch] = (1, agora + LOGIN_JANELA_SEGUNDOS)
        else:
            _MEM_LOGIN_TENTATIVAS[ch] = (contagem + 1, exp)


def limpar_falhas_login(ip: str, email: str) -> None:
    chaves = [_chave_login(f"ip:{ip}"), _chave_login(f"email:{email}")]
    r = _get_redis()
    if r:
        r.delete(*chaves)
    for ch in chaves:
        _MEM_LOGIN_TENTATIVAS.pop(ch, None)
