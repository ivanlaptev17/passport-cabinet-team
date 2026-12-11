import asyncio
import os
import secrets
import smtplib
import ssl
from email.message import EmailMessage

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, EmailStr

from app.api.database.db import get_connection
from app.api.routes.tasks.access import org_role
from app.api.security import get_current_user, has_global_full_access, hash_password

router = APIRouter(prefix="/org", tags=["org-admin"])


class Invitation(BaseModel):
    email: EmailStr


def send_invitation(email, password, organization):
    link = os.environ["SERVICE_URL"]
    if not link.startswith("https://"):
        raise ValueError("SERVICE_URL")
    message = EmailMessage()
    message["From"] = os.environ["SMTP_FROM"]
    message["To"] = email
    message["Subject"] = "Доступ в кабинет директора"
    credentials = f"Пароль: {password}" if password else "Используйте ваш действующий пароль."
    message.set_content(f"Здравствуйте!\nВам предоставлен доступ к организации «{organization}».\n"
                        f"Вход: {link}\nЛогин: {email}\n{credentials}")
    with smtplib.SMTP(os.environ["SMTP_HOST"], int(os.getenv("SMTP_PORT", "587")), timeout=10) as smtp:
        smtp.starttls(context=ssl.create_default_context())
        if os.getenv("SMTP_USER"):
            smtp.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
        smtp.send_message(message)


async def provision(conn, email, organization_id):
    demo = organization_id is None
    async with conn.transaction():
        password = secrets.token_urlsafe(18)
        user_id = await conn.fetchval("""
            INSERT INTO users (email, password_hash, role_id, is_active)
            VALUES ($1, $2, (SELECT id FROM roles WHERE code='SCHOOL_STAFF'), TRUE)
            ON CONFLICT (email) DO NOTHING RETURNING id
        """, email, hash_password(password))
        if user_id is None:
            if demo:
                raise HTTPException(409, "Аккаунт с таким email уже существует")
            user_id = await conn.fetchval("SELECT id FROM users WHERE email=$1 AND is_active", email)
            if user_id is None:
                raise HTTPException(409, "Аккаунт отключён")
            password = None
        if demo:
            organization_id = await conn.fetchval(
                "INSERT INTO organizations (name) VALUES ($1) RETURNING id", f"Тестовая ОО — {email.split('@')[0]}")
            await conn.execute("INSERT INTO buildings (organization_id, name) VALUES ($1, 'Учебный корпус')", organization_id)
            await conn.execute("""
                INSERT INTO events (organization_id, title, starts_at, created_by)
                VALUES ($1, 'Знакомство с кабинетом', CURRENT_DATE + interval '1 day 10 hours', $2)
            """, organization_id, user_id)
        added = await conn.fetchval("""
            INSERT INTO organization_memberships (user_id, organization_id, org_role_code)
            VALUES ($1, $2, $3) ON CONFLICT (user_id, organization_id) DO NOTHING RETURNING id
        """, user_id, organization_id, "ORG_ADMIN" if demo else "STAFF")
        if added is None:
            raise HTTPException(409, "Пользователь уже состоит в организации")
        name = await conn.fetchval("SELECT name FROM organizations WHERE id=$1", organization_id)
        try:
            await asyncio.to_thread(send_invitation, email, password, name)
        except (KeyError, ValueError, OSError, smtplib.SMTPException) as exc:
            raise HTTPException(503, "Не удалось отправить приглашение. Проверьте настройки почты.") from exc
    return {"organization_id": organization_id}


@router.post("/demo-admin", status_code=201)
async def demo_admin(payload: Invitation, user=Depends(get_current_user), conn=Depends(get_connection)):
    if not has_global_full_access(user):
        raise HTTPException(403, "Требуются права администратора системы")
    return await provision(conn, str(payload.email), None)


@router.post("/{organization_id:int}/members", status_code=201)
async def invite_member(organization_id: int, payload: Invitation, user=Depends(get_current_user), conn=Depends(get_connection)):
    if not has_global_full_access(user) and await org_role(conn, user, organization_id) != "ORG_ADMIN":
        raise HTTPException(403, "Требуются права администратора ОО")
    if not await conn.fetchval("SELECT id FROM organizations WHERE id=$1", organization_id):
        raise HTTPException(404, "Организация не найдена")
    return await provision(conn, str(payload.email), organization_id)
