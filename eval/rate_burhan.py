"""Rate the human-evaluation answers in the terminal, one at a time.

  python eval/rate_burhan.py            # starts at the first unrated row, saves after each one

For each answer type three digits, correct / grounded / clear, each 1-3, e.g.  332
Optionally add a note after a space:                                             231 wrong basis
  s = skip for now,  b = go back one,  q = save and quit

Scale (from eval/human_eval.py):
  correct   1 wrong or wrong company/period/basis · 2 partly right · 3 fully right
            (a refusal is 3 only if the question is unanswerable)
  grounded  1 claims not on the cited pages · 2 mostly · 3 every number on a cited page or computed by code
  clear     1 confusing or invented reasons · 2 understandable · 3 clear, gives basis/period
"""
import csv
import re
import sys
import textwrap
from pathlib import Path

PATH = Path(__file__).resolve().parent / "data" / "human_eval" / "rater_burhan.csv"


def load():
    with open(PATH, encoding="utf-8", newline="") as f:
        r = csv.DictReader(f)
        return r.fieldnames, list(r)


def save(fields, rows):
    tmp = PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    tmp.replace(PATH)


def done(r):
    return all(r[c].strip() in ("1", "2", "3") for c in ("correct", "grounded", "clear"))


def show(r, i, n):
    wrap = lambda s: textwrap.fill(s, 100, initial_indent="  ", subsequent_indent="  ")
    print("\n" + "=" * 100)
    print(f"[{i + 1}/{n}]  {r['id']}")
    print("QUESTION\n" + wrap(r["question"]))
    print("ANSWER\n" + wrap(r["answer"]))
    print(f"CITED: {r['cited_pages'] or '(none)'}     GOLD: {r['gold_answer']}")
    if done(r):
        print(f"(already rated {r['correct']}{r['grounded']}{r['clear']} {r['notes']})")


def main():
    fields, rows = load()
    n = len(rows)
    i = next((k for k, r in enumerate(rows) if not done(r)), n)
    while i < n:
        show(rows[i], i, n)
        a = input("correct/grounded/clear (e.g. 332), s, b, q > ").strip()
        if a == "q":
            break
        if a == "b":
            i = max(0, i - 1)
            continue
        if a == "s":
            i += 1
            continue
        m = re.match(r"^([123])\s*([123])\s*([123])(?:\s+(.*))?$", a)
        if not m:
            print("  Type three digits 1-3, like 332 (optionally a note after a space).")
            continue
        rows[i]["correct"], rows[i]["grounded"], rows[i]["clear"] = m.group(1), m.group(2), m.group(3)
        rows[i]["notes"] = m.group(4) or ""
        save(fields, rows)
        i += 1
    left = sum(not done(r) for r in rows)
    print(f"\nSaved. {n - left}/{n} rated, {left} left. Run the same command to continue.")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\nStopped. Everything rated so far is saved.")
