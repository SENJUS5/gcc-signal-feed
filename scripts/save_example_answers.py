"""
save_example_answers.py: save a real, checked answer for each example question.

Why: Gemini's free tier is sometimes slow or busy, and the Ask box is the part a visitor
tries first. These answers come from the same pipeline (hybrid search -> Gemini -> the
quote and citation checks in lib/ask.py) with generous patience, because nobody is
waiting. The app then shows them at once, labelled "Saved answer" with the data date.

Nothing here is written by hand. An answer is saved ONLY if the pipeline produced it and
every statement passed the checks; anything else is reported and skipped.

Safe to re-run, and re-running never loses ground: answers already in the file are kept,
and only the ones this run actually earned are replaced. The free tier is flaky enough
that a question often succeeds on one run and not the next, so each answer carries its
own data_date and generated_at.
Run from the project root:  python scripts/save_example_answers.py
"""

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lib import ask as askmod   # noqa: E402
from lib import db              # noqa: E402

# The three buttons in the Ask box (app.py EXAMPLE_QUESTIONS).
QUESTIONS = [
    "Which companies are hiring in Hyderabad?",
    "Any layoffs in Bengaluru?",
    "Which GCCs opened in Pune recently?",
]

OFFLINE_BUDGET_S = 240      # no visitor is waiting here, so let the free tier take its time
VOYAGE_PAUSE_S = 22         # Voyage's free tier allows 3 searches a minute; one per question


def data_date() -> str:
    """The newest signal in the database: what "as of" means for these answers."""
    return db.query("select max(signal_date) as d from signals")[0]["d"]


def main() -> None:
    today_date = data_date()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    previous = askmod.load_saved()
    saved = dict(previous.get("answers", {}))      # keep what earlier runs already earned
    kept_from_before = set(saved)
    failed = []
    for i, q in enumerate(QUESTIONS):
        if i:
            time.sleep(VOYAGE_PAUSE_S)         # stay under Voyage's free search limit
        key = askmod.normalise(q)
        print(f"\nasking: {q}")
        try:
            result = askmod.ask(key, budget_s=OFFLINE_BUDGET_S)
        except Exception as e:                     # search or network problem
            failed.append((q, f"{type(e).__name__}: {str(e)[:120]}"))
            print(f"  failed: {type(e).__name__}: {str(e)[:120]}")
            continue

        if result["ai_status"] != "ok":
            failed.append((q, f"AI unavailable ({result['ai_status']})"))
            print(f"  skipped: the AI was {result['ai_status']}")
        elif not result["found"]:
            # The pipeline worked, but nothing survived the checks. Not something to save.
            failed.append((q, f"no statement passed the checks ({len(result['dropped'])} dropped)"))
            print(f"  skipped: no statement passed the checks ({len(result['dropped'])} dropped)")
        else:
            saved[key] = {**result, "data_date": today_date, "generated_at": now}
            kept_from_before.discard(key)
            print(f"  saved {len(result['points'])} statement(s) from {result['model']}:")
            for p in result["points"]:
                print(f"    * {p['text']} {p['citations']}")

    out = {"data_date": today_date, "generated_at": now, "answers": saved}
    askmod.SAVED_FILE.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n")

    print(f"\n{len(saved)} of {len(QUESTIONS)} questions have a saved answer "
          f"({askmod.SAVED_FILE.relative_to(ROOT)})")
    for key in kept_from_before:
        when = saved[key].get("generated_at", "an earlier run")
        print(f"  kept from before: {key}  (saved {when})")
    for q, why in failed:
        print(f"  no answer this run: {q}  ({why})")
    if len(saved) < len(QUESTIONS):
        print("\nRe-run this script when Gemini is healthy to fill in the rest.")


if __name__ == "__main__":
    main()
