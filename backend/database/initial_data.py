from __future__ import annotations

import logging
import sys
from collections.abc import Iterable
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models.notification import DEFAULT_NOTIFICATION_INTERVAL_SECONDS, NotificationDeliverySettings
from app.models.organization import Organization
from app.models.references import BUILTIN_CATEGORY_NAMES, Category, Solution, TypeCheck
from app.models.user import User, UserGroup
from app.schemas.settings import Settings
from app.services.access_control.principal import ADMIN_GROUP_NAME, SYSTEM_ADMIN_FIO
from app.services.access_control.rights import ADMIN_DEFAULT_RIGHTS, FULL_RIGHTS, format_rules
from core.clock import SystemClock, truncate_to_ms
from core.config import get_settings
from core.logging import configure_logging
from core.security.passwords import Argon2PasswordHasher
from database.session import Database, create_database_app

logger = logging.getLogger("omsa.initial_data")

CATEGORIES = BUILTIN_CATEGORY_NAMES
TYPE_CHECKS = ("ПФО", "Физо", "ЗУН")
SOLUTIONS = (("Готов", True), ("В процессе", False))
STARTUP_USER_GROUPS = (
    (ADMIN_GROUP_NAME, False),
    ("Архив (уволенные)", True),
)
ADVISORY_LOCK_ID = 7_310_001
ORGANIZATIONS_FILE = Path(__file__).resolve().parent / "data_collection" / "Org_Data.xlsx"
ORGANIZATION_COLUMNS = ("Наименование", "Адрес", "Телефон", "Контактное лицо", "e-mail")


class InitialDataSeeder:
    def __init__(self, session: Session) -> None:
        self.session = session

    def _add_missing(self, model: type, rows: Iterable[dict[str, object]]) -> None:
        existing = set(self.session.scalars(select(model.name)))
        for row in rows:
            name = str(row["name"])
            if name not in existing:
                self.session.add(model(**row))
                existing.add(name)

    def seed_references(
        self,
        *,
        user_groups: tuple[tuple[str, bool], ...] = STARTUP_USER_GROUPS,
    ) -> None:
        if self.session.scalar(select(Category.id).limit(1)) is None:
            self._add_missing(Category, ({"name": name, "is_system": True} for name in CATEGORIES))
        for category in self.session.scalars(select(Category).where(Category.name.in_(CATEGORIES))):
            category.is_system = True
        self._add_missing(TypeCheck, ({"name": name} for name in TYPE_CHECKS))
        self._add_missing(Solution, ({"name": name, "is_final": is_final} for name, is_final in SOLUTIONS))
        self._add_missing(UserGroup, ({"name": name, "is_archive": is_archive} for name, is_archive in user_groups))
        if self.session.get(NotificationDeliverySettings, 1) is None:
            self.session.add(
                NotificationDeliverySettings(id=1, interval_seconds=DEFAULT_NOTIFICATION_INTERVAL_SECONDS)
            )
        self.session.flush()
        admin_group = self.session.scalar(select(UserGroup).where(UserGroup.name == ADMIN_GROUP_NAME))
        if admin_group is not None and admin_group.rules is None:
            admin_group.rules = format_rules(ADMIN_DEFAULT_RIGHTS)

    def seed_organizations(self, path: Path = ORGANIZATIONS_FILE) -> int:
        import pandas as pd

        frame = pd.read_excel(path, engine="openpyxl", dtype=str, keep_default_na=False)
        missing = set(ORGANIZATION_COLUMNS).difference(frame.columns)
        if missing:
            raise ValueError(f"В {path.name} отсутствуют столбцы: {', '.join(sorted(missing))}")

        unlinked: dict[str, Organization] = {}
        imported: set[str] = set()
        for organization in self.session.scalars(select(Organization).order_by(Organization.id)):
            if organization.import_source:
                imported.add(organization.import_source)
            else:
                unlinked.setdefault(organization.name.strip().casefold(), organization)
        added = 0
        rows = frame.loc[:, list(ORGANIZATION_COLUMNS)].itertuples(index=False, name=None)
        for row_number, values in enumerate(rows, start=2):
            name, address, phone, contact, email = (
                "" if pd.isna(value) else str(value).strip() for value in values
            )
            if not name or name in {"-", "—"}:
                continue
            fields = (name, address, phone, contact, email)
            limits = (150, 150, 50, 150, 100)
            for column, value, limit in zip(ORGANIZATION_COLUMNS, fields, limits, strict=True):
                if len(value) > limit:
                    raise ValueError(f"{path.name}, строка {row_number}: поле «{column}» длиннее {limit} символов")
            key = name.casefold()
            if len(key) > 150:
                raise ValueError(f"{path.name}, строка {row_number}: ключ названия длиннее 150 символов")
            if key in imported:
                continue
            organization = unlinked.pop(key, None)
            if organization is None:
                organization = Organization(
                    name=name,
                    address=address or None,
                    phone=phone or None,
                    contact=contact or None,
                    email=email or None,
                    import_source=key,
                )
                self.session.add(organization)
                added += 1
            else:
                organization.import_source = key
            imported.add(key)
        return added

    def ensure_admin(self, settings: Settings, hasher: Argon2PasswordHasher) -> bool:
        if not settings.admin_login or not settings.admin_password:
            return False
        login = settings.admin_login.strip().lower()
        if self.session.scalar(select(User).where(User.login == login)) is not None:
            return False
        group = self.session.scalar(select(UserGroup).where(UserGroup.name == ADMIN_GROUP_NAME))
        if group is None:
            raise RuntimeError(f"Не найдена группа «{ADMIN_GROUP_NAME}»")
        self.session.add(
            User(
                uuid=uuid4(),
                fio=SYSTEM_ADMIN_FIO,
                login=login,
                password_hash=hasher.hash(settings.admin_password),
                password_changed_at=truncate_to_ms(SystemClock().now()),
                rules=format_rules(FULL_RIGHTS),
                group=group,
                failed_login_attempts=0,
            )
        )
        self.session.flush()
        return True


def seed_reference_data(
    session: Session,
    *,
    user_groups: tuple[tuple[str, bool], ...] = STARTUP_USER_GROUPS,
) -> None:
    InitialDataSeeder(session).seed_references(user_groups=user_groups)


def run(settings: Settings) -> None:
    database = Database.from_flask_app(create_database_app(settings))
    database.create_all()
    hasher = Argon2PasswordHasher(
        time_cost=settings.argon2_time_cost,
        memory_kib=settings.argon2_memory_kib,
        parallelism=settings.argon2_parallelism,
    )
    with database.session() as session:
        if database.dialect == "postgresql":
            session.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": ADVISORY_LOCK_ID})
        seeder = InitialDataSeeder(session)
        seeder.seed_references()
        organizations_added = seeder.seed_organizations()
        created = seeder.ensure_admin(settings, hasher)
        session.commit()
    logger.info(
        "Справочники заполнены, добавлено организаций: %s%s",
        organizations_added,
        ", создан администратор" if created else "",
    )
    database.engine.dispose()


def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level, settings.app_log_dir)
    run(settings)
    return 0


if __name__ == "__main__":
    sys.exit(main())
