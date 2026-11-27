from typing import Any, Optional, List, Literal
from datetime import date, datetime, timezone as _tz
import asyncio
import json as _json
import math

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from app.api.database.db import get_connection
from app.api import redis_client
from app.api.database import db as _db
from app.api.security import get_current_user, get_current_user_for_stream
from app.api.permissions import (
    ORG_MANAGER_ROLES,
    ORG_MEMBER_ROLES,
    require_org_write_access,
    scoped_org_ids,
)


router = APIRouter(prefix="/data", tags=["data"])


# ── Request models ────────────────────────────────────────────────────────────

class EmployeeUpdate(BaseModel):
    fio: Optional[str] = None
    position_id: Optional[int] = None
    contacts: Optional[str] = None


class OrganizationUpdate(BaseModel):
    name: Optional[str] = None
    director_name: Optional[str] = None
    governance_body: Optional[str] = None
    founder: Optional[str] = None


class BuildingUpdate(BaseModel):
    name: Optional[str] = None
    address: Optional[str] = None


class OrganizationDataMutation(BaseModel):
    organization_id: Optional[int] = None
    values: dict[str, Any] = Field(default_factory=dict)


class IncidentCreate(BaseModel):
    organization_id: int
    title: str
    description: Optional[str] = None
    status: str = "OPEN"
    severity: str = "MEDIUM"
    incident_date: Optional[date] = None
    due_at: Optional[datetime] = None
    problem_type_ids: List[int] = []


class IncidentUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    status: Optional[str] = None
    severity: Optional[str] = None
    incident_date: Optional[date] = None
    due_at: Optional[datetime] = None
    problem_type_ids: Optional[List[int]] = None


class IncidentAssigneesUpdate(BaseModel):
    user_ids: List[int] = []


# ── Helpers ───────────────────────────────────────────────────────────────────

def _naive(dt: datetime | None) -> datetime | None:
    """Strip timezone so asyncpg can write to TIMESTAMP WITHOUT TIME ZONE columns."""
    if dt is None or dt.tzinfo is None:
        return dt
    return dt.astimezone(_tz.utc).replace(tzinfo=None)


async def _org_ids_filter(current_user: dict, conn) -> list[int] | None:
    # Логика одна на все разделы — с учётом выбранной организации, см. permissions.scoped_org_ids
    return await scoped_org_ids(current_user, conn)



# ── Read endpoints ────────────────────────────────────────────────────────────

@router.get("/profile")
async def get_profile(
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    row = await conn.fetchrow(
        """
        SELECT
            u.id,
            u.last_name,
            u.first_name,
            u.middle_name,
            u.email,
            u.phone,
            r.name AS role_name,
            COALESCE(org_from_membership.name, org_from_legacy.name) AS organization_name
        FROM users u
        LEFT JOIN roles r ON r.id = u.role_id

        LEFT JOIN LATERAL (
            SELECT om.organization_id
            FROM organization_memberships om
            WHERE om.user_id = u.id
              AND om.is_active = TRUE
            ORDER BY om.organization_id
            LIMIT 1
        ) membership_org ON TRUE
        LEFT JOIN organizations org_from_membership
            ON org_from_membership.id = membership_org.organization_id

        LEFT JOIN LATERAL (
            SELECT ou.organization_id
            FROM organization_users ou
            WHERE ou.user_id = u.id
            ORDER BY ou.organization_id
            LIMIT 1
        ) legacy_org ON TRUE
        LEFT JOIN organizations org_from_legacy
            ON org_from_legacy.id = legacy_org.organization_id

        WHERE u.id = $1
        LIMIT 1
        """,
        current_user["id"],
    )
    return dict(row) if row else {}


@router.get("/positions")
async def list_positions(
    _current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    rows = await conn.fetch(
        """
        SELECT p.id, p.name, c.name AS category, c.code AS category_code
        FROM positions p
        LEFT JOIN categories c ON c.id = p.category_id
        ORDER BY c.code, p.name
        """
    )
    return [dict(r) for r in rows]


@router.get("/finance-categories")
async def list_finance_categories(
    _current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    rows = await conn.fetch("SELECT id, name, code FROM finance_categories ORDER BY name")
    return [dict(row) for row in rows]


@router.get("/employees")
async def list_employees(
    category: Optional[str] = Query(None, description="Category code: ADM, TEACH, TECH"),
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    allowed = await _org_ids_filter(current_user, conn)
    rows = await conn.fetch(
        """
        SELECT
            e.id,
            e.organization_id,
            e.last_name,
            e.first_name,
            e.middle_name,
            e.phone,
            e.contacts,
            e.fio,
            p.id   AS position_id,
            p.name AS position,
            c.id   AS category_id,
            c.name AS category,
            c.code AS category_code,
            o.name AS organization
        FROM employees e
        JOIN organizations o ON o.id = e.organization_id
        LEFT JOIN employee_positions ep ON ep.employee_id = e.id
        LEFT JOIN positions p ON p.id = ep.position_id
        LEFT JOIN categories c ON c.id = p.category_id
        WHERE ($1::TEXT IS NULL OR c.code = $1)
          AND ($2::bigint[] IS NULL OR e.organization_id = ANY($2))
        ORDER BY e.last_name, e.first_name
        """,
        category,
        allowed,
    )
    return [dict(r) for r in rows]


@router.get("/organizations")
async def list_organizations(
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    allowed = await _org_ids_filter(current_user, conn)
    rows = await conn.fetch(
        """
        SELECT o.id, o.name, o.director_name, o.governance_body, o.founder
        FROM organizations o
        WHERE ($1::bigint[] IS NULL OR o.id = ANY($1))
        ORDER BY o.id
        """,
        allowed,
    )
    return [dict(r) for r in rows]


@router.get("/buildings")
async def list_buildings(
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    allowed = await _org_ids_filter(current_user, conn)
    rows = await conn.fetch(
        """
        SELECT
            b.id,
            b.organization_id,
            b.name,
            b.address,
            b.created_at,
            o.name AS organization
        FROM buildings b
        JOIN organizations o ON o.id = b.organization_id
        WHERE ($1::bigint[] IS NULL OR b.organization_id = ANY($1))
        ORDER BY b.organization_id, b.id
        """,
        allowed,
    )
    return [dict(r) for r in rows]


@router.get("/staff-info")
async def list_staff_info(
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    allowed = await _org_ids_filter(current_user, conn)
    rows = await conn.fetch(
        """
        SELECT si.id, si.organization_id, o.name AS organization,
               si.attribute, si.value, si.real_value, si.is_filled
        FROM staff_general_infos si
        JOIN organizations o ON o.id = si.organization_id
        WHERE ($1::bigint[] IS NULL OR si.organization_id = ANY($1))
        ORDER BY si.organization_id, si.id
        """,
        allowed,
    )
    return [dict(r) for r in rows]


@router.get("/finance")
async def list_finance(
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    allowed = await _org_ids_filter(current_user, conn)
    rows = await conn.fetch(
        """
        SELECT fr.id, fr.organization_id, o.name AS organization,
               fr.section_code, fr.attribute, fr.value, fr.is_filled
        FROM finance_records fr
        JOIN organizations o ON o.id = fr.organization_id
        WHERE ($1::bigint[] IS NULL OR fr.organization_id = ANY($1))
        ORDER BY fr.organization_id, fr.section_code, fr.id
        """,
        allowed,
    )
    return [dict(r) for r in rows]


@router.get("/subsidies")
async def list_subsidies(
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    allowed = await _org_ids_filter(current_user, conn)
    rows = await conn.fetch(
        """
        SELECT s.id, s.organization_id, o.name AS organization,
               s.name, s.amount
        FROM subsidies s
        JOIN organizations o ON o.id = s.organization_id
        WHERE ($1::bigint[] IS NULL OR s.organization_id = ANY($1))
        ORDER BY s.organization_id, s.id
        """,
        allowed,
    )
    return [dict(r) for r in rows]


@router.get("/contracts")
async def list_contracts(
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    allowed = await _org_ids_filter(current_user, conn)
    rows = await conn.fetch(
        """
        SELECT c.id, c.organization_id, o.name AS organization,
               c.name, c.link
        FROM contracts c
        JOIN organizations o ON o.id = c.organization_id
        WHERE ($1::bigint[] IS NULL OR c.organization_id = ANY($1))
        ORDER BY c.organization_id, c.id
        """,
        allowed,
    )
    return [dict(r) for r in rows]


@router.get("/finance-summary")
async def finance_summary(
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    allowed = await _org_ids_filter(current_user, conn)
    expenses = await conn.fetchval(
        "SELECT COALESCE(SUM(value), 0) FROM finance_records WHERE ($1::bigint[] IS NULL OR organization_id = ANY($1))",
        allowed,
    )
    budget = await conn.fetchval(
        "SELECT COALESCE(SUM(amount), 0) FROM subsidies WHERE ($1::bigint[] IS NULL OR organization_id = ANY($1))",
        allowed,
    )
    return {
        "budget": float(budget),
        "expenses": float(expenses),
        "remainder": float(budget) - float(expenses),
    }


@router.get("/contingent")
async def list_contingent(
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    allowed = await _org_ids_filter(current_user, conn)
    rows = await conn.fetch(
        """
        SELECT sc.id, sc.organization_id, o.name AS organization,
               sc.attribute, sc.value, sc.is_filled
        FROM student_contingents sc
        JOIN organizations o ON o.id = sc.organization_id
        WHERE ($1::bigint[] IS NULL OR sc.organization_id = ANY($1))
        ORDER BY sc.organization_id, sc.id
        """,
        allowed,
    )
    return [dict(r) for r in rows]


@router.get("/classes")
async def list_classes(
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    allowed = await _org_ids_filter(current_user, conn)
    rows = await conn.fetch(
        """
        SELECT sc.id, sc.organization_id, o.name AS organization,
               sc.name, gl.number AS grade_level, sc.student_count
        FROM school_classes sc
        JOIN organizations o ON o.id = sc.organization_id
        LEFT JOIN grade_levels gl ON gl.id = sc.grade_level_id
        WHERE ($1::bigint[] IS NULL OR sc.organization_id = ANY($1))
        ORDER BY sc.organization_id, gl.number, sc.name
        """,
        allowed,
    )
    return [dict(r) for r in rows]


@router.get("/parallels")
async def list_parallels(
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    allowed = await _org_ids_filter(current_user, conn)
    rows = await conn.fetch(
        """
        SELECT gpc.id, gpc.organization_id, o.name AS organization,
               gpc.title, gpc.values, gpc.is_filled
        FROM grade_parallel_counts gpc
        JOIN organizations o ON o.id = gpc.organization_id
        WHERE ($1::bigint[] IS NULL OR gpc.organization_id = ANY($1))
        ORDER BY gpc.organization_id, gpc.id
        """,
        allowed,
    )
    return [dict(r) for r in rows]


@router.get("/education")
async def list_education(
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    allowed = await _org_ids_filter(current_user, conn)
    rows = await conn.fetch(
        """
        SELECT ea.id, ea.organization_id, o.name AS organization,
               eat.name AS activity_type, ea.attribute, ea.value,
               ea.is_filled, ea.is_heading, ea.item_order
        FROM education_activities ea
        JOIN organizations o ON o.id = ea.organization_id
        LEFT JOIN education_activity_types eat ON eat.id = ea.type_id
        WHERE ($1::bigint[] IS NULL OR ea.organization_id = ANY($1))
        ORDER BY ea.organization_id, eat.name, ea.item_order, ea.id
        """,
        allowed,
    )
    return [dict(r) for r in rows]

_INCIDENT_STATUS_ORDER = "CASE i.status WHEN 'OPEN' THEN 0 WHEN 'IN_PROGRESS' THEN 1 WHEN 'RESOLVED' THEN 2 ELSE 3 END"
_INCIDENT_SEVERITY_ORDER = "CASE i.severity WHEN 'HIGH' THEN 0 WHEN 'MEDIUM' THEN 1 WHEN 'LOW' THEN 2 ELSE 3 END"

_INCIDENT_SELECT = """
    SELECT
        i.id,
        i.organization_id,
        o.name AS organization,
        i.title,
        i.description,
        i.status,
        i.severity,
        i.incident_date,
        i.due_at,
        i.created_by_user_id,
        cu.last_name AS creator_last_name,
        cu.first_name AS creator_first_name,
        i.created_at,
        i.updated_at,
        COALESCE(
            jsonb_agg(DISTINCT jsonb_build_object('id', au.id, 'last_name', au.last_name, 'first_name', au.first_name))
            FILTER (WHERE au.id IS NOT NULL),
            '[]'
        ) AS assignees,
        COALESCE(
            jsonb_agg(DISTINCT jsonb_build_object('id', pt.id, 'name', pt.name, 'code', pt.code))
            FILTER (WHERE pt.id IS NOT NULL),
            '[]'
        ) AS problem_types
    FROM incidents i
    JOIN organizations o ON o.id = i.organization_id
    LEFT JOIN users cu ON cu.id = i.created_by_user_id
    LEFT JOIN incident_assignees ia ON ia.incident_id = i.id
    LEFT JOIN users au ON au.id = ia.user_id
    LEFT JOIN incident_type_links itl ON itl.incident_id = i.id
    LEFT JOIN incident_problem_types pt ON pt.id = itl.problem_type_id
"""
_INCIDENT_GROUP_BY = "GROUP BY i.id, o.name, cu.last_name, cu.first_name"


async def _incident_membership_flags(current_user: dict, organization_id: int, incident_id: int | None, created_by_user_id: int | None, conn):
    """Возвращает (is_director, is_creator, is_assignee) для проверки прав на инцидент."""
    membership = await require_org_write_access(
        current_user, organization_id, conn,
        allowed_org_roles=ORG_MEMBER_ROLES,
    )
    is_director = membership is None or membership["org_role_code"] == "DIRECTOR"
    is_creator = created_by_user_id is not None and current_user["id"] == created_by_user_id
    is_assignee = False
    if incident_id is not None:
        row = await conn.fetchrow(
            "SELECT 1 FROM incident_assignees WHERE incident_id = $1 AND user_id = $2",
            incident_id, current_user["id"],
        )
        is_assignee = row is not None
    return is_director, is_creator, is_assignee


@router.get("/incident-problem-types")
async def list_incident_problem_types(
    _current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    rows = await conn.fetch(
        "SELECT id, name, code FROM incident_problem_types ORDER BY name"
    )
    return [dict(r) for r in rows]


@router.get("/incidents")
async def list_incidents(
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    allowed = await _org_ids_filter(current_user, conn)
    rows = await conn.fetch(
        f"""
        {_INCIDENT_SELECT}
        WHERE ($1::bigint[] IS NULL OR i.organization_id = ANY($1))
        {_INCIDENT_GROUP_BY}
        ORDER BY {_INCIDENT_STATUS_ORDER}, {_INCIDENT_SEVERITY_ORDER}, i.incident_date DESC, i.id DESC
        """,
        allowed,
    )
    return [dict(r) for r in rows]

@router.get("/incidents/widget")
async def incidents_widget(
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    allowed = await _org_ids_filter(current_user, conn)
    rows = await conn.fetch(
        f"""
        SELECT
            i.id,
            i.organization_id,
            o.name AS organization,
            i.title,
            i.status,
            i.severity,
            i.incident_date,
            EXISTS (SELECT 1 FROM incident_assignees ia WHERE ia.incident_id = i.id) AS has_assignees
        FROM incidents i
        JOIN organizations o ON o.id = i.organization_id
        WHERE ($1::bigint[] IS NULL OR i.organization_id = ANY($1))
        ORDER BY {_INCIDENT_STATUS_ORDER}, {_INCIDENT_SEVERITY_ORDER}, i.incident_date DESC, i.id DESC
        LIMIT 5
        """,
        allowed,
    )
    return [dict(r) for r in rows]

@router.post("/incidents")
async def create_incident(
    payload: IncidentCreate,
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    is_director, _, _ = await _incident_membership_flags(
        current_user, payload.organization_id, None, None, conn,
    )

    # Срок исполнения устанавливает только директор
    due_at = _naive(payload.due_at) if (is_director and payload.due_at) else None

    row = await conn.fetchrow(
        """
        INSERT INTO incidents (
            organization_id,
            title,
            description,
            status,
            severity,
            incident_date,
            due_at,
            created_by_user_id
        )
        VALUES (
            $1, $2, $3, $4, $5,
            COALESCE($6::date, CURRENT_DATE),
            $7,
            $8
        )
        RETURNING id
        """,
        payload.organization_id,
        payload.title,
        payload.description,
        payload.status,
        payload.severity,
        payload.incident_date,
        due_at,
        current_user["id"],
    )
    incident_id = row["id"]

    if payload.problem_type_ids:
        await conn.executemany(
            "INSERT INTO incident_type_links (incident_id, problem_type_id) VALUES ($1, $2) ON CONFLICT DO NOTHING",
            [(incident_id, tid) for tid in payload.problem_type_ids],
        )

    result = await conn.fetchrow(
        f"{_INCIDENT_SELECT} WHERE i.id = $1 {_INCIDENT_GROUP_BY}",
        incident_id,
    )
    return dict(result)


# ── Edit endpoints ────────────────────────────────────────────────────────────

@router.put("/employees/{employee_id}")
async def update_employee(
    employee_id: int,
    payload: EmployeeUpdate,
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    existing = await conn.fetchrow(
        "SELECT id, organization_id FROM employees WHERE id = $1",
        employee_id,
    )
    if not existing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Employee not found",
        )

    await require_org_write_access(
        current_user,
        existing["organization_id"],
        conn,
        allowed_org_roles=ORG_MEMBER_ROLES,
    )

    if payload.fio is not None:
        # Таблица показывает фамилию, имя и отчество отдельными полями — раньше правилось
        # только fio, и изменение в списке было не видно
        parts = payload.fio.split()
        await conn.execute(
            """
            UPDATE employees
            SET fio = $1, last_name = $2, first_name = $3, middle_name = $4
            WHERE id = $5
            """,
            " ".join(parts) or None,
            parts[0] if len(parts) > 0 else None,
            parts[1] if len(parts) > 1 else None,
            " ".join(parts[2:]) or None,
            employee_id,
        )

        # в кэше именинников лежат имена — иначе календарь сутки показывал бы старое ФИО
        for month in range(1, 13):
            await redis_client.cache_drop(f"birthdays:{existing['organization_id']}:{month}")

    if payload.contacts is not None:
        await conn.execute(
            "UPDATE employees SET contacts = $1 WHERE id = $2",
            payload.contacts.strip()[:2000] or None,
            employee_id,
        )

    if payload.position_id is not None:
        await conn.execute(
            "DELETE FROM employee_positions WHERE employee_id = $1",
            employee_id,
        )
        await conn.execute(
            """
            INSERT INTO employee_positions (employee_id, position_id)
            VALUES ($1, $2)
            ON CONFLICT DO NOTHING
            """,
            employee_id,
            payload.position_id,
        )

    row = await conn.fetchrow(
        """
        SELECT
            e.id,
            e.organization_id,
            e.last_name,
            e.first_name,
            e.middle_name,
            e.phone,
            e.contacts,
            e.fio,
            p.id AS position_id,
            p.name AS position,
            c.id AS category_id,
            c.name AS category,
            c.code AS category_code,
            o.name AS organization
        FROM employees e
        JOIN organizations o ON o.id = e.organization_id
        LEFT JOIN employee_positions ep ON ep.employee_id = e.id
        LEFT JOIN positions p ON p.id = ep.position_id
        LEFT JOIN categories c ON c.id = p.category_id
        WHERE e.id = $1
        """,
        employee_id,
    )
    return dict(row)


@router.put("/organizations/{org_id}")
async def update_organization(
    org_id: int,
    payload: OrganizationUpdate,
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    existing = await conn.fetchrow(
        "SELECT id FROM organizations WHERE id = $1",
        org_id,
    )
    if not existing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found",
        )

    await require_org_write_access(
        current_user,
        org_id,
        conn,
        allowed_org_roles=ORG_MANAGER_ROLES,
    )

    fields = {k: v for k, v in payload.model_dump().items() if v is not None}
    if fields:
        set_clause = ", ".join(f"{k} = ${i+2}" for i, k in enumerate(fields))
        await conn.execute(
            f"UPDATE organizations SET {set_clause} WHERE id = $1",
            org_id,
            *fields.values(),
        )

    row = await conn.fetchrow(
        """
        SELECT o.id, o.name, o.director_name, o.governance_body, o.founder, b.address
        FROM organizations o
        LEFT JOIN LATERAL (
            SELECT address
            FROM buildings
            WHERE organization_id = o.id
            LIMIT 1
        ) b ON TRUE
        WHERE o.id = $1
        """,
        org_id,
    )
    return dict(row)

@router.put("/buildings/{building_id}")
async def update_building(
    building_id: int,
    payload: BuildingUpdate,
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    existing = await conn.fetchrow(
        "SELECT id, organization_id FROM buildings WHERE id = $1",
        building_id,
    )
    if not existing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Building not found",
        )

    await require_org_write_access(
        current_user,
        existing["organization_id"],
        conn,
        allowed_org_roles=ORG_MANAGER_ROLES,
    )

    fields = {k: v for k, v in payload.model_dump().items() if v is not None}
    if fields:
        set_clause = ", ".join(f"{k} = ${i+2}" for i, k in enumerate(fields))
        await conn.execute(
            f"UPDATE buildings SET {set_clause} WHERE id = $1",
            building_id,
            *fields.values(),
        )

    row = await conn.fetchrow(
        """
        SELECT b.id, b.name, b.address, b.created_at, o.name AS organization
        FROM buildings b
        JOIN organizations o ON o.id = b.organization_id
        WHERE b.id = $1
        """,
        building_id,
    )
    return dict(row)


_ORG_DATA_CONFIG = {
    "buildings": {
        "table": "buildings",
        "fields": {"name", "address"},
        "required": {"name"},
        "string_fields": {"name", "address"},
        "roles": ORG_MANAGER_ROLES,
        "select": """
            SELECT b.id, b.organization_id, b.name, b.address, b.created_at, o.name AS organization
            FROM buildings b JOIN organizations o ON o.id = b.organization_id
            WHERE b.id = $1
        """,
    },
    "employees": {
        "table": "employees",
        "fields": {"fio", "position_id", "contacts"},
        "required": {"fio"},
        "string_fields": {"fio", "contacts"},
        "integer_fields": {"position_id"},
        "roles": ORG_MEMBER_ROLES,
        "select": """
            SELECT e.id, e.organization_id, e.last_name, e.first_name, e.middle_name,
                   e.phone, e.contacts, e.fio, p.id AS position_id, p.name AS position,
                   c.id AS category_id, c.name AS category, c.code AS category_code,
                   o.name AS organization
            FROM employees e JOIN organizations o ON o.id = e.organization_id
            LEFT JOIN employee_positions ep ON ep.employee_id = e.id
            LEFT JOIN positions p ON p.id = ep.position_id
            LEFT JOIN categories c ON c.id = p.category_id
            WHERE e.id = $1
        """,
    },
    "staff-info": {
        "table": "staff_general_infos",
        "fields": {"attribute", "value", "real_value", "is_filled"},
        "required": {"attribute"},
        "string_fields": {"attribute", "value", "real_value"},
        "boolean_fields": {"is_filled"},
        "roles": ORG_MEMBER_ROLES,
        "select": """
            SELECT si.id, si.organization_id, o.name AS organization,
                   si.attribute, si.value, si.real_value, si.is_filled
            FROM staff_general_infos si JOIN organizations o ON o.id = si.organization_id
            WHERE si.id = $1
        """,
    },
    "finance": {
        "table": "finance_records",
        "fields": {"section_code", "attribute", "value", "is_filled"},
        "required": {"section_code", "attribute"},
        "string_fields": {"section_code", "attribute"},
        "boolean_fields": {"is_filled"},
        "numeric_fields": {"value"},
        "roles": ORG_MEMBER_ROLES,
        "select": """
            SELECT fr.id, fr.organization_id, o.name AS organization, fc.code AS section_code,
                   fr.attribute, fr.value, fr.is_filled
            FROM finance_records fr JOIN organizations o ON o.id = fr.organization_id
            LEFT JOIN finance_categories fc ON fc.id = fr.category_id
            WHERE fr.id = $1
        """,
    },
    "subsidies": {
        "table": "subsidies",
        "fields": {"name", "amount"},
        "required": {"name"},
        "string_fields": {"name"},
        "numeric_fields": {"amount"},
        "roles": ORG_MEMBER_ROLES,
        "select": """
            SELECT s.id, s.organization_id, o.name AS organization, s.name, s.amount
            FROM subsidies s JOIN organizations o ON o.id = s.organization_id
            WHERE s.id = $1
        """,
    },
    "contracts": {
        "table": "contracts",
        "fields": {"name", "link"},
        "required": {"name"},
        "string_fields": {"name", "link"},
        "roles": ORG_MEMBER_ROLES,
        "select": """
            SELECT c.id, c.organization_id, o.name AS organization, c.name, c.link
            FROM contracts c JOIN organizations o ON o.id = c.organization_id
            WHERE c.id = $1
        """,
    },
    "contingent": {
        "table": "student_contingents",
        "fields": {"attribute", "value", "is_filled"},
        "required": {"attribute"},
        "string_fields": {"attribute"},
        "boolean_fields": {"is_filled"},
        "integer_fields": {"value"},
        "roles": ORG_MEMBER_ROLES,
        "select": """
            SELECT sc.id, sc.organization_id, o.name AS organization,
                   sc.attribute, sc.value, sc.is_filled
            FROM student_contingents sc JOIN organizations o ON o.id = sc.organization_id
            WHERE sc.id = $1
        """,
    },
    "classes": {
        "table": "school_classes",
        "fields": {"name", "grade_level", "student_count"},
        "required": {"name"},
        "string_fields": {"name"},
        "integer_fields": {"grade_level", "student_count"},
        "roles": ORG_MEMBER_ROLES,
        "select": """
            SELECT sc.id, sc.organization_id, o.name AS organization, sc.name,
                   gl.number AS grade_level, sc.student_count
            FROM school_classes sc JOIN organizations o ON o.id = sc.organization_id
            LEFT JOIN grade_levels gl ON gl.id = sc.grade_level_id
            WHERE sc.id = $1
        """,
    },
    "parallels": {
        "table": "grade_parallel_counts",
        "fields": {"title", "values", "is_filled"},
        "required": {"title"},
        "string_fields": {"title"},
        "boolean_fields": {"is_filled"},
        "integer_array_fields": {"values"},
        "roles": ORG_MEMBER_ROLES,
        "select": """
            SELECT gpc.id, gpc.organization_id, o.name AS organization,
                   gpc.title, gpc.values, gpc.is_filled
            FROM grade_parallel_counts gpc JOIN organizations o ON o.id = gpc.organization_id
            WHERE gpc.id = $1
        """,
    },
    "education": {
        "table": "education_activities",
        "fields": {"activity_type", "attribute", "value", "is_filled", "is_heading", "item_order"},
        "required": {"attribute"},
        "string_fields": {"activity_type", "attribute", "value"},
        "boolean_fields": {"is_filled", "is_heading"},
        "integer_fields": {"item_order"},
        "roles": ORG_MEMBER_ROLES,
        "select": """
            SELECT ea.id, ea.organization_id, o.name AS organization,
                   eat.name AS activity_type, ea.attribute, ea.value, ea.is_filled,
                   ea.is_heading, ea.item_order
            FROM education_activities ea JOIN organizations o ON o.id = ea.organization_id
            LEFT JOIN education_activity_types eat ON eat.id = ea.type_id
            WHERE ea.id = $1
        """,
    },
}


def _validate_org_data_values(resource: str, values: dict[str, Any], creating: bool) -> dict[str, Any]:
    config = _ORG_DATA_CONFIG[resource]
    unknown = values.keys() - config["fields"]
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unsupported fields: {', '.join(sorted(unknown))}")
    missing = config["required"] - values.keys() if creating else set()
    if missing:
        raise HTTPException(status_code=422, detail=f"Required fields: {', '.join(sorted(missing))}")

    for key, value in values.items():
        if key in config.get("string_fields", set()):
            if value is not None and not isinstance(value, str):
                raise HTTPException(status_code=422, detail=f"{key} must be a string")
            if key in config["required"] and (not isinstance(value, str) or not value.strip()):
                raise HTTPException(status_code=422, detail=f"{key} is required")
            if isinstance(value, str):
                cleaned = value.strip()
                if key == "contacts":
                    cleaned = cleaned[:2000]
                values[key] = cleaned or None
        elif key in config.get("boolean_fields", set()):
            if not isinstance(value, bool):
                raise HTTPException(status_code=422, detail=f"{key} must be a boolean")
        elif key in config.get("integer_fields", set()):
            if value is not None and (not isinstance(value, int) or isinstance(value, bool)):
                raise HTTPException(status_code=422, detail=f"{key} must be an integer")
        elif key in config.get("integer_array_fields", set()):
            if not isinstance(value, list) or any(not isinstance(item, int) or isinstance(item, bool) for item in value):
                raise HTTPException(status_code=422, detail=f"{key} must be an array of integers")
        elif key in config.get("numeric_fields", set()):
            if value is not None and (
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not math.isfinite(value)
            ):
                raise HTTPException(status_code=422, detail=f"{key} must be a finite number")

    return values


async def _org_data_record(conn, resource: str, record_id: int):
    row = await conn.fetchrow(_ORG_DATA_CONFIG[resource]["select"], record_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Record not found")
    return dict(row)


async def _org_data_db_fields(conn, resource: str, values: dict[str, Any]) -> dict[str, Any]:
    result = dict(values)
    if resource == "employees" and result.get("position_id") is not None:
        position_exists = await conn.fetchval(
            "SELECT 1 FROM positions WHERE id = $1",
            result["position_id"],
        )
        if not position_exists:
            raise HTTPException(status_code=422, detail="Unknown employee position")
    elif resource == "finance" and "section_code" in result:
        category_id = await conn.fetchval(
            "SELECT id FROM finance_categories WHERE code = $1",
            result.pop("section_code"),
        )
        if category_id is None:
            raise HTTPException(status_code=422, detail="Unknown finance section")
        result["category_id"] = category_id
    elif resource == "classes" and "grade_level" in result:
        grade = result.pop("grade_level")
        grade_level_id = None
        if grade is not None:
            grade_level_id = await conn.fetchval("SELECT id FROM grade_levels WHERE number = $1", grade)
            if grade_level_id is None:
                raise HTTPException(status_code=422, detail="Unknown grade level")
        result["grade_level_id"] = grade_level_id
    elif resource == "education" and "activity_type" in result:
        activity_type = result.pop("activity_type")
        type_id = None
        if activity_type is not None:
            type_id = await conn.fetchval(
                "SELECT id FROM education_activity_types WHERE name = $1",
                activity_type,
            )
            if type_id is None:
                raise HTTPException(status_code=422, detail="Unknown education activity type")
        result["type_id"] = type_id
    return result


@router.post("/rows/{resource}", status_code=status.HTTP_201_CREATED)
async def create_org_data_row(
    resource: Literal["buildings", "employees", "staff-info", "finance", "subsidies", "contracts", "contingent", "classes", "parallels", "education"],
    payload: OrganizationDataMutation,
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    config = _ORG_DATA_CONFIG[resource]
    if payload.organization_id is None:
        raise HTTPException(status_code=422, detail="organization_id is required")
    await require_org_write_access(
        current_user,
        payload.organization_id,
        conn,
        allowed_org_roles=config["roles"],
    )
    values = _validate_org_data_values(resource, dict(payload.values), creating=True)
    db_values = await _org_data_db_fields(conn, resource, values)

    if resource == "employees":
        parts = values["fio"].split()
        async with conn.transaction():
            row = await conn.fetchrow(
                """
                INSERT INTO employees (organization_id, fio, last_name, first_name, middle_name, contacts)
                VALUES ($1, $2, $3, $4, $5, $6)
                RETURNING id
                """,
                payload.organization_id,
                " ".join(parts),
                parts[0] if parts else None,
                parts[1] if len(parts) > 1 else None,
                " ".join(parts[2:]) or None,
                values.get("contacts"),
            )
            if values.get("position_id") is not None:
                await conn.execute(
                    "INSERT INTO employee_positions (employee_id, position_id) VALUES ($1, $2)",
                    row["id"],
                    values["position_id"],
                )
            record_id = row["id"]
    else:
        columns = ["organization_id", *db_values]
        args = [payload.organization_id, *db_values.values()]
        placeholders = ", ".join(f"${index}" for index in range(1, len(args) + 1))
        quoted_columns = ", ".join(f'"{column}"' for column in columns)
        record_id = await conn.fetchval(
            f"INSERT INTO {config['table']} ({quoted_columns}) VALUES ({placeholders}) RETURNING id",
            *args,
        )
    return await _org_data_record(conn, resource, record_id)


@router.put("/rows/{resource}/{record_id}")
async def update_org_data_row(
    resource: Literal["buildings", "employees", "staff-info", "finance", "subsidies", "contracts", "contingent", "classes", "parallels", "education"],
    record_id: int,
    payload: OrganizationDataMutation,
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    config = _ORG_DATA_CONFIG[resource]
    existing = await conn.fetchrow(
        f"SELECT id, organization_id FROM {config['table']} WHERE id = $1",
        record_id,
    )
    if existing is None:
        raise HTTPException(status_code=404, detail="Record not found")
    await require_org_write_access(
        current_user,
        existing["organization_id"],
        conn,
        allowed_org_roles=config["roles"],
    )
    values = _validate_org_data_values(resource, dict(payload.values), creating=False)
    if not values:
        return await _org_data_record(conn, resource, record_id)
    db_values = await _org_data_db_fields(conn, resource, values)

    if resource == "employees":
        async with conn.transaction():
            if "fio" in values:
                parts = (values["fio"] or "").split()
                await conn.execute(
                    """
                    UPDATE employees SET fio = $1, last_name = $2, first_name = $3, middle_name = $4
                    WHERE id = $5
                    """,
                    " ".join(parts) or None,
                    parts[0] if parts else None,
                    parts[1] if len(parts) > 1 else None,
                    " ".join(parts[2:]) or None,
                    record_id,
                )
                for month in range(1, 13):
                    await redis_client.cache_drop(f"birthdays:{existing['organization_id']}:{month}")
            if "contacts" in values:
                await conn.execute(
                    "UPDATE employees SET contacts = $1 WHERE id = $2",
                    values["contacts"],
                    record_id,
                )
            if "position_id" in values:
                await conn.execute("DELETE FROM employee_positions WHERE employee_id = $1", record_id)
                if values["position_id"] is not None:
                    await conn.execute(
                        "INSERT INTO employee_positions (employee_id, position_id) VALUES ($1, $2)",
                        record_id,
                        values["position_id"],
                    )
    else:
        assignments = ", ".join(
            f"\"{column}\" = ${index + 2}" for index, column in enumerate(db_values)
        )
        await conn.execute(
            f"UPDATE {config['table']} SET {assignments} WHERE id = $1",
            record_id,
            *db_values.values(),
        )
    return await _org_data_record(conn, resource, record_id)


@router.delete("/rows/{resource}/{record_id}")
async def delete_org_data_row(
    resource: Literal["buildings", "employees", "staff-info", "finance", "subsidies", "contracts", "contingent", "classes", "parallels", "education"],
    record_id: int,
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    config = _ORG_DATA_CONFIG[resource]
    existing = await conn.fetchrow(
        f"SELECT id, organization_id FROM {config['table']} WHERE id = $1",
        record_id,
    )
    if existing is None:
        raise HTTPException(status_code=404, detail="Record not found")
    await require_org_write_access(
        current_user,
        existing["organization_id"],
        conn,
        allowed_org_roles=config["roles"],
    )
    await conn.execute(f"DELETE FROM {config['table']} WHERE id = $1", record_id)
    if resource == "employees":
        for month in range(1, 13):
            await redis_client.cache_drop(f"birthdays:{existing['organization_id']}:{month}")
    return {"ok": True}


@router.put("/incidents/{incident_id}")
async def update_incident(
    incident_id: int,
    payload: IncidentUpdate,
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    existing = await conn.fetchrow(
        "SELECT id, organization_id, created_by_user_id FROM incidents WHERE id = $1",
        incident_id,
    )
    if not existing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )

    is_director, is_creator, is_assignee = await _incident_membership_flags(
        current_user, existing["organization_id"], incident_id, existing["created_by_user_id"], conn,
    )

    # Права редактирования полей:
    # - название/описание/важность/дата/типы — автор инцидента или директор
    # - статус — автор, директор или назначенный исполнитель
    # - срок исполнения — только директор
    allowed_keys: set[str] = set()
    if is_director or is_creator:
        allowed_keys |= {"title", "description", "severity", "incident_date"}
    if is_director or is_creator or is_assignee:
        allowed_keys |= {"status"}
    if is_director:
        allowed_keys |= {"due_at"}

    raw = payload.model_dump(exclude={"problem_type_ids"})
    fields = {
        k: (_naive(v) if isinstance(v, datetime) else v)
        for k, v in raw.items()
        if v is not None and k in allowed_keys
    }

    if fields:
        set_parts = []
        values = [incident_id]
        idx = 2

        for key, value in fields.items():
            if key == "incident_date":
                set_parts.append(f"{key} = ${idx}::date")
            else:
                set_parts.append(f"{key} = ${idx}")
            values.append(value)
            idx += 1

        set_parts.append("updated_at = NOW()")
        set_clause = ", ".join(set_parts)

        await conn.execute(
            f"UPDATE incidents SET {set_clause} WHERE id = $1",
            *values,
        )

    if payload.problem_type_ids is not None and (is_director or is_creator):
        await conn.execute("DELETE FROM incident_type_links WHERE incident_id = $1", incident_id)
        if payload.problem_type_ids:
            await conn.executemany(
                "INSERT INTO incident_type_links (incident_id, problem_type_id) VALUES ($1, $2) ON CONFLICT DO NOTHING",
                [(incident_id, tid) for tid in payload.problem_type_ids],
            )

    row = await conn.fetchrow(
        f"{_INCIDENT_SELECT} WHERE i.id = $1 {_INCIDENT_GROUP_BY}",
        incident_id,
    )
    return dict(row)


@router.put("/incidents/{incident_id}/assignees")
async def set_incident_assignees(
    incident_id: int,
    payload: IncidentAssigneesUpdate,
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    existing = await conn.fetchrow(
        "SELECT id, organization_id, created_by_user_id FROM incidents WHERE id = $1",
        incident_id,
    )
    if not existing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )

    is_director, is_creator, _ = await _incident_membership_flags(
        current_user, existing["organization_id"], None, existing["created_by_user_id"], conn,
    )
    if not (is_director or is_creator):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Назначать исполнителей может только директор или автор инцидента",
        )

    await conn.execute("DELETE FROM incident_assignees WHERE incident_id = $1", incident_id)
    user_ids = list(dict.fromkeys(payload.user_ids))  # de-dupe, preserve order
    if user_ids:
        await conn.executemany(
            "INSERT INTO incident_assignees (incident_id, user_id, assigned_by) VALUES ($1, $2, $3) ON CONFLICT DO NOTHING",
            [(incident_id, uid, current_user["id"]) for uid in user_ids],
        )

    row = await conn.fetchrow(
        f"{_INCIDENT_SELECT} WHERE i.id = $1 {_INCIDENT_GROUP_BY}",
        incident_id,
    )
    return dict(row)


@router.delete("/incidents/{incident_id}")
async def delete_incident(
    incident_id: int,
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    existing = await conn.fetchrow(
        "SELECT id, organization_id FROM incidents WHERE id = $1",
        incident_id,
    )
    if not existing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )

    await require_org_write_access(
        current_user,
        existing["organization_id"],
        conn,
        allowed_org_roles=ORG_MANAGER_ROLES,
    )

    await conn.execute(
        "DELETE FROM incidents WHERE id = $1",
        incident_id,
    )

    return {"ok": True}
    


# ── Events / Calendar ─────────────────────────────────────────────────────────

class EventCreate(BaseModel):
    organization_id: int
    title: str
    starts_at: datetime
    ends_at: Optional[datetime] = None
    description: Optional[str] = None
    participant_ids: List[int] = []

class EventUpdate(BaseModel):
    title: Optional[str] = None
    starts_at: Optional[datetime] = None
    ends_at: Optional[datetime] = None
    description: Optional[str] = None
    participant_ids: Optional[List[int]] = None

_EVENT_SELECT = """
    SELECT
        e.id, e.organization_id, o.name AS organization,
        e.title, e.starts_at, e.ends_at, e.description,
        e.created_by, e.created_at,
        COALESCE(
            jsonb_agg(
                jsonb_build_object('id', u.id, 'last_name', u.last_name, 'first_name', u.first_name)
            ) FILTER (WHERE u.id IS NOT NULL),
            '[]'::jsonb
        ) AS participants
    FROM events e
    JOIN organizations o ON o.id = e.organization_id
    LEFT JOIN event_participants ep ON ep.event_id = e.id
    LEFT JOIN users u ON u.id = ep.user_id
"""

@router.get("/events")
async def list_events(
    month: Optional[str] = Query(None, description="YYYY-MM"),
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    org_ids = await scoped_org_ids(current_user, conn)

    where = "WHERE ($1::bigint[] IS NULL OR e.organization_id = ANY($1))"
    params: list = [org_ids]

    if month:
        try:
            d = datetime.strptime(month, "%Y-%m")
            next_m = datetime(d.year + 1, 1, 1) if d.month == 12 else datetime(d.year, d.month + 1, 1)
            where += " AND e.starts_at >= $2 AND e.starts_at < $3"
            params += [d, next_m]
        except Exception:
            pass

    rows = await conn.fetch(
        f"{_EVENT_SELECT} {where} GROUP BY e.id, o.name ORDER BY e.starts_at",
        *params,
    )
    return [dict(r) for r in rows]


@router.get("/events/upcoming")
async def upcoming_events(
    limit: int = Query(3, ge=1, le=10),
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    org_ids = await scoped_org_ids(current_user, conn)
    rows = await conn.fetch(
        f"""
        {_EVENT_SELECT}
        WHERE e.starts_at >= NOW()
          AND ($1::bigint[] IS NULL OR e.organization_id = ANY($1))
        GROUP BY e.id, o.name
        ORDER BY e.starts_at
        LIMIT $2
        """,
        org_ids, limit,
    )
    return [dict(r) for r in rows]


@router.get("/events/org-users")
async def org_users_for_events(
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    """Active members of the selected organization for the searchable participant picker."""
    org_ids = await scoped_org_ids(current_user, conn)
    if not org_ids:
        return []
    rows = await conn.fetch(
        """
        SELECT DISTINCT u.id, u.last_name, u.first_name, u.middle_name, u.email
        FROM organization_memberships om
        JOIN users u ON u.id = om.user_id
        WHERE om.organization_id = ANY($1)
          AND om.is_active = TRUE
          AND u.is_active = TRUE
        ORDER BY u.last_name, u.first_name
        """,
        org_ids,
    )
    return [dict(r) for r in rows]


async def _validate_event_participants(conn, organization_id: int, participant_ids: list[int]) -> list[int]:
    user_ids = list(dict.fromkeys(participant_ids))
    if not user_ids:
        return user_ids
    valid_ids = await conn.fetch(
        """
        SELECT om.user_id
        FROM organization_memberships om
        JOIN users u ON u.id = om.user_id
        WHERE om.organization_id = $1
          AND om.is_active = TRUE
          AND u.is_active = TRUE
          AND om.user_id = ANY($2::bigint[])
        """,
        organization_id,
        user_ids,
    )
    if len(valid_ids) != len(user_ids):
        raise HTTPException(status_code=422, detail="Все участники должны быть действующими сотрудниками организации")
    return user_ids


@router.post("/events", status_code=201)
async def create_event(
    payload: EventCreate,
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    await require_org_write_access(
        current_user, payload.organization_id, conn,
        allowed_org_roles=ORG_MEMBER_ROLES,
    )
    participant_ids = await _validate_event_participants(
        conn, payload.organization_id, payload.participant_ids,
    )

    event = await conn.fetchrow(
        """
        INSERT INTO events (organization_id, title, starts_at, ends_at, description, created_by)
        VALUES ($1, $2, $3, $4, $5, $6)
        RETURNING id
        """,
        payload.organization_id, payload.title, _naive(payload.starts_at),
        _naive(payload.ends_at), payload.description, current_user["id"],
    )
    eid = event["id"]

    if participant_ids:
        await conn.executemany(
            "INSERT INTO event_participants (event_id, user_id) VALUES ($1, $2) ON CONFLICT DO NOTHING",
            [(eid, uid) for uid in participant_ids],
        )

    row = await conn.fetchrow(
        f"{_EVENT_SELECT} WHERE e.id = $1 GROUP BY e.id, o.name", eid
    )
    return dict(row)


@router.put("/events/{event_id}")
async def update_event(
    event_id: int,
    payload: EventUpdate,
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    existing = await conn.fetchrow("SELECT id, organization_id FROM events WHERE id = $1", event_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Event not found")

    await require_org_write_access(
        current_user, existing["organization_id"], conn,
        allowed_org_roles=ORG_MEMBER_ROLES,
    )

    raw = payload.model_dump(exclude={"participant_ids"})
    fields = {
        k: (_naive(v) if isinstance(v, datetime) else v)
        for k, v in raw.items() if v is not None
    }
    if fields:
        set_clause = ", ".join(f"{k} = ${i+2}" for i, k in enumerate(fields))
        await conn.execute(f"UPDATE events SET {set_clause} WHERE id = $1", event_id, *fields.values())

    if payload.participant_ids is not None:
        participant_ids = await _validate_event_participants(
            conn, existing["organization_id"], payload.participant_ids,
        )
        await conn.execute("DELETE FROM event_participants WHERE event_id = $1", event_id)
        if participant_ids:
            await conn.executemany(
                "INSERT INTO event_participants (event_id, user_id) VALUES ($1, $2) ON CONFLICT DO NOTHING",
                [(event_id, uid) for uid in participant_ids],
            )

    row = await conn.fetchrow(
        f"{_EVENT_SELECT} WHERE e.id = $1 GROUP BY e.id, o.name", event_id
    )
    return dict(row)


@router.delete("/events/{event_id}")
async def delete_event(
    event_id: int,
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    existing = await conn.fetchrow("SELECT id, organization_id FROM events WHERE id = $1", event_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Event not found")

    await require_org_write_access(
        current_user, existing["organization_id"], conn,
        allowed_org_roles=ORG_MEMBER_ROLES,
    )
    await conn.execute("DELETE FROM events WHERE id = $1", event_id)
    return {"ok": True}


# ── Notifications ─────────────────────────────────────────────────────────────

async def _notifications_data(current_user: dict, conn) -> dict:
    user_id = current_user["id"]
    org_ids = await _org_ids_filter(current_user, conn)

    incidents = await conn.fetch(
        """
        SELECT id, title, severity, status
        FROM incidents
        WHERE status != 'RESOLVED'
          AND ($1::bigint[] IS NULL OR organization_id = ANY($1))
          AND id NOT IN (
            SELECT item_id FROM notification_reads WHERE user_id = $2 AND item_type = 'incident'
          )
        ORDER BY
            CASE severity WHEN 'HIGH' THEN 0 WHEN 'MEDIUM' THEN 1 ELSE 2 END,
            created_at DESC
        LIMIT 5
        """,
        org_ids, user_id,
    )

    assigned_incidents = await conn.fetch(
        """
        SELECT i.id, i.title, i.severity, i.status
        FROM incidents i
        JOIN incident_assignees ia ON ia.incident_id = i.id
        WHERE ia.user_id = $2
          AND i.status != 'RESOLVED'
          AND ($1::bigint[] IS NULL OR i.organization_id = ANY($1))
          AND i.id NOT IN (
            SELECT item_id FROM notification_reads WHERE user_id = $2 AND item_type = 'incident_assignment'
          )
        ORDER BY
            CASE i.severity WHEN 'HIGH' THEN 0 WHEN 'MEDIUM' THEN 1 ELSE 2 END,
            i.created_at DESC
        LIMIT 5
        """,
        org_ids, user_id,
    )

    overdue_docs = await conn.fetch(
        """
        SELECT id, name, uploaded_at
        FROM documents
        WHERE status = 'OVERDUE'
          AND ($1::bigint[] IS NULL OR organization_id = ANY($1))
          AND id NOT IN (
            SELECT item_id FROM notification_reads WHERE user_id = $2 AND item_type = 'document'
          )
        ORDER BY updated_at DESC
        LIMIT 5
        """,
        org_ids, user_id,
    )

    today_events = await conn.fetch(
        """
        SELECT id, title, starts_at
        FROM events
        WHERE starts_at >= CURRENT_DATE
          AND starts_at < CURRENT_DATE + INTERVAL '1 day'
          AND ($1::bigint[] IS NULL OR organization_id = ANY($1))
          AND id NOT IN (
            SELECT item_id FROM notification_reads WHERE user_id = $2 AND item_type = 'event'
          )
        ORDER BY starts_at
        LIMIT 5
        """,
        org_ids, user_id,
    )

    upcoming_events = await conn.fetch(
        """
        SELECT id, title, starts_at
        FROM events
        WHERE starts_at >= CURRENT_DATE + INTERVAL '1 day'
          AND starts_at <= NOW() + INTERVAL '7 days'
          AND ($1::bigint[] IS NULL OR organization_id = ANY($1))
          AND id NOT IN (
            SELECT item_id FROM notification_reads WHERE user_id = $2 AND item_type = 'event'
          )
        ORDER BY starts_at
        LIMIT 5
        """,
        org_ids, user_id,
    )

    return {
        "total": len(incidents) + len(assigned_incidents) + len(overdue_docs) + len(today_events) + len(upcoming_events),
        "incidents": [dict(r) for r in incidents],
        "assigned_incidents": [dict(r) for r in assigned_incidents],
        "overdue_documents": [dict(r) for r in overdue_docs],
        "today_events": [
            {**dict(r), "starts_at": r["starts_at"].isoformat() if hasattr(r["starts_at"], "isoformat") else r["starts_at"]}
            for r in today_events
        ],
        "upcoming_events": [
            {**dict(r), "starts_at": r["starts_at"].isoformat() if hasattr(r["starts_at"], "isoformat") else r["starts_at"]}
            for r in upcoming_events
        ],
    }


class NotificationReadItem(BaseModel):
    item_type: str  # 'incident' | 'document' | 'event'
    item_id: int


@router.get("/notifications")
async def get_notifications(
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    return await _notifications_data(current_user, conn)


@router.post("/notifications/read")
async def mark_notification_read(
    body: NotificationReadItem,
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    await conn.execute(
        """
        INSERT INTO notification_reads (user_id, item_type, item_id)
        VALUES ($1, $2, $3)
        ON CONFLICT DO NOTHING
        """,
        current_user["id"], body.item_type, body.item_id,
    )
    return {"ok": True}


@router.post("/notifications/read-all")
async def mark_all_notifications_read(
    current_user=Depends(get_current_user),
    conn=Depends(get_connection),
):
    data = await _notifications_data(current_user, conn)
    rows: list[tuple] = []
    user_id = current_user["id"]
    for inc in data["incidents"]:
        rows.append((user_id, "incident", inc["id"]))
    for inc in data["assigned_incidents"]:
        rows.append((user_id, "incident_assignment", inc["id"]))
    for doc in data["overdue_documents"]:
        rows.append((user_id, "document", doc["id"]))
    for ev in data["today_events"] + data["upcoming_events"]:
        rows.append((user_id, "event", ev["id"]))
    if rows:
        await conn.executemany(
            "INSERT INTO notification_reads (user_id, item_type, item_id) VALUES ($1, $2, $3) ON CONFLICT DO NOTHING",
            rows,
        )
    return {"ok": True}


@router.get("/notifications/stream")
async def notifications_stream(request: Request):
    # Пользователя резолвим вручную: Depends(get_current_user) держал бы соединение
    # из пула всё время жизни стрима, а их в пуле всего 10 — десяток открытых
    # вкладок подвесил бы остальные запросы
    current_user = await get_current_user_for_stream(request)

    async def generator():
        try:
            while True:
                async with _db.pool.acquire() as conn:
                    data = await _notifications_data(current_user, conn)
                payload = _json.dumps(data, default=str)
                yield f"data: {payload}\n\n"
                await asyncio.sleep(30)
        except asyncio.CancelledError:
            pass

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
