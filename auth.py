import os
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from dotenv import load_dotenv
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from database import get_db
from models import Usuario
from security_utils import is_production

load_dotenv()

JWT_SECRET = os.getenv("JWT_SECRET", "").strip()
if not JWT_SECRET or JWT_SECRET == "chave-dev-insegura" or len(JWT_SECRET) < 32:
    if is_production():
        raise RuntimeError("JWT_SECRET ausente ou fraco em produção (mínimo 32 caracteres).")
    if not JWT_SECRET:
        JWT_SECRET = "chave-dev-local-nao-usar-em-producao-32bytes"
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_HOURS = int(os.getenv("JWT_EXPIRE_HOURS", "24"))

bearer_scheme = HTTPBearer()


def gerar_hash_senha(senha: str) -> str:
    return bcrypt.hashpw(senha.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verificar_senha(senha: str, senha_hash: str) -> bool:
    return bcrypt.checkpw(senha.encode("utf-8"), senha_hash.encode("utf-8"))


def criar_token(usuario: Usuario) -> str:
    exp = datetime.now(timezone.utc) + timedelta(hours=JWT_EXPIRE_HOURS)
    payload = {
        "sub": str(usuario.id),
        "perfil": usuario.perfil,
        "barbearia_id": usuario.barbearia_id,
        "barbeiro_id": usuario.barbeiro_id,
        "exp": exp,
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def get_usuario_atual(
    credenciais: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> Usuario:
    erro = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Token inválido ou expirado.",
    )
    try:
        payload = jwt.decode(credenciais.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload["sub"])
    except Exception:
        raise erro

    usuario = db.get(Usuario, user_id)
    if not usuario or not usuario.ativo:
        raise erro
    return usuario


def exigir_perfis(*perfis_permitidos: str):
    def _checker(usuario: Usuario = Depends(get_usuario_atual)) -> Usuario:
        if usuario.perfil not in perfis_permitidos:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Você não tem permissão para executar esta ação.",
            )
        return usuario

    return _checker
