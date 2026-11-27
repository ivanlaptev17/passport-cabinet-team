"""Отпуска и дни рождения сотрудников.

Раздел для Директора, Ответственного и Администратора ОО: смотрят и заполняют.
Министерство смотрит, администратор системы может всё. Строки — все сотрудники
из кадрового состава, к ним добавлены отпуска, замы и дата рождения.

Дни рождения выводятся в календаре директора. Чтобы не пересчитывать их на каждое
открытие календаря, список на месяц кэшируется в Redis по организации и сбрасывается,
когда кто-то меняет дату рождения.
"""

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel

from app.api import redis_client
from app.api.database.db import get_connection
from app.api.permissions import (
    ORG_TASK_SUPERVISOR_ROLES,
    get_user_memberships,
    has_global_full_access,
    has_global_readonly_access,
    has_global_view_access,
    scoped_org_ids,
)
from app.api.security import get_current_user
from app.api.utils.clock import today

router = APIRouter(prefix="/data", tags=["staff-calendar"])

BIRTHDAYS_TTL = 24 * 60 * 60
MAX_TEXT = 2000


class StaffCalendarUpdate(BaseModel):
    birth_date: Optional[date] = None
    clear_birth_date: bool = False


class EmployeeVacationInput(BaseModel):
    starts_on: date
    ends_on: date
    deputy_fio: str


def _birthdays_key(organization_id: int, month: int) -> str:
    return f"birthdays:{organization_id}:{month}"


async def _supervised_org_ids(current_user: dict, conn) -> list[int]:
    memberships = await get_user_memberships(current_user["id"], conn)
    return [m["organization_id"] for m in memberships if m["org_role_code"] in ORG_TASK_SUPERVISOR_ROLES]


async def _visible_org_ids(current_user: dict, conn) -> list[int] | None:
    """Организации, чьи отпуска и дни рождения пользователь видит. None — все."""
    scoped = await scoped_org_ids(current_user, conn)
    if has_global_view_access(current_user):
        return scoped
    supervised = set(await _supervised_org_ids(current_user, conn))
    return [org_id for org_id in scoped if org_id in supervised]


_SELECT = """
    SELECT
        e.id,
        e.organization_id,
        o.name AS organization,
        e.last_name,
        e.first_name,
        e.middle_name,
        e.fio,
        p.name AS position,
        c.code AS category_code,
        e.contacts,
        e.vacations AS legacy_vacations,
        e.deputies AS legacy_deputies,
        e.birth_date
    FROM employees e
    JOIN organizations o ON o.id = e.organization_id
    LEFT JOIN employee_positions ep ON ep.employee_id = e.id
    LEFT JOIN positions p ON p.id = ep.position_id
    LEFT JOIN categories c ON c.id = p.category_id
"""


@router.get("/staff-calendar")
async def list_staff_calendar(
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    org_ids = await _visible_org_ids(current_user, conn)
    if org_ids is not None and not org_ids:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Раздел доступен Директору, Ответственному и Администратору ОО",
        )

    rows = await conn.fetch(
        f"""
        {_SELECT}
        WHERE ($1::bigint[] IS NULL OR e.organization_id = ANY($1))
        ORDER BY e.last_name NULLS LAST, e.first_name, e.id
        """,
        org_ids,
    )
    employee_ids = [row["id"] for row in rows]
    vacations: dict[int, list[dict]] = {}
    if employee_ids:
        vacation_rows = await conn.fetch(
            """
            SELECT id, employee_id, starts_on, ends_on, deputy_fio
            FROM employee_vacations
            WHERE employee_id = ANY($1::bigint[])
            ORDER BY starts_on, id
            """,
            employee_ids,
        )
        for vacation in vacation_rows:
            vacations.setdefault(vacation["employee_id"], []).append(dict(vacation))
    return {
        "can_edit": not has_global_readonly_access(current_user),
        "employees": [
            {**dict(row), "vacations": vacations.get(row["id"], [])}
            for row in rows
        ],
    }


async def _editable_employee(employee_id: int, current_user: dict, conn):
    employee = await conn.fetchrow(
        "SELECT id, organization_id FROM employees WHERE id = $1",
        employee_id,
    )
    if employee is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Сотрудник не найден")
    if has_global_readonly_access(current_user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Read-only role")
    if not has_global_full_access(current_user):
        if employee["organization_id"] not in await _supervised_org_ids(current_user, conn):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Заполнять раздел может Директор, Ответственный или Администратор ОО",
            )
    return employee


def _validate_vacation(payload: EmployeeVacationInput) -> str:
    deputy = payload.deputy_fio.strip()
    if payload.ends_on < payload.starts_on:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Отпуск заканчивается раньше, чем начинается")
    if not deputy:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Укажите ФИО замещающего")
    if len(deputy) > MAX_TEXT:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Слишком длинное ФИО замещающего")
    return deputy


@router.put("/staff-calendar/{employee_id}")
async def update_staff_calendar(
    employee_id: int,
    payload: StaffCalendarUpdate,
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    employee = await _editable_employee(employee_id, current_user, conn)
    employee = await conn.fetchrow(
        "SELECT id, organization_id, birth_date FROM employees WHERE id = $1",
        employee_id,
    )

    updates: dict[str, object] = {}
    if payload.clear_birth_date:
        updates["birth_date"] = None
    elif payload.birth_date is not None:
        if payload.birth_date > today() or payload.birth_date.year < 1900:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Проверьте дату рождения")
        updates["birth_date"] = payload.birth_date

    if updates:
        # имена колонок — только из фиксированного набора выше
        columns = list(updates)
        assignments = ", ".join(f"{col} = ${i + 2}" for i, col in enumerate(columns))
        await conn.execute(
            f"UPDATE employees SET {assignments} WHERE id = $1",
            employee_id, *[updates[c] for c in columns],
        )

    if "birth_date" in updates:
        # кэш именинников месяца: старой даты (ушёл из месяца) и новой (появился)
        months = {d.month for d in (employee["birth_date"], updates["birth_date"]) if d}
        for month in months:
            await redis_client.cache_drop(_birthdays_key(employee["organization_id"], month))

    return await _staff_calendar_employee(conn, employee_id)


async def _staff_calendar_employee(conn, employee_id: int) -> dict:
    row = await conn.fetchrow(f"{_SELECT} WHERE e.id = $1", employee_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Сотрудник не найден")
    vacations = await conn.fetch(
        """
        SELECT id, employee_id, starts_on, ends_on, deputy_fio
        FROM employee_vacations
        WHERE employee_id = $1
        ORDER BY starts_on, id
        """,
        employee_id,
    )
    return {**dict(row), "vacations": [dict(vacation) for vacation in vacations]}


@router.post("/staff-calendar/{employee_id}/vacations", status_code=status.HTTP_201_CREATED)
async def create_employee_vacation(
    employee_id: int,
    payload: EmployeeVacationInput,
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    await _editable_employee(employee_id, current_user, conn)
    deputy_fio = _validate_vacation(payload)
    vacation_id = await conn.fetchval(
        """
        INSERT INTO employee_vacations (employee_id, starts_on, ends_on, deputy_fio)
        VALUES ($1, $2, $3, $4)
        RETURNING id
        """,
        employee_id, payload.starts_on, payload.ends_on, deputy_fio,
    )
    return await conn.fetchrow(
        """
        SELECT id, employee_id, starts_on, ends_on, deputy_fio
        FROM employee_vacations WHERE id = $1
        """,
        vacation_id,
    )


@router.put("/staff-calendar/vacations/{vacation_id}")
async def update_employee_vacation(
    vacation_id: int,
    payload: EmployeeVacationInput,
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    vacation = await conn.fetchrow(
        "SELECT id, employee_id FROM employee_vacations WHERE id = $1",
        vacation_id,
    )
    if vacation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Отпуск не найден")
    await _editable_employee(vacation["employee_id"], current_user, conn)
    deputy_fio = _validate_vacation(payload)
    row = await conn.fetchrow(
        """
        UPDATE employee_vacations
        SET starts_on = $2, ends_on = $3, deputy_fio = $4
        WHERE id = $1
        RETURNING id, employee_id, starts_on, ends_on, deputy_fio
        """,
        vacation_id, payload.starts_on, payload.ends_on, deputy_fio,
    )
    return dict(row)


@router.delete("/staff-calendar/vacations/{vacation_id}")
async def delete_employee_vacation(
    vacation_id: int,
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    vacation = await conn.fetchrow(
        "SELECT id, employee_id FROM employee_vacations WHERE id = $1",
        vacation_id,
    )
    if vacation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Отпуск не найден")
    await _editable_employee(vacation["employee_id"], current_user, conn)
    await conn.execute("DELETE FROM employee_vacations WHERE id = $1", vacation_id)
    return {"ok": True}


@router.get("/birthdays")
async def list_birthdays(
    month: int = Query(..., ge=1, le=12),
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    """Именинники месяца для календаря. Только по выбранной организации:
    сводка по всем школам сразу в календаре директора не нужна."""
    org_ids = await _visible_org_ids(current_user, conn)
    if not org_ids:
        return []

    result: list[dict] = []
    for org_id in org_ids:
        key = _birthdays_key(org_id, month)
        cached = await redis_client.cache_get(key)
        if cached is None:
            rows = await conn.fetch(
                """
                SELECT id AS employee_id, organization_id, last_name, first_name, middle_name, birth_date
                FROM employees
                WHERE organization_id = $1
                  AND birth_date IS NOT NULL
                  AND EXTRACT(MONTH FROM birth_date) = $2
                ORDER BY EXTRACT(DAY FROM birth_date), last_name
                """,
                org_id, month,
            )
            cached = jsonable_encoder([dict(r) for r in rows])
            await redis_client.cache_set(key, cached, ttl=BIRTHDAYS_TTL)
        result.extend(cached)

    return sorted(result, key=lambda b: (b["birth_date"][5:], b.get("last_name") or ""))
