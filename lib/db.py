"""
db.py: one place to talk to Neon (plain Postgres).

Two connection strings, both in .env:
  NEON_DATABASE_URL   owner role. Laptop scripts use it (can write).
  NEON_READONLY_URL   gcc_readonly role. The website uses it. It is granted SELECT only,
                      so a bug (or a stolen secret) still cannot change the data.

Three things worth knowing:
  * Neon's pooled endpoint doesn't support server-side prepared statements, so we pass
    prepare_threshold=None.
  * A free Neon database goes to sleep when idle. The first connection after that can
    fail or time out, so _connect() retries before giving up.
  * Supabase returned dates as text ("2026-09-15"); psycopg would return date objects.
    The whole app does date.fromisoformat(...) on those fields, so we tell psycopg to
    hand dates and timestamps back as text, exactly like before.

Everything raises DatabaseUnavailable when the database can't be reached, so callers
can show one short message instead of a traceback.
"""

import os
import time

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row
from psycopg.types.string import TextLoader

load_dotenv()

CONNECT_ATTEMPTS = 3          # Neon wakes up from idle in a few seconds
CONNECT_WAITS = (2, 5)        # seconds to wait before attempt 2 and 3
CONNECT_TIMEOUT = 15


class DatabaseUnavailable(RuntimeError):
    """The database could not be reached (asleep, offline, or the URL is wrong)."""


# --- dates as text, like Supabase did --------------------------------------
class _TextDate(TextLoader):
    """Keeps date / timestamp columns as the strings the rest of the code expects."""


def _as_text(conn: psycopg.Connection) -> None:
    for type_name in ("date", "timestamp", "timestamptz"):
        conn.adapters.register_loader(type_name, _TextDate)


def _url(write: bool) -> str:
    name = "NEON_DATABASE_URL" if write else "NEON_READONLY_URL"
    url = os.environ.get(name)
    if not url:
        raise DatabaseUnavailable(f"{name} is not set. Add it to .env (see .env.example).")
    return url


def _connect(write: bool) -> psycopg.Connection:
    last = None
    for attempt in range(CONNECT_ATTEMPTS):
        try:
            conn = psycopg.connect(
                _url(write),
                row_factory=dict_row,
                prepare_threshold=None,        # required by Neon's pooled endpoint
                connect_timeout=CONNECT_TIMEOUT,
                autocommit=True,
            )
            _as_text(conn)
            if not write:
                conn.read_only = True          # belt and braces on top of the read-only role
            return conn
        except psycopg.OperationalError as e:  # asleep, cold start, dropped network
            last = e
            if attempt < len(CONNECT_WAITS):
                time.sleep(CONNECT_WAITS[attempt])
    raise DatabaseUnavailable(str(last)) from last


_open: dict[bool, psycopg.Connection] = {}


def conn(write: bool = False) -> psycopg.Connection:
    """One reused connection per mode. Reopened if it was closed or dropped."""
    c = _open.get(write)
    if c is None or c.closed:
        c = _open[write] = _connect(write)
    return c


def _run(sql: str, params, write: bool, fetch: bool):
    """Runs the statement, reconnecting once if the pooled connection went stale."""
    for attempt in (1, 2):
        try:
            with conn(write).cursor() as cur:
                cur.execute(sql, params)
                return cur.fetchall() if fetch else cur.rowcount
        except psycopg.OperationalError as e:
            _open.pop(write, None)             # force a fresh connection
            if attempt == 2:
                raise DatabaseUnavailable(str(e)) from e


def query(sql: str, params=None, *, write: bool = False) -> list[dict]:
    """SELECT (or anything with RETURNING) -> list of dicts."""
    return _run(sql, params, write, fetch=True)


def execute(sql: str, params=None) -> int:
    """INSERT / UPDATE / DELETE on the owner connection -> number of rows touched."""
    return _run(sql, params, write=True, fetch=False)
