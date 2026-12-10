import os
from pathlib import Path

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

def normalize_database_url(url: str) -> str:
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


DATABASE_URL = normalize_database_url(os.getenv("DATABASE_URL", "sqlite:///./shifts.db"))
if DATABASE_URL.startswith("postgresql+"):
    engine = create_engine(DATABASE_URL, pool_pre_ping=True)
else:
    engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def initialize_database():
    Base.metadata.create_all(engine)
    store_columns = {column["name"] for column in inspect(engine).get_columns("stores")}
    if "pay_rate" not in store_columns:
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE stores ADD COLUMN pay_rate INTEGER NOT NULL DEFAULT 5000"))
    columns = {column["name"] for column in inspect(engine).get_columns("ledger_entries")}
    if "is_written_off" not in columns:
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE ledger_entries ADD COLUMN is_written_off BOOLEAN NOT NULL DEFAULT FALSE"))


def get_db():
    with Session(engine) as db:
        yield db
