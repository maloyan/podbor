"""Knowledge base search over entries.yaml (SQLite FTS5) and the log of unanswered questions.

FTS5 finds candidates with Russian prefix match. The final score is a coverage score:
the IDF share of the query terms found in the question forms (weight 1.0) or only in
the answer text (weight 0.3). The score is in 0..1, so one threshold works for all queries.
"""
from __future__ import annotations

import math
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import yaml

ENTRIES_PATH = Path(__file__).with_name("entries.yaml")
DEFAULT_DB = "var/dialogs.sqlite"
DEFAULT_THRESHOLD = 0.3
ANSWER_WEIGHT = 0.3
UNKNOWN_IDF = 1.0

STOPWORDS = set(
    """
    а и в во на не ни но по под при для до от из у к ко с со о об обо за над же ли бы то это
    как так что чтобы где когда какой какая какие какую каким каком кто чем чего ему его ее её их
    я мы вы ты он она они мне меня нам нас вам вас вами тебе себя свой свою наш наша наше наши ваш
    ваша ваше ваши мой моя мое моё мои есть был была были быть будет будут будите будете
    можно можете может могу могли могли бы нужно нужна нужен нужны надо
    здравствуйте добрый день доброе утро вечер привет спасибо пожалуйста подскажите подскажи
    прошу просим уточните скажите хотел хотела хотели хочу хотим
    еще ещё уже только тоже также очень просто вот этот эта эти тот та те там тут здесь
    сейчас ли или либо да нет все всё всех весь вся
    сколько стоит стоят стоимость цена цену почту почта почте мейл email пк компьютер компьютера
    компьютеров сотрудник сотрудника сотрудников шт штук
    """.split()
)

# Short client words → words used in the entries.
SYNONYMS = {
    "кп": ["коммерческ", "предложен"],
    "физлиц": ["физическ"],
    "физ": ["физическ"],
    "юрлиц": ["юридическ"],
    "юр": ["юридическ"],
    "частн": ["физическ"],
    "домашн": ["дом"],
    "дома": ["домашн"],
    "безнал": ["банковск"],
    "триал": ["пробн"],
    "демо": ["пробн"],
    "фз": ["госзакупк"],
    "бюджетн": ["госзакупк"],
    "госконтракт": ["госзакупк"],
    "тендер": ["госзакупк"],
    "маркетплейс": ["перепродаж"],
    "перепродаж": ["маркетплейс"],
    "ключ": ["лицензи"],
}

SUFFIXES = sorted(
    """
    иями ями ами ость ости ого его ому ему ыми ими ой ей ий ый ая яя ое ее ые ие ую юю ом ем ам ям
    ах ях ов ев ешь ете ишь ите ет ит ут ют ат ят ать ять ить еть уть ться тся ла ло ли ал ял ил
    ия ья ие ье ию ью а я о е ы и у ю ь й
    """.split(),
    key=len,
    reverse=True,
)


def _stem(word: str) -> str:
    """Cut one common Russian ending; keep at least 3 letters."""
    if not re.search("[а-я]", word):
        return word
    for suf in SUFFIXES:
        if word.endswith(suf) and len(word) - len(suf) >= 3:
            return word[: -len(suf)]
    return word


def _words(text: str) -> list[str]:
    text = text.lower().replace("ё", "е")
    return re.findall(r"[a-zа-я0-9]+", text)


def _terms(text: str) -> list[str]:
    """Query terms: stems of the non-stop words, plus synonyms, no repeats."""
    out: list[str] = []
    for w in _words(text):
        if w in STOPWORDS or len(w) < 2 or w.isdigit():
            continue
        s = _stem(w)
        for t in [s, *SYNONYMS.get(s, []), *SYNONYMS.get(w, [])]:
            if t not in out:
                out.append(t)
    return out


@dataclass
class KBHit:
    id: str
    question: str
    answer: str
    source_url: str
    source_title: str
    handoff: bool
    score: float


class KnowledgeBase:
    """Search over the knowledge base entries; log of questions with no answer."""

    def __init__(
        self,
        entries_path: str | Path = ENTRIES_PATH,
        db_path: str | Path = DEFAULT_DB,
        threshold: float = DEFAULT_THRESHOLD,
    ):
        self.entries = yaml.safe_load(Path(entries_path).read_text(encoding="utf-8"))
        self.db_path = Path(db_path)
        self.threshold = threshold
        self._fts = sqlite3.connect(":memory:", check_same_thread=False)
        self._fts.execute(
            "CREATE VIRTUAL TABLE kb USING fts5(id UNINDEXED, forms, answer, "
            "tokenize='unicode61 remove_diacritics 2')"
        )
        self._forms_words: dict[str, list[str]] = {}
        self._answer_words: dict[str, list[str]] = {}
        for e in self.entries:
            forms = " ".join(e["question_forms"]).replace("ё", "е")
            answer = e["answer"].replace("ё", "е")
            self._fts.execute("INSERT INTO kb VALUES (?, ?, ?)", (e["id"], forms, answer))
            self._forms_words[e["id"]] = _words(forms)
            self._answer_words[e["id"]] = _words(answer)
        self._by_id = {e["id"]: e for e in self.entries}

    # --- search -------------------------------------------------------------

    def _df(self, term: str) -> int:
        return sum(
            1
            for i in self._by_id
            if any(w.startswith(term) for w in self._forms_words[i] + self._answer_words[i])
        )

    def search(self, query: str, k: int = 3) -> list[KBHit]:
        """Return up to k entries with score >= threshold, best first."""
        terms = _terms(query or "")
        if not terms:
            return []
        match = " OR ".join(f'"{t}"*' for t in terms)
        rows = self._fts.execute(
            "SELECT id FROM kb WHERE kb MATCH ? ORDER BY bm25(kb, 0, 10.0, 1.0) LIMIT 30",
            (match,),
        ).fetchall()
        if not rows:
            return []
        n = len(self.entries)
        # A term found in no entry (often a product name) counts less, so a
        # product name does not hide a known question; a query of only such
        # terms still scores 0.
        idf = {}
        for t in terms:
            df = self._df(t)
            idf[t] = math.log(1 + n / (1 + df)) if df else UNKNOWN_IDF
        total = sum(idf.values())
        hits: list[KBHit] = []
        for (eid,) in rows:
            got = 0.0
            for t in terms:
                if any(w.startswith(t) for w in self._forms_words[eid]):
                    got += idf[t]
                elif any(w.startswith(t) for w in self._answer_words[eid]):
                    got += ANSWER_WEIGHT * idf[t]
            score = got / total
            if score >= self.threshold:
                e = self._by_id[eid]
                hits.append(
                    KBHit(
                        id=eid,
                        question=e["question_forms"][0],
                        answer=" ".join(e["answer"].split()),
                        source_url=e["source_url"],
                        source_title=e["source_title"],
                        handoff=bool(e.get("handoff", False)),
                        score=round(score, 4),
                    )
                )
        hits.sort(key=lambda h: -h.score)
        return hits[:k]

    # --- unanswered log -----------------------------------------------------

    def _db(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.db_path)
        # One shape for the table that app/agent/memory.py also writes in the same database.
        con.execute(
            "CREATE TABLE IF NOT EXISTS unanswered ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, dialog_id TEXT, question TEXT NOT NULL, "
            "created_at TEXT, ts REAL)"
        )
        cols = {r[1] for r in con.execute("PRAGMA table_info(unanswered)").fetchall()}
        for col, typ in (("question", "TEXT"), ("created_at", "TEXT"), ("ts", "REAL")):
            if col not in cols:  # an older shape of the table: add the missing column
                con.execute(f"ALTER TABLE unanswered ADD COLUMN {col} {typ}")
        return con

    def log_unanswered(self, dialog_id: str | None, question: str) -> None:
        """Store a question that the knowledge base could not answer."""
        with self._db() as con:
            con.execute(
                "INSERT INTO unanswered (dialog_id, question, created_at, ts) VALUES (?, ?, ?, ?)",
                (dialog_id, question, datetime.now(timezone.utc).isoformat(timespec="seconds"),
                 datetime.now(timezone.utc).timestamp()),
            )
        con.close()

    def unanswered(self) -> list[dict]:
        """All logged questions, oldest first."""
        con = self._db()
        try:
            rows = con.execute(
                "SELECT id, dialog_id, question, created_at FROM unanswered ORDER BY id"
            ).fetchall()
        finally:
            con.close()
        return [dict(zip(("id", "dialog_id", "question", "created_at"), r)) for r in rows]
