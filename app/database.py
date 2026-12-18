from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATABASE_PATH = PROJECT_ROOT / "data" / "devlog.sqlite3"

USERS = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

PROJECTS = """
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    genre TEXT NOT NULL DEFAULT '',
    engine TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'in_development',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
"""

ENTRIES = """
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    entry_date TEXT NOT NULL,
    completed TEXT NOT NULL,
    difficulties TEXT NOT NULL DEFAULT '',
    next_step TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'other',
    minutes_spent INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
"""

TASKS = """
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'planned',
    priority TEXT NOT NULL DEFAULT 'medium',
    due_date TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
"""


def username_key(username: str) -> str:
    return username.strip().casefold()


def _ensure_cascade(
    connection: sqlite3.Connection, table: str, definition: str, column: str, parent: str
) -> None:
    connection.execute(f"CREATE TABLE IF NOT EXISTS {table} ({definition})")
    for key in connection.execute(f"PRAGMA foreign_key_list({table})"):
        if (key["from"], key["table"], key["to"], key["on_delete"]) == (
            column, parent, "id", "CASCADE"
        ):
            return

    # SQLite не позволяет заменить правило удаления через ALTER COLUMN.
    # Копируем по именам: в старых базах порядок столбцов может отличаться.
    sequence = connection.execute(
        "SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)
    ).fetchone()
    old_columns = connection.execute(f"PRAGMA table_info({table})").fetchall()
    columns = ", ".join('"' + row["name"].replace('"', '""') + '"' for row in old_columns)
    objects = connection.execute(
        "SELECT sql FROM sqlite_master WHERE tbl_name = ? "
        "AND type IN ('index', 'trigger') AND sql IS NOT NULL", (table,)
    ).fetchall()
    connection.execute(f"CREATE TABLE {table}_new ({definition})")
    connection.execute(f"INSERT INTO {table}_new ({columns}) SELECT {columns} FROM {table}")
    connection.execute(f"DROP TABLE {table}")
    connection.execute(f"ALTER TABLE {table}_new RENAME TO {table}")
    for row in objects:
        connection.execute(row["sql"])
    if sequence:
        connection.execute(
            "UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = ?",
            (sequence["seq"], table),
        )


def _add_column_if_missing(connection: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    columns = {
        row["name"]
        for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
    }
    if column not in columns:
        connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _database_path() -> Path:
    configured_path = os.getenv("DATABASE_PATH")
    return Path(configured_path).expanduser() if configured_path else DEFAULT_DATABASE_PATH


@contextmanager
def get_connection():
    database_path = _database_path()
    database_path.parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(database_path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.create_function("username_key", 1, username_key, deterministic=True)
    connection.execute("PRAGMA foreign_keys = ON")

    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def init_database() -> None:
    with get_connection() as connection:
        # При замене projects нельзя удалять её дочерние строки. Проверяем
        # все связи перед фиксацией, затем это соединение закрывается.
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(USERS)
        try:
            connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username_key "
                "ON users(username_key(username))"
            )
        except sqlite3.IntegrityError as error:
            raise RuntimeError(
                "В базе есть имена, совпадающие без учёта регистра. "
                "Переименуйте дубликаты перед обновлением."
            ) from error

        _ensure_cascade(connection, "projects", PROJECTS, "user_id", "users")
        _ensure_cascade(connection, "entries", ENTRIES, "project_id", "projects")
        _ensure_cascade(connection, "tasks", TASKS, "project_id", "projects")
        _add_column_if_missing(connection, "projects", "genre", "TEXT NOT NULL DEFAULT ''")
        _add_column_if_missing(connection, "projects", "engine", "TEXT NOT NULL DEFAULT ''")
        _add_column_if_missing(
            connection,
            "projects",
            "status",
            "TEXT NOT NULL DEFAULT 'in_development'",
        )
        _add_column_if_missing(connection, "entries", "category", "TEXT NOT NULL DEFAULT 'other'")
        _add_column_if_missing(connection, "entries", "minutes_spent", "INTEGER NOT NULL DEFAULT 0")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_projects_user_id ON projects(user_id)")
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_entries_project_date "
            "ON entries(project_id, entry_date DESC, id DESC)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_tasks_project_status_due "
            "ON tasks(project_id, status, due_date)"
        )
        if connection.execute("PRAGMA foreign_key_check").fetchone():
            raise RuntimeError("Нарушены связи между таблицами. Обновление отменено.")
