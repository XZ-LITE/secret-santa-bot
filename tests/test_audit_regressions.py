import asyncio
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import SendMessage
from openpyxl import load_workbook

import database
from database import Database
from handlers import admin
from restore import migrate_json, restore


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "BACKUP_DIR", str(tmp_path / "backups"))
    return Database(str(tmp_path / "data.db"))


@pytest.mark.asyncio
async def test_request_can_only_be_resolved_once_and_by_its_own_button(db):
    assert await db.add_access_request(42, {"request_id": "first"})
    assert not await db.add_access_request(42, {"request_id": "duplicate"})
    rejected, approved = await asyncio.gather(
        db.resolve_access_request(42, "first", approve=False),
        db.resolve_access_request(42, "first", approve=True),
    )
    assert (rejected is None) != (approved is None)
    if approved:
        assert await db.remove_allowed_user(42)
    assert await db.add_access_request(42, {"request_id": "second"})
    assert await db.resolve_access_request(42, "first", approve=True) is None
    assert (await db.get_access_request(42))["request_id"] == "second"
    assert not await db.check_access(42)


@pytest.mark.asyncio
async def test_registration_assigns_keys_without_reserving_and_excel_exports_literal_text(db):
    results = await asyncio.gather(
        db.add_user(10, "user", "male", "=1+1", "", display_name="Участник"),
        db.add_user(11, "other", "female", "Книга", ""),
    )
    assert results == [(True, ""), (True, "")]
    users = await db.get_all_users()
    assert users["10"]["key"] != users["11"]["key"]
    async with db._get_conn() as conn:
        assert await (await conn.execute("SELECT key FROM reserved_keys")).fetchall() == []
    workbook = load_workbook(await db.export_to_excel())
    try:
        wish = next(row[5] for row in workbook.active.iter_rows(min_row=2) if row[0].value == "10")
        assert wish.value == "=1+1"
        assert wish.data_type == "s"
    finally:
        workbook.close()


@pytest.mark.asyncio
async def test_restore_json_replaces_active_sqlite_and_keeps_previous_database(db, tmp_path):
    await db.add_user(1, "before", "male", "Книга", "")
    source = tmp_path / "legacy.json"
    source.write_text(json.dumps({"allowed_users": [55], "settings": {"total_participants": 3}}))
    incoming = tmp_path / "staging.db"
    await migrate_json(source, incoming)
    destination = tmp_path / "data.db"
    backup_dir = tmp_path / "backups"
    await asyncio.to_thread(restore, incoming, destination, backup_dir)

    assert await db.get_participants_count() == 0
    assert await db.get_allowed_users() == [55]
    assert await db.get_total_participants() == 3
    backup, = backup_dir.glob("pre_restore_backup_*.db")
    with closing(sqlite3.connect(backup)) as conn:
        assert conn.execute("SELECT user_id FROM users").fetchall() == [(1,)]

    corrupt = tmp_path / "corrupt.db"
    corrupt.write_text("invalid database")
    with pytest.raises(sqlite3.DatabaseError):
        await asyncio.to_thread(restore, corrupt, destination, backup_dir)
    assert await db.get_allowed_users() == [55]


@pytest.mark.asyncio
async def test_failed_moderation_and_reveal_can_be_retried(db, monkeypatch):
    monkeypatch.setattr(admin, "db", db)
    for uid in (10, 11):
        assert (await db.add_user(uid, f"user{uid}", "male", "Книга", ""))[0]
    assert await db.make_distribution()
    await db.save_pending_note("note", 10, 11, "question", "Какой цвет предпочитаете?")

    failed = {11}
    sent = []

    async def send_message(chat_id, text, **kwargs):
        if chat_id in failed:
            raise TelegramForbiddenError(method=SendMessage(chat_id=chat_id, text=text), message="unavailable")
        sent.append(chat_id)

    bot = SimpleNamespace(send_message=send_message)
    message = SimpleNamespace(photo=None, html_text="Модерация", edit_text=AsyncMock())
    callback = SimpleNamespace(
        data="mod_appr_note", message=message, answer=AsyncMock(),
        from_user=SimpleNamespace(username="admin", first_name="Admin"),
    )
    await admin.admin_approve_note(callback, bot)
    assert await db.get_pending_note("note")
    failed.clear()
    await admin.admin_approve_note(callback, bot)
    assert await db.get_pending_note("note") is None
    assert len(await db.get_anonymous_notes()) == 1

    failed.add(11)
    sent.clear()
    await admin.admin_reveal_do(callback, bot)
    assert not await db.is_reveal_done()
    assert await db.get_reveal_deliveries() == {10}
    failed.clear()
    await admin.admin_reveal_do(callback, bot)
    assert await db.is_reveal_done()
    assert sent == [10, 11]
    assert await db.reset_distribution()
    assert await db.get_reveal_deliveries() == set()


@pytest.mark.asyncio
async def test_current_broadcast_preview_only_and_long_text_is_split(monkeypatch):
    data = {}
    state = SimpleNamespace(
        get_data=AsyncMock(side_effect=lambda: dict(data)),
        update_data=AsyncMock(side_effect=lambda **kwargs: data.update(kwargs)),
        clear=AsyncMock(side_effect=data.clear),
    )
    message = SimpleNamespace(
        photo=None,
        html_text="<b>" + "&amp;" * 4065 + "</b>",
        answer=AsyncMock(),
    )
    assert await admin.prepare_and_show_broadcast_preview(
        message, state, [11], "Один участник", "Объявление", "admin_broadcasts_menu", None
    )
    assert message.answer.await_count == 2
    body, meta = message.answer.await_args_list
    assert admin._telegram_html_length(body.args[0]) < 4096
    assert body.kwargs["reply_markup"] is None
    button = meta.kwargs["reply_markup"].inline_keyboard[0][0]
    preview_id = data["broadcast_id"]
    assert button.callback_data == f"broadcast_confirm_send_{preview_id}"

    message.answer.return_value = SimpleNamespace(edit_text=AsyncMock())
    callback = SimpleNamespace(data="broadcast_confirm_send_old", message=message, answer=AsyncMock())
    send = AsyncMock(return_value=(True, None))
    monkeypatch.setattr(admin, "send_message_safe", send)
    await admin.broadcast_confirm_send_handler(callback, state, None)
    assert not send.await_count
    assert data["broadcast_id"] == preview_id
    callback.data = button.callback_data
    await admin.broadcast_confirm_send_handler(callback, state, None)
    await admin.broadcast_confirm_send_handler(callback, state, None)
    assert send.await_count == 1


@pytest.mark.asyncio
async def test_admin_can_navigate_pending_requests(db, monkeypatch):
    monkeypatch.setattr(admin, "db", db)
    for uid in range(1, 10):
        assert await db.add_access_request(uid, {"full_name": f"Участник {uid}", "request_id": "pending"})
    message = SimpleNamespace(edit_text=AsyncMock())
    callback = SimpleNamespace(data="admin_pending_requests", message=message, answer=AsyncMock())
    await admin.admin_pending_requests(callback)
    markup = message.edit_text.await_args.kwargs["reply_markup"]
    buttons = [button.callback_data for row in markup.inline_keyboard for button in row]
    assert "approve_user_1_pending" in buttons
    assert "approve_user_9_pending" not in buttons
    assert "admin_pending_requests_1" in buttons

    callback.data = "admin_pending_requests_1"
    await admin.admin_pending_requests(callback)
    markup = message.edit_text.await_args.kwargs["reply_markup"]
    buttons = [button.callback_data for row in markup.inline_keyboard for button in row]
    assert "approve_user_9_pending" in buttons
    assert "admin_pending_requests_0" in buttons
