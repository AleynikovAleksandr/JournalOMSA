"""Настройки панели управления."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response, status

from app.api.deps import ContainerDep, PrincipalDep, UowDep, form
from app.schemas.responses import IdName
from app.web.forms import CategoryForm, CsrfOnlyForm, NotificationIntervalForm

router = APIRouter(prefix="/admin/settings", tags=["Настройки панели управления"])


@router.get("")
def get_settings(principal: PrincipalDep, container: ContainerDep, uow: UowDep):
    service = container.admin_settings_service(uow, principal)
    return {
        "interval_seconds": service.interval_seconds(),
        "categories": [
            {"id": item.id, "name": item.name, "is_system": item.is_system}
            for item in service.categories()
        ],
    }


@router.get("/categories", response_model=list[IdName])
def categories(principal: PrincipalDep, container: ContainerDep, uow: UowDep):
    return [
        IdName(id=item.id, name=item.name)
        for item in container.admin_settings_service(uow, principal).categories()
    ]


@router.put("/notifications")
def save_notification_interval(
    principal: PrincipalDep,
    container: ContainerDep,
    uow: UowDep,
    data: Annotated[dict[str, Any], Depends(form(NotificationIntervalForm))],
):
    seconds = container.admin_settings_service(uow, principal).save_interval(data["interval_seconds"])
    return {"interval_seconds": seconds}


@router.post("/categories", response_model=IdName, status_code=status.HTTP_201_CREATED)
def add_category(
    principal: PrincipalDep,
    container: ContainerDep,
    uow: UowDep,
    data: Annotated[dict[str, Any], Depends(form(CategoryForm))],
):
    category = container.admin_settings_service(uow, principal).add_category(data["name"])
    return IdName(id=category.id, name=category.name)


@router.delete(
    "/categories/{category_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(form(CsrfOnlyForm))],
)
def delete_category(category_id: int, principal: PrincipalDep, container: ContainerDep, uow: UowDep):
    container.admin_settings_service(uow, principal).delete_category(category_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
