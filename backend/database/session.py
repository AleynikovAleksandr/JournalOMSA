from __future__ import annotations

import importlib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Protocol

from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import Engine, MetaData, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.schemas.settings import Settings

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


db = SQLAlchemy(model_class=Base)


class EngineCustomizer(Protocol):
    def matches(self, url: str) -> bool: ...
    def engine_options(self, settings: Settings) -> dict[str, Any]: ...
    def configure(self, engine: Engine) -> None: ...


_customizers: list[EngineCustomizer] = []


def register_engine_customizer(customizer: EngineCustomizer) -> None:
    if all(type(item) is not type(customizer) for item in _customizers):
        _customizers.append(customizer)


def configure_flask_database(flask_app: Flask, settings: Settings) -> None:
    url = settings.sqlalchemy_url
    customizer = next((item for item in _customizers if item.matches(url)), None)
    flask_app.config["SQLALCHEMY_DATABASE_URI"] = url
    flask_app.config["SQLALCHEMY_ENGINE_OPTIONS"] = (
        customizer.engine_options(settings)
        if customizer is not None
        else {
            "pool_size": settings.db_pool_size,
            "max_overflow": settings.db_max_overflow,
            "pool_pre_ping": True,
            "pool_recycle": settings.db_pool_recycle,
        }
    )
    flask_app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    db.init_app(flask_app)
    if customizer is not None:
        with flask_app.app_context():
            customizer.configure(db.engine)


class Database:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self._factory = sessionmaker(bind=engine, expire_on_commit=True, autoflush=True)

    @classmethod
    def from_flask_app(cls, flask_app: Flask) -> Database:
        with flask_app.app_context():
            return cls(db.engine)

    def new_session(self) -> Session:
        return self._factory()

    @contextmanager
    def session(self) -> Iterator[Session]:
        session = self._factory()
        try:
            yield session
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    @property
    def dialect(self) -> str:
        return self.engine.dialect.name

    def create_all(self) -> None:
        importlib.import_module("app.models.registry")

        with self.engine.begin() as connection:
            if self.dialect == "postgresql":
                connection.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": 7_310_001})
            Base.metadata.create_all(connection)
            self._ensure_user_group_columns(connection)

    @staticmethod
    def _ensure_user_group_columns(connection) -> None:
        tables = set(inspect(connection).get_table_names())
        if "TUserGroups" not in tables:
            return
        columns = {column["name"] for column in inspect(connection).get_columns("TUserGroups")}
        if "is_deleted" not in columns:
            table_name = connection.dialect.identifier_preparer.quote("TUserGroups")
            column_name = connection.dialect.identifier_preparer.quote("is_deleted")
            connection.execute(
                text(f"ALTER TABLE {table_name} ADD COLUMN {column_name} BOOLEAN NOT NULL DEFAULT false")
            )


def create_database_app(settings: Settings) -> Flask:
    flask_app = Flask("omsa_ledger_db", root_path=str(Path(__file__).resolve().parent))
    configure_flask_database(flask_app, settings)
    return flask_app
