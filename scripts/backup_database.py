"""
Export the configured database to a SQL dump.

Usage:
    python scripts/backup_database.py --output backups/news_backup.sql
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import subprocess
from pathlib import Path

from app.config import settings


def _postgres_url(url: str) -> str:
    if url.startswith("postgresql+psycopg2://"):
        return "postgresql://" + url.removeprefix("postgresql+psycopg2://")
    return url


def _sqlite_path(url: str) -> str:
    if url.startswith("sqlite:///"):
        return url.removeprefix("sqlite:///")
    if url.startswith("sqlite://"):
        return url.removeprefix("sqlite://")
    return url


def backup_postgres(database_url: str, output_path: Path) -> None:
    command = ["pg_dump", "--clean", "--if-exists", "--no-owner", "--file", str(output_path), database_url]
    subprocess.run(command, check=True)


def backup_sqlite(database_url: str, output_path: Path) -> None:
    db_path = _sqlite_path(database_url)
    with sqlite3.connect(db_path) as conn, output_path.open("w", encoding="utf-8") as fh:
        for line in conn.iterdump():
            fh.write(f"{line}\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Export the news database to SQL.")
    parser.add_argument("--output", required=True, help="Destination SQL dump path")
    args = parser.parse_args()

    output_path = Path(args.output).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    database_url = os.getenv("DATABASE_URL") or settings.database_url
    if database_url.startswith("sqlite"):
        backup_sqlite(database_url, output_path)
    else:
        backup_postgres(_postgres_url(database_url), output_path)

    print(f"Database backup written to {output_path}")


if __name__ == "__main__":
    main()
