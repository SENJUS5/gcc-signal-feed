"""
neon_setup.py: build the database in Neon. Run once, before migrate_to_neon.py.

What it does:
  1. runs sql/neon/01_schema.sql      tables, pgvector, indexes
  2. runs sql/neon/02_search_fns.sql  the three search functions for the Ask box
  3. runs sql/neon/03_readonly_role.sql with a freshly generated password, creating the
     gcc_readonly role the website uses, and writes NEON_READONLY_URL into .env.

The password is generated here, written straight to .env, and never printed. Re-running
is safe: it keeps the password already in .env instead of making a new one, so a
deployed site doesn't stop working.

Run from the project root:  python scripts/neon_setup.py
"""

import os
import secrets
import sys
import urllib.parse as urlparse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from psycopg import sql as pgsql                 # noqa: E402

from lib import db                               # noqa: E402

SQL_DIR = ROOT / "sql" / "neon"
ENV_FILE = ROOT / ".env"
RO_USER = "gcc_readonly"


def readonly_url(owner_url: str, password: str) -> str:
    """Same host, same database, different user: owner URL with the user+password swapped."""
    parts = urlparse.urlsplit(owner_url)
    host = parts.netloc.split("@", 1)[-1]        # drop the owner's user:password
    userinfo = f"{urlparse.quote(RO_USER, safe='')}:{urlparse.quote(password, safe='')}"
    return urlparse.urlunsplit((parts.scheme, f"{userinfo}@{host}", parts.path, parts.query, parts.fragment))


def existing_password() -> str | None:
    """The password already in .env, so re-running doesn't invalidate a deployed site."""
    for line in ENV_FILE.read_text().splitlines():
        if line.startswith("NEON_READONLY_URL="):
            pw = urlparse.urlsplit(line.split("=", 1)[1].strip()).password
            if pw:
                return urlparse.unquote(pw)
    return None


def write_env(url: str) -> None:
    """Replace NEON_READONLY_URL in .env, or add it. Nothing else in the file is touched."""
    lines = ENV_FILE.read_text().splitlines()
    new_line = f"NEON_READONLY_URL={url}"
    for i, line in enumerate(lines):
        if line.startswith("NEON_READONLY_URL="):
            lines[i] = new_line
            break
    else:
        lines += ["# Neon: read-only role for the website (created by scripts/neon_setup.py)", new_line]
    ENV_FILE.write_text("\n".join(lines) + "\n")


def run_file(conn, name: str, password: str | None = None) -> None:
    text = (SQL_DIR / name).read_text()
    if password is not None:
        # Quote the password the way Postgres wants it, then drop it into the SQL.
        literal = pgsql.Literal(password).as_string(conn)
        text = text.replace("__RO_PASSWORD__", literal)
    with conn.cursor() as cur:
        cur.execute(text)
    print(f"  ran {name}")


def main() -> None:
    conn = db.conn(write=True)
    print("Connected to Neon as the owner role.\n")

    run_file(conn, "01_schema.sql")
    run_file(conn, "02_search_fns.sql")

    password = existing_password() or secrets.token_urlsafe(24)
    run_file(conn, "03_readonly_role.sql", password=password)
    write_env(readonly_url(os.environ["NEON_DATABASE_URL"], password))
    print(f"  {RO_USER} role ready; NEON_READONLY_URL written to .env (not printed)")

    with conn.cursor() as cur:
        cur.execute("select tablename from pg_tables where schemaname = 'public' order by tablename")
        tables = [r["tablename"] for r in cur.fetchall()]
        # Our own functions only: pgvector installs about a hundred of its own in public.
        cur.execute("""select proname from pg_proc
                        where pronamespace = 'public'::regnamespace
                          and proname in ('or_tsquery', 'article_semantic_search',
                                          'article_keyword_search', 'article_hybrid_search')
                        order by proname""")
        funcs = [r["proname"] for r in cur.fetchall()]
    print(f"\nTables:    {', '.join(tables)}")
    print(f"Functions: {', '.join(funcs)}")
    print("\nNext:  python scripts/migrate_to_neon.py")


if __name__ == "__main__":
    main()
