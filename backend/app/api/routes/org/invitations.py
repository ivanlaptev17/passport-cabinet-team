import asyncio
import html
import os
import secrets
import smtplib
import ssl
from email.message import EmailMessage

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, EmailStr

from app.api.database.db import get_connection
from app.api.permissions import ORG_ROLE_LABELS
from app.api.routes.tasks.access import org_role
from app.api.security import get_current_user, has_global_full_access, hash_password

router = APIRouter(prefix="/org", tags=["org-admin"])


class Invitation(BaseModel):
    email: EmailStr


DEMO_ROLES = {
    "ORG_ADMIN": "Добавляет сотрудников, назначает директора и распределяет роли.",
    "DIRECTOR": "Управляет организацией, контролирует все задачи и принимает результаты.",
    "RESPONSIBLE": "Следит за задачами всей организации и может завершать их.",
    "STAFF": "Работает со своими задачами, обсуждает их в чате и участвует в событиях.",
}


def send_invitation(email, body, html_body=None):
    link = os.environ["SERVICE_URL"]
    if not link.startswith("https://") and link not in {"http://localhost:5173", "http://127.0.0.1:5173"}:
        raise ValueError("SERVICE_URL")
    message = EmailMessage()
    message["From"] = os.environ["SMTP_FROM"]
    message["To"] = email
    message["Subject"] = "Тестовый доступ в Кабинет Директора"
    message.set_content(f"Здравствуйте!\n\n{body}\n\nСсылка для входа: {link}")
    if html_body is not None:
        message.add_alternative(
            html_body.replace("{{SERVICE_URL}}", html.escape(link, quote=True)),
            subtype="html",
        )
    with smtplib.SMTP(os.environ["SMTP_HOST"], int(os.getenv("SMTP_PORT", "587")), timeout=10) as smtp:
        smtp.starttls(context=ssl.create_default_context())
        if os.getenv("SMTP_USER"):
            smtp.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
        smtp.send_message(message)


async def deliver(email, body, html_body=None):
    try:
        await asyncio.to_thread(send_invitation, email, body, html_body)
    except (KeyError, ValueError, OSError, smtplib.SMTPException) as exc:
        raise HTTPException(503, "Не удалось отправить приглашение. Проверьте настройки почты.") from exc


async def create_demo(conn, email):
    async with conn.transaction():
        org_id = await conn.fetchval("INSERT INTO organizations (name) VALUES ('Тестовая ОО') RETURNING id")
        name = f"Тестовая ОО №{org_id}"
        password = secrets.token_urlsafe(18)
        accounts = []
        users = {}
        for role, description in DEMO_ROLES.items():
            login = f"{role.lower()}_{org_id}@test.com"
            global_role = "DIRECTOR" if role == "DIRECTOR" else "SCHOOL_STAFF"
            password_hash = await asyncio.to_thread(hash_password, password)
            user_id = await conn.fetchval("""
                INSERT INTO users (email, password_hash, role_id, is_active, first_name)
                VALUES ($1, $2, (SELECT id FROM roles WHERE code=$3), TRUE, $4)
                ON CONFLICT (email) DO NOTHING RETURNING id
            """, login, password_hash, global_role, ORG_ROLE_LABELS[role])
            if user_id is None:
                raise HTTPException(409, "Тестовый логин занят. Повторите создание организации.")
            users[role] = user_id
            accounts.append((ORG_ROLE_LABELS[role], description, login))
            await conn.execute("""
                INSERT INTO organization_memberships (user_id, organization_id, org_role_code)
                VALUES ($1, $2, $3)
            """, user_id, org_id, role)
        await conn.execute("UPDATE organizations SET name=$2, director_user_id=$3 WHERE id=$1",
                           org_id, name, users["DIRECTOR"])
        await conn.execute("INSERT INTO buildings (organization_id, name) VALUES ($1, 'Учебный корпус')", org_id)
        await conn.execute("""
            INSERT INTO events (organization_id, title, starts_at, created_by)
            VALUES ($1, 'Знакомство с кабинетом', CURRENT_DATE + interval '1 day 10 hours', $2)
        """, org_id, users["ORG_ADMIN"])
        account_text = "\n\n".join(
            f"{label}\n{description}\nЛогин: {login}"
            for label, description, login in accounts
        )
        text_body = f"""Благодарим за проявленный интерес к сервису «Паспорт Школы. Хозяйственный модуль».

Для тестирования сервиса создана организация «{name}».

Данные для входа в тестовые кабинеты:

{account_text}

Общий пароль для всех четырёх кабинетов:
{password}

Чтобы сменить роль, выйдите из кабинета и войдите с другим логином.

В ожидании обратной связи от Вас просим направить её на эту почту с темой «Обратная связь по тестированию Кабинета Директора».

С уважением,
команда АНО «Институт Цифровой Трансформации Образования»"""
        html_accounts = "".join(
            f"<tr><td style=\"padding:10px 12px;border-bottom:1px solid #e5e7eb\"><strong>{html.escape(label)}</strong><br>"
            f"<span style=\"color:#4b5563\">{html.escape(description)}</span><br>"
            f"Логин: <code style=\"font-size:15px\">{html.escape(login)}</code></td></tr>"
            for label, description, login in accounts
        )
        html_body = f"""<!doctype html>
<html lang="ru"><body style="margin:0;background:#f3f4f6;color:#1f2937;font-family:Arial,sans-serif;line-height:1.5">
<div style="max-width:640px;margin:24px auto;background:#fff;border:1px solid #e5e7eb;border-radius:12px;overflow:hidden">
  <div style="padding:24px 28px;background:#37474f;color:#fff"><h1 style="margin:0;font-size:22px">Тестовый доступ в Кабинет Директора</h1></div>
  <div style="padding:28px">
    <p>Здравствуйте!</p>
    <p>Благодарим за проявленный интерес к сервису <strong>«Паспорт Школы. Хозяйственный модуль»</strong>.</p>
    <p>Для тестирования сервиса создана организация <strong>«{html.escape(name)}»</strong>.</p>
    <p><strong>Данные для входа в тестовые кабинеты</strong></p>
    <table style="width:100%;border:1px solid #e5e7eb;border-radius:8px;border-spacing:0">{html_accounts}</table>
    <p><strong>Общий пароль для всех четырёх кабинетов</strong></p>
    <p style="padding:12px 16px;background:#f3f4f6;border-radius:8px;font-size:18px"><code>{html.escape(password)}</code></p>
    <p><strong>Ссылка для входа</strong><br><a href="{{{{SERVICE_URL}}}}">{{{{SERVICE_URL}}}}</a></p>
    <p>Чтобы сменить роль, выйдите из кабинета и войдите с другим логином.</p>
    <p>В ожидании обратной связи от Вас просим направить её на эту почту с темой <strong>«Обратная связь по тестированию Кабинета Директора»</strong>.</p>
    <p>С уважением,<br><strong>команда АНО «Институт Цифровой Трансформации Образования»</strong></p>
  </div>
</div></body></html>"""
        await deliver(email, text_body, html_body)
    return {"organization_id": org_id}


async def provision(conn, email, organization_id):
    async with conn.transaction():
        password = secrets.token_urlsafe(18)
        user_id = await conn.fetchval("""
            INSERT INTO users (email, password_hash, role_id, is_active)
            VALUES ($1, $2, (SELECT id FROM roles WHERE code='SCHOOL_STAFF'), TRUE)
            ON CONFLICT (email) DO NOTHING RETURNING id
        """, email, hash_password(password))
        if user_id is None:
            user_id = await conn.fetchval("SELECT id FROM users WHERE email=$1 AND is_active", email)
            if user_id is None:
                raise HTTPException(409, "Аккаунт отключён")
            password = None
        added = await conn.fetchval("""
            INSERT INTO organization_memberships (user_id, organization_id, org_role_code)
            VALUES ($1, $2, $3) ON CONFLICT (user_id, organization_id) DO NOTHING RETURNING id
        """, user_id, organization_id, "STAFF")
        if added is None:
            raise HTTPException(409, "Пользователь уже состоит в организации")
        name = await conn.fetchval("SELECT name FROM organizations WHERE id=$1", organization_id)
        credentials = f"Пароль: {password}" if password else "Используйте ваш действующий пароль."
        await deliver(email, f"Организация «{name}»\nЛогин: {email}\n{credentials}")
    return {"organization_id": organization_id}


@router.post("/demo-admin", status_code=201)
async def demo_admin(payload: Invitation, user=Depends(get_current_user), conn=Depends(get_connection)):
    if not has_global_full_access(user):
        raise HTTPException(403, "Требуются права администратора системы")
    return await create_demo(conn, str(payload.email))


@router.post("/{organization_id:int}/members", status_code=201)
async def invite_member(organization_id: int, payload: Invitation, user=Depends(get_current_user), conn=Depends(get_connection)):
    if not has_global_full_access(user) and await org_role(conn, user, organization_id) != "ORG_ADMIN":
        raise HTTPException(403, "Требуются права администратора ОО")
    if not await conn.fetchval("SELECT id FROM organizations WHERE id=$1", organization_id):
        raise HTTPException(404, "Организация не найдена")
    return await provision(conn, str(payload.email), organization_id)
