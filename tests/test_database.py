import os
import pytest
from openpyxl import load_workbook

import database as database_module
from database import Database


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    db_file = tmp_path / "database.json"
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    monkeypatch.setattr(database_module, "BACKUP_DIR", str(backup_dir))
    return Database(str(db_file))


@pytest.mark.asyncio
async def test_cache_avoids_repeated_disk_reads(temp_db, monkeypatch):
    calls = 0
    original_load = temp_db._load_from_disk

    async def counting_load():
        nonlocal calls
        calls += 1
        return await original_load()

    monkeypatch.setattr(temp_db, "_load_from_disk", counting_load)

    key = await temp_db.generate_unique_key()
    ok, reason = await temp_db.add_user(101, "alice", "female", "Book", "https://example.com", key, "Alice")
    assert ok is True
    assert reason == ""
    assert calls == 1

    # Повторные чтения должны идти из кэша
    user = await temp_db.get_user(101)
    assert user is not None
    assert user["username"] == "alice"
    assert await temp_db.get_participants_count() == 1
    assert calls == 1

    # Мутация словаря, полученного из get_user, не должна портить кэш
    user["username"] = "corrupted"
    fresh_user = await temp_db.get_user(101)
    assert fresh_user["username"] == "alice"


@pytest.mark.asyncio
async def test_cache_not_updated_when_write_fails(temp_db, monkeypatch):
    await temp_db.set_total_participants(10)
    assert await temp_db.get_total_participants() == 10

    def fail_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail_replace)

    with pytest.raises(OSError, match="disk full"):
        await temp_db.set_total_participants(99)

    assert await temp_db.get_total_participants() == 10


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


@pytest.mark.asyncio
async def test_manual_distribution_prevents_deadlock_without_partial_mutation(temp_db):
    await temp_db.set_total_participants(3)
    for uid in (1, 2, 3):
        key = await temp_db.generate_unique_key()
        ok, _ = await temp_db.add_user(uid, f"u{uid}", "male", "Wish", "", key, f"U{uid}")
        assert ok is True

    # 1 -> 2 допустимо (остаются дарители {2, 3}, получатели {1, 3})
    assert await temp_db.manual_distribution(1, 2) is True
    # 2 -> 1 недопустимо: тогда останется 3 -> 3 (самодарение)
    assert await temp_db.manual_distribution(2, 1) is False

    # Убеждаемся, что у пользователя 2 не осталось частичного назначения ни в кэше, ни на диске
    user2 = await temp_db.get_user(2)
    assert user2["gift_to_user_id"] is None

    temp_db.invalidate_cache()
    user2_disk = await temp_db.get_user(2)
    assert user2_disk["gift_to_user_id"] is None


@pytest.mark.asyncio
async def test_export_to_excel_without_pandas(temp_db):
    key1 = await temp_db.generate_unique_key()
    key2 = await temp_db.generate_unique_key()
    await temp_db.add_user(1, "santa1", "male", "Mug", "https://example.com/1", key1, "Иван")
    await temp_db.add_user(2, "santa2", "female", "Tea", "", key2, "Анна")
    await temp_db.make_distribution()

    excel_path = await temp_db.export_to_excel()
    assert os.path.exists(excel_path)

    wb = load_workbook(excel_path)
    assert "Участники" in wb.sheetnames
    ws = wb["Участники"]
    headers = [cell.value for cell in ws[1]]
    assert "ID" in headers
    assert "Дарит ID" in headers
    assert ws.max_row == 3
