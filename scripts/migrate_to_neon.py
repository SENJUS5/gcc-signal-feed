"""
migrate_to_neon.py: copy the data out of Supabase into Neon. Run once, after neon_setup.py.

Supabase is only ever READ, with the anon (read-only) key, so the old project cannot be
changed by this script.

Copies gccs -> articles -> signals, in that order (articles point at gccs, signals point
at both), keeping the original id of every row so the links still match. Embeddings come
across too. The two generated columns (articles.fts, signals.direction) are skipped:
Postgres rebuilds them from the data itself.

Safe to re-run: it clears the three Neon tables first, then copies everything again.

Run from the project root:  python scripts/migrate_to_neon.py
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv      # noqa: E402
from supabase import create_client  # noqa: E402

from lib import db                  # noqa: E402

load_dotenv()

# Columns to copy, per table. Generated columns (articles.fts, signals.direction) are left out.
COLUMNS = {
    "gccs": ["id", "name", "parent_company", "hq_country", "industry", "india_cities",
             "website", "is_verified_gcc", "verified_source", "created_at"],
    "articles": ["id", "gcc_id", "url", "title", "publisher", "published_at", "content",
                 "content_hash", "embedding", "processed_at", "extract_error", "created_at"],
    "signals": ["id", "gcc_id", "article_id", "signal_type", "city", "signal_date", "summary",
                "strength", "headcount", "evidence", "extracted_by", "created_at"],
}

# embedding is a vector column: the value arrives from Supabase as the text "[0.1, 0.2, ...]",
# so it needs an explicit cast on the way in.
CASTS = {"embedding": "::vector"}


def read_supabase() -> dict[str, list[dict]]:
    """Read-only: the anon key cannot write, and we only ever select."""
    client = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_ANON_KEY"])
    out = {}
    for table, cols in COLUMNS.items():
        rows = client.table(table).select(",".join(cols)).order("id").execute().data
        out[table] = rows
        print(f"  read {len(rows):>3} rows from Supabase {table}")
    return out


def as_list(value):
    """An embedding can arrive as a list or as its text form; Postgres wants the text form."""
    if value is None or isinstance(value, str):
        return value
    return "[" + ",".join(str(x) for x in value) + "]"


def insert(conn, table: str, rows: list[dict]) -> None:
    cols = COLUMNS[table]
    targets = ", ".join(cols)
    values = ", ".join(f"%({c})s{CASTS.get(c, '')}" for c in cols)
    # OVERRIDING SYSTEM VALUE: id is "generated always", and we want the original ids.
    sql = f"insert into {table} ({targets}) overriding system value values ({values})"
    payload = [{c: as_list(r[c]) if c == "embedding" else r[c] for c in cols} for r in rows]
    with conn.cursor() as cur:
        cur.executemany(sql, payload)


def reset_sequences(conn) -> None:
    """Point each id sequence past the highest id copied, so new rows don't clash."""
    with conn.cursor() as cur:
        for table in COLUMNS:
            cur.execute(f"""
                select setval(pg_get_serial_sequence('{table}', 'id'),
                              coalesce((select max(id) from {table}), 1))
            """)


def main() -> None:
    print("Reading Supabase (read-only, anon key):")
    data = read_supabase()

    conn = db.conn(write=True)
    print("\nWriting Neon (owner role):")
    with conn.transaction():                       # all three tables, or none
        with conn.cursor() as cur:
            cur.execute("truncate signals, articles, gccs restart identity cascade")
        for table in COLUMNS:                      # gccs -> articles -> signals
            insert(conn, table, data[table])
            print(f"  wrote {len(data[table]):>3} rows to Neon {table}")
        reset_sequences(conn)
    print("\nDone. Check it with:  python scripts/verify_migration.py")


if __name__ == "__main__":
    main()
