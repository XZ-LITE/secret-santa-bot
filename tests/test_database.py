import json
import os
import aiosqlite
import pytest
from openpyxl import load_workbook

import database as database_module
from database import Database


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    db_file = tmp_path / "database.db"
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    monkeypatch.setattr(database_module, "BACKUP_DIR", str(backup_dir))
    return Database(str(db_file))


@pytest.mark.asyncio
async def test_legacy_json_auto_migration(tmp_path, monkeypatch):
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    monkeypatch.setattr(database_module, "BACKUP_DIR", str(backup_dir))

    legacy_json = tmp_path / "database.json"
    legacy_payload = {
        "users": {
            "101": {
                "username": "alice",
                "display_name": "Алиса",
                "gender": "female",
                "wish": "Книга",
                "wish_link": "https://example.com/book",
                "key": 12345,
                "gift_to_user_id": 102,
                "gift_to_gender": "male",
                "gift_to_name": "Боб",
                "registered": True,
                "wish_changes": 1,
                "gender_changed": True,
                "registration_date": "2026-12-01T10:00:00",
                "last_reminder": None,
            },
            "102": {
                "username": "bob",
                "display_name": "Боб",
                "gender": "male",
                "wish": "Кружка",
                "wish_link": "",
                "key": 54321,
                "gift_to_user_id": 101,
                "gift_to_gender": "female",
                "gift_to_name": "Алиса",
                "registered": True,
                "wish_changes": 0,
                "gender_changed": False,
                "registration_date": "2026-12-01T10:05:00",
                "last_reminder": None,
            },
        },
        "participants": [101, 102],
        "allowed_users": [101, 102, 103],
        "auto_distribution_done": True,
        "manual_distributions": [
            {"giver_id": 101, "receiver_id": 102, "timestamp": "2026-12-01T11:00:00"}
        ],
        "next_key": 100005,
        "reserved_keys": [77777],
        "access_requests": {"999": {"username": "new_user", "first_name": "New"}},
        "anonymous_notes": [
            {
                "from_user_id": 101,
                "to_user_id": 102,
                "type": "question",
                "text": "Какой цвет?",
                "timestamp": "2026-12-01T12:00:00",
            }
        ],
        "pending_notes": {
            "n1": {
                "note_id": "n1",
                "sender_id": 102,
                "target_id": 101,
                "note_type": "reply",
                "sender_role": "receiver",
                "text": "Синий",
                "created_at": "2026-12-01T12:05:00",
            }
        },
        "notes_stats": {"sent": 5, "approved": 3, "rejected": 1},
        "settings": {
            "total_participants": 15,
            "anonymity_mode": "name",
            "filter_enabled": False,
            "moderation_enabled": True,
            "chat_enabled": True,
            "reveal_done": True,
        },
    }
    legacy_json.write_text(json.dumps(legacy_payload, ensure_ascii=False), encoding="utf-8")

    # Имитируем старый .env с DB_PATH=.../database.json
    db = Database(str(legacy_json))
    await db.init()

    assert db.db_path.endswith(".db")
    assert os.path.exists(db.db_path)
    assert await db.get_total_participants() == 15
    assert await db.get_anonymity_mode() == "name"
    assert await db.is_filter_enabled() is False
    assert await db.is_reveal_done() is True
    assert await db.get_allowed_users() == [101, 102, 103]
    assert await db.get_unregistered_users() == [103]
    assert await db.is_distribution_done() is True

    alice = await db.get_user(101)
    assert alice is not None
    assert alice["display_name"] == "Алиса"
    assert alice["wish_changes"] == 1
    assert alice["gender_changed"] is True
    assert await db.get_santa_for_user(102) == 101
    assert await db.get_receiver_for_user(101) == 102

    req = await db.get_access_request(999)
    assert req == {"username": "new_user", "first_name": "New"}

    notes = await db.get_anonymous_notes()
    assert len(notes) == 1
    assert notes[0]["text"] == "Какой цвет?"

    pending = await db.pop_pending_note("n1")
    assert pending is not None
    assert pending["text"] == "Синий"
    assert await db.get_pending_note("n1") is None

    assert await db.get_notes_stats() == {"sent": 5, "approved": 3, "rejected": 1}


@pytest.mark.asyncio
async def test_registration_search_and_updates(temp_db):
    await temp_db.set_total_participants(5)
    assert await temp_db.add_allowed_user(10) is True
    assert await temp_db.add_allowed_user(10) is False

    key = await temp_db.generate_unique_key()
    ok, reason = await temp_db.add_user(10, "ivan", "male", "Кофе", "https://example.com", key, "Иван")
    assert ok is True
    assert reason == ""

    assert await temp_db.is_user_registered(10) is True
    found = await temp_db.search_users(str(key))
    assert len(found) == 1
    assert found[0][0] == "10"

    assert await temp_db.update_wish(10, "Чай", "") is True
    assert await temp_db.update_wish(10, "Какао", "") is True
    assert await temp_db.update_wish(10, "Сок", "") is True
    # Лимит 3 правки исчерпан
    assert await temp_db.update_wish(10, "Вода", "") is False

    assert await temp_db.update_gender(10, "female") is True
    assert await temp_db.update_gender(10, "male") is False


@pytest.mark.asyncio
async def test_make_distribution_complete_and_valid(temp_db):
    await temp_db.set_total_participants(4)
    for uid, gender in [(1, "male"), (2, "female"), (3, "male"), (4, "female")]:
        key = await temp_db.generate_unique_key()
        ok, _ = await temp_db.add_user(uid, f"user{uid}", gender, "Gift", "", key, f"User {uid}")
        assert ok is True

    assert await temp_db.make_distribution() is True
    assert await temp_db.is_distribution_done() is True

    users = await temp_db.get_all_users()
    receivers = set()
    for uid_str, udata in users.items():
        rec = udata["gift_to_user_id"]
        assert rec is not None
        assert rec != int(uid_str)
        receivers.add(rec)

    assert receivers == {1, 2, 3, 4}
    pairs = await temp_db.get_distribution_pairs()
    assert len(pairs) == 4

    assert await temp_db.reset_distribution() is True
    assert await temp_db.is_distribution_done() is False


@pytest.mark.asyncio
async def test_manual_distribution_prevents_deadlock_without_partial_mutation(temp_db):
    await temp_db.set_total_participants(3)
    for uid in (1, 2, 3):
        key = await temp_db.generate_unique_key()
        ok, _ = await temp_db.add_user(uid, f"u{uid}", "male", "Wish", "", key, f"U{uid}")
        assert ok is True

    assert await temp_db.manual_distribution(1, 2) is True
    assert await temp_db.manual_distribution(2, 1) is False

    user2 = await temp_db.get_user(2)
    assert user2["gift_to_user_id"] is None


@pytest.mark.asyncio
async def test_anonymous_notes_rate_limit_and_stats(temp_db):
    for _ in range(5):
        await temp_db.save_anonymous_note(1, 2, "question", "Привет")
    assert await temp_db.check_anonymous_rate_limit(1, limit=5, window_seconds=60) is False
    assert await temp_db.check_anonymous_rate_limit(2, limit=5, window_seconds=60) is True

    await temp_db.increment_notes_stat("sent")
    await temp_db.increment_notes_stat("sent")
    await temp_db.increment_notes_stat("approved")
    assert await temp_db.get_notes_stats() == {"sent": 2, "approved": 1, "rejected": 0}


@pytest.mark.asyncio
async def test_create_backup_and_export_to_excel(temp_db):
    key1 = await temp_db.generate_unique_key()
    key2 = await temp_db.generate_unique_key()
    await temp_db.add_user(1, "santa1", "male", "Mug", "https://example.com/1", key1, "Иван")
    await temp_db.add_user(2, "santa2", "female", "Tea", "", key2, "Анна")
    await temp_db.make_distribution()

    backup_path = await temp_db.create_backup()
    assert backup_path.endswith(".db")
    assert os.path.exists(backup_path)
    async with aiosqlite.connect(backup_path) as conn:
        cur = await conn.execute("SELECT COUNT(*) FROM users")
        row = await cur.fetchone()
        assert row[0] == 2

    excel_path = await temp_db.export_to_excel()
    assert os.path.exists(excel_path)
    wb = load_workbook(excel_path)
    assert "Участники" in wb.sheetnames
    ws = wb["Участники"]
    headers = [cell.value for cell in ws[1]]
    assert "ID" in headers
    assert "Дарит ID" in headers
    assert ws.max_row == 3


@pytest.mark.asyncio
async def test_migration_handles_missing_or_duplicate_keys_and_cleanup(tmp_path, monkeypatch):
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    monkeypatch.setattr(database_module, "BACKUP_DIR", str(backup_dir))

    legacy_json = tmp_path / "database.json"
    legacy_payload = {
        "users": {
            "1": {"username": "u1", "gender": "male", "wish": "w1", "wish_link": "", "key": None},
            "2": {"username": "u2", "gender": "female", "wish": "w2", "wish_link": "", "key": 12345},
            "3": {"username": "u3", "gender": "male", "wish": "w3", "wish_link": "", "key": 12345},
        },
        "allowed_users": [1, 2, 3],
        "reminders_sent": {"1": "2026-12-01T10:00:00"},
        "access_requests": {"1": {"username": "u1"}},
    }
    legacy_json.write_text(json.dumps(legacy_payload), encoding="utf-8")

    db = Database(str(legacy_json))
    await db.init()

    users = await db.get_all_users()
    keys = {u["key"] for u in users.values()}
    assert len(keys) == 3
    assert all(k > 0 for k in keys)

    # Проверяем release_reserved_key
    reserved = await db.generate_unique_key()
    await db.release_reserved_key(reserved)
    async with aiosqlite.connect(db.db_path) as conn:
        row = await (await conn.execute("SELECT 1 FROM reserved_keys WHERE key = ?", (reserved,))).fetchone()
        assert row is None

    # Проверяем очистку reminders_sent и access_requests при remove_allowed_user
    assert await db.remove_allowed_user(1) is True
    assert await db.get_last_reminder(1) is None
    assert await db.get_access_request(1) is None


@pytest.mark.asyncio
async def test_pair_exclusions_in_distribution_and_cleanup(temp_db):
    await temp_db.set_total_participants(4)
    for uid in (1, 2, 3, 4):
        key = await temp_db.generate_unique_key()
        ok, _ = await temp_db.add_user(uid, f"u{uid}", "male", "Gift", "", key, f"U{uid}")
        assert ok is True

    # Запрещаем 1 <-> 2 и 3 <-> 4 (остаются только перекрёстные варианты)
    assert await temp_db.add_pair_exclusion(1, 2, mutual=True) is True
    assert await temp_db.add_pair_exclusion(3, 4, mutual=True) is True
    assert len(await temp_db.get_pair_exclusions()) == 4

    assert await temp_db.make_distribution() is True
    users = await temp_db.get_all_users()
    assert users["1"]["gift_to_user_id"] in (3, 4)
    assert users["2"]["gift_to_user_id"] in (3, 4)
    assert users["3"]["gift_to_user_id"] in (1, 2)
    assert users["4"]["gift_to_user_id"] in (1, 2)

    # При сбросе распределения исключения сохраняются
    assert await temp_db.reset_distribution() is True
    assert len(await temp_db.get_pair_exclusions()) == 4

    # Если запретить 1 дарить всем остальным (3 и 4 тоже), распределение невозможно
    await temp_db.add_pair_exclusion(1, 3, mutual=False)
    await temp_db.add_pair_exclusion(1, 4, mutual=False)
    assert await temp_db.make_distribution() is False

    # Удаление конкретного и очистка всех
    assert await temp_db.remove_pair_exclusion(1, 3, mutual=False) is True
    assert await temp_db.clear_pair_exclusions() > 0
    assert await temp_db.get_pair_exclusions() == []


@pytest.mark.asyncio
async def test_auto_backup_rotation(temp_db, tmp_path):
    backup_dir = tmp_path / "backups"
    # Создаём несколько фиктивных автобэкапов
    for i in range(1, 6):
        (backup_dir / f"auto_backup_20261201_00000{i}.db").write_bytes(b"old")
    # Ручной бэкап не должен удаляться ротацией автобэкапов
    manual_file = backup_dir / "backup_20261201_000000.db"
    manual_file.write_bytes(b"manual")

    auto_path = await temp_db.create_backup(prefix="auto_backup")
    assert os.path.basename(auto_path).startswith("auto_backup_")

    removed = temp_db.rotate_auto_backups(keep=3)
    assert removed == 3
    remaining_auto = [f for f in os.listdir(backup_dir) if f.startswith("auto_backup_")]
    assert len(remaining_auto) == 3
    assert manual_file.exists()


@pytest.mark.asyncio
async def test_manual_distribution_respects_exclusions_and_multi_node_deadlock(temp_db):
    await temp_db.set_total_participants(4)
    for uid in (1, 2, 3, 4):
        key = await temp_db.generate_unique_key()
        ok, _ = await temp_db.add_user(uid, f"u{uid}", "male", "Wish", "", key, f"U{uid}")
        assert ok is True

    # Запрещаем 1 -> 2 и 3 <-> 4 (остаётся 3 -> 1/2, 4 -> 1/2)
    await temp_db.add_pair_exclusion(1, 2, mutual=False)
    await temp_db.add_pair_exclusion(3, 4, mutual=True)

    # Прямое нарушение исключения должно отклоняться
    assert await temp_db.manual_distribution(1, 2) is False

    # Если 1 -> 3 и 2 -> 4, то для 3 и 4 остаются только получатели 1 и 2 (валидно)
    assert await temp_db.manual_distribution(1, 3) is True
    assert await temp_db.manual_distribution(2, 4) is True
    assert await temp_db.make_distribution() is True
    assert await temp_db.is_distribution_done() is True

    # Сбросим и проверим тупик на нескольких оставшихся узлах:
    # При запрете 3 <-> 4 назначение 1 -> 2 сразу создаёт тупик (и 3, и 4 могут дарить только 1)
    await temp_db.reset_distribution()
    await temp_db.clear_pair_exclusions()
    await temp_db.add_pair_exclusion(3, 4, mutual=True)
    assert await temp_db.manual_distribution(1, 2) is False
    # 1 -> 3 валидно, но следом 2 -> 1 оставляет (3, 4) -> (2, 4), где 4 не может дарить 4
    assert await temp_db.manual_distribution(1, 3) is True
    assert await temp_db.manual_distribution(2, 1) is False


@pytest.mark.asyncio
async def test_anonymous_rate_limit_includes_pending_notes(temp_db):
    for i in range(5):
        await temp_db.save_pending_note(f"n{i}", 10, 20, "question", f"Вопрос {i}")
    assert await temp_db.check_anonymous_rate_limit(10, limit=5, window_seconds=60) is False
    assert await temp_db.check_anonymous_rate_limit(20, limit=5, window_seconds=60) is True


@pytest.mark.asyncio
async def test_update_wish_and_gender_blocked_after_partial_distribution(temp_db):
    await temp_db.set_total_participants(3)
    for uid in (1, 2, 3):
        key = await temp_db.generate_unique_key()
        await temp_db.add_user(uid, f"u{uid}", "male", "Wish", "", key, f"U{uid}")

    # 1 дарит 2, при этом у 2 gift_to_user_id ещё None
    assert await temp_db.manual_distribution(1, 2) is True
    assert await temp_db.update_wish(2, "New", "") is False
    assert await temp_db.update_gender(2, "female") is False


@pytest.mark.asyncio
async def test_registration_deadline_persisted_on_init(temp_db):
    await temp_db.init()
    async with temp_db._get_conn() as conn:
        cur = await conn.execute("SELECT value FROM settings WHERE key = 'registration_deadline'")
        row = await cur.fetchone()
        assert row is not None
        assert row["value"]



