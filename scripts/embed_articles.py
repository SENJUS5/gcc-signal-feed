"""
embed_articles.py: create Voyage embeddings for every article that doesn't have one yet.
Used later by the Ask box (hybrid search). Safe to re-run.
Run from the project root:  python scripts/embed_articles.py
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lib import db                  # noqa: E402
from lib.embed import embed_texts   # noqa: E402


def main() -> None:
    todo = db.query("""
        select id, title, content from articles
        where embedding is null
        order by id
    """, write=True)
    print(f"Articles to embed: {len(todo)}")
    if not todo:
        return

    # Title + body, so a search for the headline wording also matches.
    vectors = embed_texts([f"{a['title'] or ''}\n\n{a['content']}" for a in todo])
    for a, vec in zip(todo, vectors):
        # A vector column takes its text form: "[0.1, 0.2, ...]".
        db.execute("update articles set embedding = %s::vector where id = %s", (str(vec), a["id"]))
    print(f"Embedded {len(vectors)} articles.")


if __name__ == "__main__":
    main()
