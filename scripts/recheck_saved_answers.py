"""
recheck_saved_answers.py: apply the NOT_CONFIRMED rule to answers already saved.

New answers get the "Reported, not confirmed by the company." mark while they are being
checked (lib/ask.py). Answers saved before the rule existed don't have it, and re-asking
Gemini for them would spend free-tier quota and could change wording that has already
been reviewed. So this script re-runs just that one check over the saved file:

  for each saved statement -> find its quote in the cited article (from the database)
                           -> take the FULL sentence around it
                           -> NOT_CONFIRMED matches?  mark the statement unconfirmed

It prints every statement with its verdict and the words that triggered it, then writes
the file back. No AI call, nothing invented. Safe to re-run.

Run from the project root:  python scripts/recheck_saved_answers.py
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lib import ask as askmod                                           # noqa: E402
from lib import db                                                      # noqa: E402
from lib.textcheck import NOT_CONFIRMED, sentence_around                # noqa: E402


def article_text(url: str) -> str | None:
    """Headline + body, exactly as the Ask box gives it to the checks."""
    rows = db.query("select title, content from articles where url = %s", (url,))
    return f"{rows[0]['title'] or ''}. {rows[0]['content']}" if rows else None


def main() -> None:
    saved = askmod.load_saved()
    if not saved.get("answers"):
        print("No saved answers to check.")
        return

    changed = total = flagged = 0
    for question, answer in saved["answers"].items():
        print(f"\n{question}")
        by_number = {s["n"]: s for s in answer["sources"]}
        for point in answer["points"]:
            total += 1
            sentence, source_n = None, None
            for n in point["citations"]:                 # the first cited article holding the quote
                text = article_text(by_number[n]["url"]) if n in by_number else None
                sentence = sentence_around(point["quote"], text) if text else None
                if sentence:
                    source_n = n
                    break

            hits = sorted({m.group(0).lower() for m in NOT_CONFIRMED.finditer(sentence or "")})
            was = bool(point.get("unconfirmed"))
            point["unconfirmed"] = bool(hits)
            changed += was != point["unconfirmed"]
            flagged += bool(hits)

            mark = "LABEL  " if hits else "plain  "
            print(f"  {mark} {point['text'][:88]}")
            if hits:
                print(f"          triggered by: {', '.join(hits)}  (source [{source_n}])")
                print(f"          sentence: {sentence[:160]}")
            elif sentence is None:
                print("          note: quote not found in the cited article, left unlabelled")

    askmod.SAVED_FILE.write_text(json.dumps(saved, indent=2, ensure_ascii=False) + "\n")
    print(f"\n{flagged} of {total} saved statements get the label "
          f"({changed} changed by this run). Written to {askmod.SAVED_FILE.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
