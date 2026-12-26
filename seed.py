import os
from decimal import Decimal
from dotenv import load_dotenv

load_dotenv()


def _env_obrigatoria(chave: str) -> str:
    valor = os.getenv(chave, "").strip()
    if not valor or valor.upper().startswith("TROQUE_"):
        raise RuntimeError(
            f"Variável {chave} não configurada no .env. Defina um valor válido antes de executar o seed."
        )
    return valor


def _env_bool(chave: str, padrao: bool = False) -> bool:
    valor = os.getenv(chave)
    if valor is None:
        return padrao
    return valor.strip().lower() in {"1", "true", "sim", "yes", "on"}


from auth import gerar_hash_senha
from database import SessionLocal, init_db
from models import Barbearia, Barbeiro, Servico, Usuario


def rodar_seed() -> None:
    init_db()
    seed_demo = _env_bool("SEED_DEMO", padrao=False)
    superadmin_email = _env_obrigatoria("SUPERADMIN_EMAIL").lower()
    superadmin_pass = _env_obrigatoria("SUPERADMIN_PASSWORD")

    with SessionLocal() as db:
        if not db.query(Usuario).filter_by(email=superadmin_email).first():
            db.add(
                Usuario(
                    nome="Super Admin",
                    email=superadmin_email,
                    senha_hash=gerar_hash_senha(superadmin_pass),
                    perfil="superadmin",
                )
            )

        if seed_demo:
            barbearia = db.query(Barbearia).filter_by(slug="barbearia-modelo").first()
            if not barbearia:
                barbearia = Barbearia(
                    nome="Barbearia Modelo",
                    slug="barbearia-modelo",
                    telefone="5531999999999",
                    endereco="Rua Exemplo, 100 - Belo Horizonte/MG",
                    evolution_instance="barbearia-modelo",
                )
                db.add(barbearia)
                db.flush()

                b1 = Barbeiro(barbearia_id=barbearia.id, nome="Carlos Silva", especialidade="Degradê e Barba")
                b2 = Barbeiro(barbearia_id=barbearia.id, nome="Rafael Costa", especialidade="Corte Social e Navalhado")
                db.add_all([b1, b2])
                db.flush()

                db.add_all(
                    [
                        Usuario(
                            barbearia_id=barbearia.id,
                            nome="Dono Modelo",
                            email="dono@barbeariamodelo.com",
                            senha_hash=gerar_hash_senha("dono123"),
                            perfil="dono",
                        ),
                        Usuario(
                            barbearia_id=barbearia.id,
                            barbeiro_id=b1.id,
                            nome="Carlos Silva",
                            email="carlos@barbeariamodelo.com",
                            senha_hash=gerar_hash_senha("barbeiro123"),
                            perfil="barbeiro",
                        ),
                    ]
                )

                db.add_all(
                    [
                        Servico(barbearia_id=barbearia.id, nome="Corte Masculino", duracao_minutos=30, preco=Decimal("45.00")),
                        Servico(barbearia_id=barbearia.id, nome="Barba Completa", duracao_minutos=30, preco=Decimal("35.00")),
                        Servico(barbearia_id=barbearia.id, nome="Combo Corte + Barba", duracao_minutos=60, preco=Decimal("70.00")),
                        Servico(barbearia_id=barbearia.id, nome="Sobrancelha na Navalha", duracao_minutos=15, preco=Decimal("15.00")),
                    ]
                )

        db.commit()
        print("Seed concluído com sucesso!")
        print("  Super Admin: [SUPERADMIN_EMAIL no .env] / [SUPERADMIN_PASSWORD no .env]")
        if seed_demo:
            print("  Modo DEMO ativo (SEED_DEMO=true):")
            print("    Dono:     dono@barbeariamodelo.com / dono123")
            print("    Barbeiro: carlos@barbeariamodelo.com / barbeiro123")
        else:
            print("  Modo PRODUÇÃO (SEED_DEMO=false): Barbearia Modelo não criada.")


if __name__ == "__main__":
    rodar_seed()
