"""Хранение единой настройки интервала уведомлений."""

from __future__ import annotations

from app.models.notification import NotificationDeliverySettings
from app.repositories.base import SqlRepository


class NotificationSettingsRepository(SqlRepository):
    def get(self) -> NotificationDeliverySettings | None:
        return self._session.get(NotificationDeliverySettings, 1)

    def add(self, settings: NotificationDeliverySettings) -> None:
        self._session.add(settings)
