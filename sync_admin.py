import argparse
import inspect
import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import func

import auth
from database import SessionLocal
from models import Usuario


def _localizar_funcao_hash():
    fn = next(
        (
            obj
            for nome, obj in inspect.getmembers(auth, inspect.isfunction)
            if obj.__module__ == auth.__name__
            and "hash" in nome.lower()
            and "verif" not in nome.lower()
        ),
        None,
    )
    if not fn:
        raise RuntimeError("Não foi possível localizar a função de hash de senha em auth.py.")
    return fn


def sincronizar_superadmin(env_file: str = ".env") -> None:
    caminho_env = Path(env_file)
    if not caminho_env.is_absolute():
        caminho_env = Path(__file__).resolve().parent / caminho_env

    if caminho_env.exists():
        load_dotenv(caminho_env, override=True)
    else:
        print(f"Aviso: arquivo {caminho_env.name} não encontrado; usando variáveis de ambiente do sistema.")

    novo_nome = os.getenv("SUPERADMIN_NOME", "Super Admin").strip() or "Super Admin"
    novo_email = os.getenv("SUPERADMIN_EMAIL", "").strip().lower()
    nova_senha = os.getenv("SUPERADMIN_PASSWORD", "").strip()

    if not novo_email or "@" not in novo_email:
        raise SystemExit("Erro: defina um SUPERADMIN_EMAIL válido no .env antes de rodar.")

    if not nova_senha or nova_senha.upper().startswith("TROQUE_") or len(nova_senha) < 6:
        raise SystemExit(
            "Erro: defina uma SUPERADMIN_PASSWORD válida (mínimo 6 caracteres, sem 'TROQUE_') no .env."
        )

    fn_hash = _localizar_funcao_hash()

    with SessionLocal() as db:
        admin = (
            db.query(Usuario)
            .filter(Usuario.perfil == "superadmin")
            .order_by(Usuario.id.asc())
            .first()
        )

        conflito = (
            db.query(Usuario)
            .filter(func.lower(Usuario.email) == novo_email)
            .first()
        )
        if conflito and (not admin or conflito.id != admin.id):
            raise SystemExit(
                f"Erro: o e-mail '{novo_email}' já está cadastrado em outro usuário (ID {conflito.id}, perfil '{conflito.perfil}')."
            )

        if admin:
            email_anterior = admin.email
            admin.nome = novo_nome
            admin.email = novo_email
            admin.senha_hash = fn_hash(nova_senha)
            admin.ativo = True
            db.commit()
            print(f"Super Admin atualizado com sucesso: {email_anterior} -> {novo_email}")
        else:
            db.add(
                Usuario(
                    nome=novo_nome,
                    email=novo_email,
                    senha_hash=fn_hash(nova_senha),
                    perfil="superadmin",
                    barbearia_id=None,
                    ativo=True,
                )
            )
            db.commit()
            print(f"Super Admin criado com sucesso: {novo_email}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Sincroniza nome, e-mail e senha do Super Admin do .env com o PostgreSQL."
    )
    parser.add_argument(
        "--env",
        default=".env",
        help="Caminho do arquivo .env (padrão: .env na pasta do projeto).",
    )
    args = parser.parse_args()
    sincronizar_superadmin(args.env)


if __name__ == "__main__":
    main()
