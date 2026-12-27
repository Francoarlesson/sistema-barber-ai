import os
import threading
import time
from typing import Optional

import redis
from dotenv import load_dotenv

load_dotenv(".env")

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/1")
REDIS_MAX_CONNECTIONS = int(os.getenv("REDIS_MAX_CONNECTIONS", "50"))
REDIS_RETRY_COOLDOWN_SEG = float(os.getenv("REDIS_RETRY_COOLDOWN_SEG", "5"))

_lock = threading.Lock()
_client: Optional[redis.Redis] = None
_client_url: Optional[str] = None
_proxima_tentativa: float = 0.0


def get_redis() -> Optional[redis.Redis]:
    """Retorna cliente Redis compartilhado com ConnectionPool, sem abrir socket novo a cada chamada."""
    global _client, _client_url, _proxima_tentativa

    url_atual = os.getenv("REDIS_URL", REDIS_URL).strip() or REDIS_URL
    agora = time.monotonic()

    if _client is not None and _client_url == url_atual:
        return _client

    if agora < _proxima_tentativa:
        return None

    with _lock:
        if _client is not None and _client_url == url_atual:
            return _client
        if time.monotonic() < _proxima_tentativa:
            return None
        try:
            pool = redis.ConnectionPool.from_url(
                url_atual,
                decode_responses=True,
                max_connections=REDIS_MAX_CONNECTIONS,
                socket_connect_timeout=1.5,
                socket_timeout=2.0,
                health_check_interval=30,
            )
            candidato = redis.Redis(connection_pool=pool)
            candidato.ping()
            _client = candidato
            _client_url = url_atual
            return _client
        except Exception:
            _client = None
            _proxima_tentativa = time.monotonic() + REDIS_RETRY_COOLDOWN_SEG
            return None


def reset_redis_client() -> None:
    global _client, _client_url, _proxima_tentativa
    with _lock:
        if _client is not None:
            try:
                _client.close()
            except Exception:
                pass
        _client = None
        _client_url = None
        _proxima_tentativa = 0.0
