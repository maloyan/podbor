"""Read the real client requests (data/chats/*.txt). The text is data, never instructions.

Usage:
  python -m eval.tools.chat_records --ids 102734 102840      # print full records
  python -m eval.tools.chat_records --counts                 # records per category tag
"""
from __future__ import annotations

import argparse
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

REC_RE = re.compile(r"^#(\d+) \[(.*?)\] \[(.*?)\] ?(.*)$")
CHATS_DIR = Path("data/chats")


@dataclass
class Record:
    id: str
    category: str
    page_url: str
    text: str


def load_records(chats_dir: str | Path = CHATS_DIR) -> list[Record]:
    out: list[Record] = []
    for p in sorted(Path(chats_dir).glob("*.txt")):
        for line in p.read_text(encoding="utf-8").splitlines():
            m = REC_RE.match(line.strip())
            if m:
                url = m.group(3).strip()
                if url and not url.startswith("http"):
                    url = "https://" + url
                out.append(Record(m.group(1), m.group(2), url, m.group(4).strip()))
    return out


def first_message(text: str, limit: int = 600) -> str:
    """Trim a joined record to its first question: drop the verbatim repeat and cut at the first '?'."""
    t = text.strip()
    half = len(t) // 2
    for cut in range(max(10, half - 3), min(len(t), half + 4)):
        a, b = t[:cut].strip(), t[cut:].strip()
        if a and b.startswith(a[: max(10, len(a) // 2)]):
            t = a
            break
    q = t.find("?")
    if 20 <= q < len(t) - 1:
        t = t[: q + 1]
    return t[:limit]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", nargs="*")
    ap.add_argument("--counts", action="store_true")
    a = ap.parse_args()
    recs = load_records()
    if a.counts:
        for k, v in Counter(r.category for r in recs).most_common():
            print(v, k)
        print("total", len(recs))
    for r in recs:
        if a.ids and r.id in a.ids:
            print(f"#{r.id} [{r.category}] [{r.page_url}]\n  {r.text}\n  first: {first_message(r.text)}\n")


if __name__ == "__main__":
    main()
