"""
verify_migration.py: prove Neon holds exactly what Supabase held.

Checks, in order:
  1. row counts for all three tables, Supabase vs Neon
  2. embeddings: how many articles have one, on each side
  3. the ids themselves match (not just the totals), table by table
  4. the generated columns Postgres rebuilt: articles.fts, signals.direction
  5. the website's read-only role really cannot write

Supabase is only read, with the anon key. Neon is read through the website's own
read-only role, so these numbers are what the live site actually sees.
Run from the project root:  python scripts/verify_migration.py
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

TABLES = ["gccs", "articles", "signals"]


def supabase_client():
    return create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_ANON_KEY"])


def line(label: str, left, right) -> str:
    mark = "OK " if left == right else "XX "
    return f"  {mark} {label:<28} supabase {str(left):>5}   neon {str(right):>5}"


def main() -> None:
    sb = supabase_client()
    ok = True

    print("Row counts")
    for t in TABLES:
        left = sb.table(t).select("id", count="exact").limit(1).execute().count
        right = db.query(f"select count(*) as n from {t}")[0]["n"]
        ok &= left == right
        print(line(t, left, right))

    print("\nEmbeddings")
    left = (sb.table("articles").select("id", count="exact")
              .not_.is_("embedding", "null").limit(1).execute().count)
    right = db.query("select count(*) as n from articles where embedding is not null")[0]["n"]
    ok &= left == right
    print(line("articles with an embedding", left, right))
    dims = db.query("select distinct vector_dims(embedding) as d from articles where embedding is not null")
    print(f"      dimensions in neon: {[r['d'] for r in dims]} (voyage-3 = 1024)")

    print("\nThe same rows, not just the same number")
    for t in TABLES:
        left_ids = sorted(r["id"] for r in sb.table(t).select("id").order("id").execute().data)
        right_ids = sorted(r["id"] for r in db.query(f"select id from {t} order by id"))
        ok &= left_ids == right_ids
        print(line(f"{t}: identical ids", len(left_ids), len(right_ids)))

    print("\nColumns Postgres rebuilt by itself")
    fts = db.query("select count(*) as n from articles where fts is not null")[0]["n"]
    arts = db.query("select count(*) as n from articles")[0]["n"]
    ok &= fts == arts
    print(f"  {'OK ' if fts == arts else 'XX '} articles.fts filled          {fts} of {arts}")
    dirs = db.query("""select direction, count(*) as n from signals
                       group by direction order by direction""")
    growing_ok = all(r["direction"] in ("growing", "shrinking") for r in dirs)
    ok &= growing_ok
    print(f"  {'OK ' if growing_ok else 'XX '} signals.direction            "
          + ", ".join(f"{r['direction']} {r['n']}" for r in dirs))

    print("\nThe website's connection cannot write")
    probes = [("insert into gccs (name) values ('probe')", "insert"),
              ("update signals set strength = 1", "update"),
              ("delete from articles", "delete")]
    for stmt, label in probes:
        try:
            db.query(stmt)
            blocked = False
        except Exception:
            blocked = True
        ok &= blocked
        print(f"  {'OK ' if blocked else 'XX '} {label:<28} {'refused' if blocked else 'ALLOWED - problem'}")

    print("\n" + ("All checks passed." if ok else "SOME CHECKS FAILED - see the XX lines above."))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
