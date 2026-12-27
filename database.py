import os
from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

load_dotenv()

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://barber:barber123@localhost:5433/barber_ai",
)

_engine_kwargs: dict = {"pool_pre_ping": True}
if not DATABASE_URL.startswith("sqlite"):
    _engine_kwargs.update(
        {
            "pool_size": int(os.getenv("DB_POOL_SIZE", "10")),
            "max_overflow": int(os.getenv("DB_MAX_OVERFLOW", "20")),
            "pool_recycle": 1800,
        }
    )

engine = create_engine(DATABASE_URL, **_engine_kwargs)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    import models  # noqa: F401

    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS btree_gist;"))

    Base.metadata.create_all(bind=engine)

    # Garante que um mesmo barbeiro nunca tenha dois agendamentos confirmados sobrepostos
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_constraint WHERE conname = 'uq_agendamento_sem_conflito'
                    ) THEN
                        ALTER TABLE agendamentos
                        ADD CONSTRAINT uq_agendamento_sem_conflito
                        EXCLUDE USING gist (
                            barbeiro_id WITH =,
                            tsrange(inicio_em, fim_em, '[)') WITH &&
                        )
                        WHERE (status = 'confirmado');
                    END IF;
                END $$;
                """
            )
        )

    # Migração idempotente das colunas de provedor WhatsApp (Evolution / Meta Cloud API)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                ALTER TABLE barbearias ADD COLUMN IF NOT EXISTS whatsapp_provider VARCHAR(20) NOT NULL DEFAULT 'evolution';
                ALTER TABLE barbearias ADD COLUMN IF NOT EXISTS meta_phone_number_id VARCHAR(80);
                ALTER TABLE barbearias ADD COLUMN IF NOT EXISTS meta_waba_id VARCHAR(80);
                ALTER TABLE barbearias ADD COLUMN IF NOT EXISTS meta_access_token_enc TEXT;
                ALTER TABLE barbearias ADD COLUMN IF NOT EXISTS meta_template_lembrete VARCHAR(120);
                ALTER TABLE barbearias ADD COLUMN IF NOT EXISTS meta_template_idioma VARCHAR(20) NOT NULL DEFAULT 'pt_BR';
                CREATE UNIQUE INDEX IF NOT EXISTS ix_barbearias_meta_phone_number_id
                    ON barbearias (meta_phone_number_id)
                    WHERE meta_phone_number_id IS NOT NULL;
                CREATE INDEX IF NOT EXISTS ix_agendamentos_tenant_status_inicio
                    ON agendamentos (barbearia_id, status, inicio_em);
                CREATE INDEX IF NOT EXISTS ix_agendamentos_lembretes_pendentes
                    ON agendamentos (barbearia_id, status, lembrete_enviado, inicio_em);
                CREATE INDEX IF NOT EXISTS ix_barbeiros_tenant_ativo
                    ON barbeiros (barbearia_id, ativo);
                CREATE INDEX IF NOT EXISTS ix_servicos_tenant_ativo
                    ON servicos (barbearia_id, ativo);
                """
            )
        )
