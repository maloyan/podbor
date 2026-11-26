"""Safe streaming of the answer text: the `text` field of the model's final JSON, sentence by sentence.

The rule «no unchecked fact on the client's screen» holds: a sentence leaves the server only after `check(sentence)`
passes (no money, no article, no unseen product name, no placeholder, no promise or terms sentence that the server
would rewrite). The first sentence that fails stops the stream for the rest of the answer; the full check and repair
then run as before, and the `answer` event carries the final full text, which replaces the streamed text.

`TextStreamer.feed(delta)` takes raw pieces of the model content and returns the sentences to send now.
It streams only a content that starts as a JSON object whose first key is "text" (optionally in a ```json fence);
any other content (a tool-call preamble, plain text) is never streamed.
"""
from __future__ import annotations

import re
from typing import Callable

_START_RE = re.compile(r'^\s*(?:```(?:json)?\s*)?\{\s*"text"\s*:\s*"', re.DOTALL)
_ESC = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
# a sentence ends at . ! ? or … followed by whitespace, or at a line break («5.0» and «v23.1» do not end one)
_END_RE = re.compile(r"[.!?…]+[»\")]*(?=\s)|\n")


class TextStreamer:
    def __init__(self, check: Callable[[str], bool], max_sentences: int = 12):
        self.check = check
        self.raw = ""
        self.mode = "wait"        # wait | text | done | off
        self.i = 0                # read position in raw (inside the string)
        self.dec = ""             # decoded text so far
        self.pos = 0              # end of the last sentence handed out or held
        self.blocked = False
        self.sent: list[str] = []
        self.max_sentences = max_sentences

    @property
    def streamed(self) -> str:
        return "".join(self.sent)

    def feed(self, delta: str) -> list[str]:
        if self.mode in ("off", "done") or not delta:
            return []
        self.raw += delta
        if self.mode == "wait":
            m = _START_RE.match(self.raw)
            if m is None:
                # still a possible start («{», «{"te», «```js») keeps waiting; anything else never streams
                s = re.sub(r"\s+", "", self.raw)
                fence = next((f for f in ("```json", "```") if s.startswith(f)), "")
                body = s[len(fence):]
                if not ('```json'.startswith(s) or '{"text":"'.startswith(body)) or len(self.raw) > 60:
                    self.mode = "off"
                return []
            self.mode, self.i = "text", m.end()
        self._decode()
        return self._sentences(final=self.mode == "done")

    def _decode(self) -> None:
        r, i, out = self.raw, self.i, []
        while i < len(r):
            ch = r[i]
            if ch == "\\":
                if i + 1 >= len(r):
                    break  # wait for the escaped char
                nxt = r[i + 1]
                if nxt == "u":
                    if i + 6 > len(r):
                        break  # wait for the 4 hex digits
                    try:
                        out.append(chr(int(r[i + 2:i + 6], 16)))
                    except ValueError:
                        self.mode = "off"
                        return
                    i += 6
                    continue
                out.append(_ESC.get(nxt, nxt))
                i += 2
                continue
            if ch == '"':
                self.mode = "done"
                i += 1
                break
            out.append(ch)
            i += 1
        self.i = i
        self.dec += "".join(out)

    def _sentences(self, final: bool) -> list[str]:
        out: list[str] = []
        while not self.blocked and len(self.sent) < self.max_sentences:
            rest = self.dec[self.pos:]
            m = _END_RE.search(rest)
            if m is None:
                if final and rest.strip():
                    end = len(rest)
                else:
                    break
            else:
                end = m.end()
            # keep the whitespace after the sentence with it, so the pieces join back into the text
            while end < len(rest) and rest[end].isspace():
                end += 1
            piece = rest[:end]
            if final and m is None:
                self.pos = len(self.dec)
            else:
                self.pos += end
            if not piece.strip():
                continue
            if self.check(piece.strip()):
                self.sent.append(piece)
                out.append(piece)
            else:
                self.blocked = True
        return out
