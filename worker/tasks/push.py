"""Отправка ожидающих системных уведомлений через pywebpush."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from worker.celery_app import celery_app
from worker.services.runtime import WorkerRuntime, get_runtime
from worker.services.push_delivery import WebPushSender


def send_due_push(runtime: WorkerRuntime, *, sender: Callable[..., Any] | None = None) -> int:
    transport = WebPushSender(runtime.settings, sender)
    return runtime.push_delivery_service(transport).send_due()


@celery_app.task(name="notifications.send_due_push")
def send_due_push_task() -> int:
    return get_runtime().push_delivery_service().send_due()
