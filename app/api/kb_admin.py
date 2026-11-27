"""USAGE: python -m app.api.kb_admin [--db PATH] --list | --delete <id> | --approve <id>

The stand owner's tool for the entries that managers saved to the knowledge base (table kb_added of the dialog
store): list them (drafts marked), delete a test entry, approve a «черновик знания». Drafts exist only with
KB_MANAGER_REVIEW=1 (then an entry with a time, a money amount, a name, a phone or an e-mail waits until approved);
by default (wave 15) every saved answer is used at once, with personal data masked.
The database path: --db, else the env DIALOGS_PATH, else var/dialogs.sqlite. Stop nothing: SQLite takes the write.
"""
from __future__ import annotations

import argparse
import os
import sys

from app.agent.memory import DialogStore


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Manager answers saved to the knowledge base")
    ap.add_argument("--db", default=os.getenv("DIALOGS_PATH", "var/dialogs.sqlite"))
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--list", action="store_true", help="print every entry, drafts marked")
    g.add_argument("--delete", type=int, metavar="ID", help="delete the entry")
    g.add_argument("--approve", type=int, metavar="ID", help="confirm a draft: it joins the search")
    args = ap.parse_args(argv)
    store = DialogStore(args.db)
    if args.list:
        rows = store.kb_added()
        for r in reversed(rows):
            mark = "ЧЕРНОВИК" if r["draft"] else "в поиске"
            q = " ".join(str(r["question"]).split())[:70]
            a = " ".join(str(r["answer"]).split())[:90]
            print(f"kbm:{r['id']}\t{mark}\t{r['date']}\t{r.get('author') or ''}\tQ: {q}\tA: {a}")
        print(f"{len(rows)} записей, черновиков: {sum(1 for r in rows if r['draft'])}")
        return 0
    if args.delete is not None:
        ok = store.kb_delete(args.delete)
        print(f"kbm:{args.delete} удалена" if ok else f"kbm:{args.delete} не найдена")
        return 0 if ok else 1
    ok = store.kb_approve(args.approve)
    print(f"kbm:{args.approve} подтверждена, идёт в поиск" if ok else f"kbm:{args.approve} не найдена")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
