"""Восстанавливает базу бота. Контейнер бота должен быть остановлен."""

import argparse
import asyncio
import json
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime
from pathlib import Path

from config import BACKUP_DIR, DB_PATH


def open_read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)


def validate_backup(conn: sqlite3.Connection) -> None:
    if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("резервная копия SQLite повреждена")
    tables = {name for name, in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if not {"users", "allowed_users", "settings", "meta"}.issubset(tables):
        raise ValueError("резервная копия не содержит базу Тайного Санты")


async def migrate_json(source: Path, destination: Path) -> None:
    from database import Database

    with source.open(encoding="utf-8") as file:
        data = json.load(file)
    if not isinstance(data, dict) or not any(key in data for key in ("users", "allowed_users", "settings")):
        raise ValueError("файл JSON не содержит базу Тайного Санты")
    database = Database(str(destination))
    database.json_legacy_path = str(source)
    await database.init()


def restore(source: Path, destination: Path, backup_dir: Path) -> None:
    if source.resolve() == destination.resolve():
        raise ValueError("резервная копия совпадает с текущей базой")
    with closing(open_read_only(source)) as incoming:
        validate_backup(incoming)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            backup_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            with tempfile.NamedTemporaryFile(
                dir=backup_dir, prefix=f"pre_restore_backup_{stamp}_", suffix=".db.tmp"
            ) as safety_file:
                with closing(open_read_only(destination)) as current:
                    with closing(sqlite3.connect(safety_file.name)) as safety:
                        current.backup(safety)
                        validate_backup(safety)
                # Оставляем готовую копию на диске до начала восстановления.
                ready = Path(safety_file.name).with_suffix("")
                ready.hardlink_to(safety_file.name)
            with closing(sqlite3.connect(destination)) as current:
                incoming.backup(current)
        else:
            with tempfile.TemporaryDirectory(dir=destination.parent) as temp_dir:
                staging = Path(temp_dir) / "database.db"
                with closing(sqlite3.connect(staging)) as target:
                    incoming.backup(target)
                staging.replace(destination)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup", type=Path)
    args = parser.parse_args()
    destination = Path(DB_PATH)
    if destination.suffix.lower() == ".json":
        destination = destination.with_suffix(".db")

    try:
        if args.backup.suffix == ".json":
            with tempfile.TemporaryDirectory() as temp_dir:
                staging = Path(temp_dir) / "database.db"
                asyncio.run(migrate_json(args.backup, staging))
                restore(staging, destination, Path(BACKUP_DIR))
        else:
            restore(args.backup, destination, Path(BACKUP_DIR))
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f"Восстановление прервано: {error}\n")


if __name__ == "__main__":
    main()
