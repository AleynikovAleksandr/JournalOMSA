"""Настройки общего интервала уведомлений и категорий аттестуемых."""

from __future__ import annotations

from app.interfaces.repositories import UnitOfWork
from app.models.notification import DEFAULT_NOTIFICATION_INTERVAL_SECONDS, NotificationDeliverySettings
from app.models.references import Category
from app.schemas.responses import Conflict, NotFound, PermissionDenied, ValidationFailed
from app.schemas.settings import Portal
from app.services.access_control.access import AccessPolicy
from app.services.access_control.principal import Principal


class AdminSettingsService:
    def __init__(self, uow: UnitOfWork, principal: Principal, policy: AccessPolicy, portal: Portal) -> None:
        self._uow = uow
        self._principal = principal
        self._policy = policy
        self._portal = portal

    def _require(self) -> None:
        if self._portal is not Portal.ADMIN:
            raise PermissionDenied("Настройки доступны только в панели управления")
        self._policy.require(self._principal, "users", "manage", "Недостаточно прав для управления настройками")

    def interval_seconds(self) -> int:
        self._require()
        settings = self._uow.notification_settings.get()
        return DEFAULT_NOTIFICATION_INTERVAL_SECONDS if settings is None else settings.interval_seconds

    def categories(self) -> list[Category]:
        self._require()
        return self._uow.references.categories()

    def save_interval(self, interval_seconds: int) -> int:
        self._require()
        if not 0 <= interval_seconds <= 86399:
            raise ValidationFailed("Интервал должен быть от 00:00:00 до 23:59:59")
        settings = self._uow.notification_settings.get()
        if settings is None:
            settings = NotificationDeliverySettings(id=1, interval_seconds=interval_seconds)
            self._uow.notification_settings.add(settings)
        else:
            settings.interval_seconds = interval_seconds
        self._uow.commit()
        return settings.interval_seconds

    def add_category(self, name: str) -> Category:
        self._require()
        normalized_name = name.strip()
        if not normalized_name or len(normalized_name) > 100:
            raise ValidationFailed("Название категории должно содержать от 1 до 100 символов")
        if self._uow.references.category_name_taken(normalized_name):
            raise Conflict("Категория с таким названием уже существует")
        category = Category(name=normalized_name)
        self._uow.references.add_category(category)
        self._uow.flush()
        self._uow.commit()
        return category

    def delete_category(self, category_id: int) -> None:
        self._require()
        category = self._uow.references.category(category_id)
        if category is None:
            raise NotFound("Категория не найдена")
        if category.is_system:
            raise Conflict("Нельзя удалить системную категорию")
        if self._uow.references.category_is_used(category_id):
            raise Conflict("Нельзя удалить категорию, которая используется в журнале")
        if self._uow.references.category_count() <= 1:
            raise Conflict("В справочнике должна остаться хотя бы одна категория")
        self._uow.references.delete_category(category)
        self._uow.commit()
