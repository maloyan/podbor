"""Mask personal data before any model call. The original text stays in the dialog store."""
from __future__ import annotations

import re

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE_RE = re.compile(r"(?<!\w)(?:\+7|\+374|8)[\s\-]*\(?\d{3}\)?[\s\-]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)"
                      r"|(?<!\w)\+\d{10,14}(?!\d)")
NUMBER_RE = re.compile(r"(?<![\w.])\d{10,20}(?![\w])")


def mask_pii(text: str) -> str:
    text = EMAIL_RE.sub("[email]", text or "")
    text = PHONE_RE.sub("[тел]", text)
    return NUMBER_RE.sub("[номер]", text)
