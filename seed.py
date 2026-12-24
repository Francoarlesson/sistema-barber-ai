from decimal import Decimal

from auth import gerar_hash_senha
from database import SessionLocal, init_db
from models import Barbearia, Barbeiro, Servico, Usuario


def rodar_seed() -> None:
    init_db()
    with SessionLocal() as db:
        if not db.query(Usuario).filter_by(email="admin@barberai.com").first():
            db.add(
                Usuario(
                    nome="Super Admin",
                    email="admin@barberai.com",
                    senha_hash=gerar_hash_senha("admin123"),
                    perfil="superadmin",
                )
            )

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
        print("  Super Admin: admin@barberai.com / admin123")
        print("  Dono:        dono@barbeariamodelo.com / dono123")
        print("  Barbeiro:    carlos@barbeariamodelo.com / barbeiro123")


if __name__ == "__main__":
    rodar_seed()
