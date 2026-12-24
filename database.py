import os
from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

load_dotenv()

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://barber:barber123@localhost:5433/barber_ai",
)

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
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
