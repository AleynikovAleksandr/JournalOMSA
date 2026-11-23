from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.interfaces.repositories import UnitOfWork
from app.models.notification import Notification, PushSubscription
from app.schemas.responses import NotificationOut
from app.schemas.settings import Portal, Settings
from core.clock import Clock
from database.session import Database

logger = logging.getLogger(__name__)
PUSH_LOCK_ID = 7_310_002


class PushUnitOfWork(UnitOfWork, Protocol):
    session: Session

    def close(self) -> None: ...


@dataclass(frozen=True, slots=True)
class PushMessage:
    endpoint: str
    p256dh: str
    auth: str
    payload: str


class PushSender(Protocol):
    def send(self, message: PushMessage) -> None: ...


class PushSendError(Exception):
    def __init__(self, status_code: int | None, error_type: str) -> None:
        super().__init__(error_type)
        self.status_code = status_code
        self.error_type = error_type


class WebPushSender:
    def __init__(self, settings: Settings, sender: Callable[..., Any] | None = None) -> None:
        if sender is None:
            from pywebpush import webpush

            sender = webpush
        self._sender = sender
        self._private_key = settings.web_push_private_key
        self._subject = settings.web_push_subject or settings.origins_for(Portal.WEB)[0]

    def send(self, message: PushMessage) -> None:
        try:
            self._sender(
                subscription_info={
                    "endpoint": message.endpoint,
                    "keys": {"p256dh": message.p256dh, "auth": message.auth},
                },
                data=message.payload,
                vapid_private_key=self._private_key,
                vapid_claims={"sub": self._subject},
                ttl=3600,
                timeout=4,
            )
        except Exception as exc:
            status_code = getattr(getattr(exc, "response", None), "status_code", None)
            raise PushSendError(status_code, type(exc).__name__) from exc


class PushDeliveryService:
    batch_size = 50
    sender_concurrency = 10

    def __init__(
        self,
        *,
        settings: Settings,
        database: Database,
        unit_of_work_factory: Callable[[], PushUnitOfWork],
        clock: Clock,
        sender: PushSender,
    ) -> None:
        self._settings = settings
        self._database = database
        self._unit_of_work_factory = unit_of_work_factory
        self._clock = clock
        self._sender = sender

    def send_due(self) -> int:
        if not self._settings.web_push_private_key or not self._settings.web_push_public_key:
            return 0

        uow = self._unit_of_work_factory()
        sent = 0
        try:
            if self._database.dialect == "postgresql":
                locked = uow.session.scalar(text("SELECT pg_try_advisory_xact_lock(:id)"), {"id": PUSH_LOCK_ID})
                if not locked:
                    return 0

            now = self._clock.now()
            deliveries = uow.push.due(now, limit=self.batch_size)
            if not deliveries:
                return 0

            messages = {
                (notification.id, subscription.id): (
                    notification,
                    subscription,
                    PushMessage(
                        endpoint=subscription.endpoint,
                        p256dh=subscription.p256dh,
                        auth=subscription.auth,
                        payload=json.dumps(
                            NotificationOut.of(notification).model_dump(mode="json"),
                            ensure_ascii=False,
                        ),
                    ),
                )
                for notification, subscription in deliveries
            }
            worker_count = min(self.sender_concurrency, len(messages))
            with ThreadPoolExecutor(max_workers=worker_count) as executor:
                futures = {
                    executor.submit(self._sender.send, item[2]): item
                    for item in messages.values()
                }
                for future in as_completed(futures):
                    notification, subscription, _message = futures[future]
                    try:
                        future.result()
                    except PushSendError as exc:
                        if exc.status_code in (404, 410):
                            uow.push.delete(subscription)
                            continue
                        logger.warning(
                            "Web Push не принят для уведомления %s: HTTP %s (%s)",
                            notification.id,
                            exc.status_code,
                            exc.error_type,
                        )
                    else:
                        uow.push.mark_delivered(notification, subscription, now)
                        sent += 1

            uow.commit()
            return sent
        except Exception:
            uow.rollback()
            raise
        finally:
            uow.close()
