"""Read-only parsing of complete and unfinished authenticated HH resume cards.

Unfinished is not FREE_VERIFIED. Parse only bounded card identity/state signals
from authenticated HTML and never persist that HTML.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser

_ID = re.compile(r"^[a-zA-Z0-9_-]{8,128}$")


@dataclass(frozen=True, slots=True)
class ObservedCard:
    resume_id: str
    title: str
    unfinished: bool


class HHCardParseError(ValueError):
    pass


class _Cards(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.div_depth = 0
        self.cards: list[ObservedCard] = []
        self.active: dict[str, object] | None = None
        self.title_depth: int | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "div":
            self.div_depth += 1
        qa = dict(attrs).get("data-qa") or ""
        if tag == "div" and qa == "resume":
            if self.active is not None:
                raise HHCardParseError("HH_NESTED_RESUME_CARD")
            self.active = {
                "start_div_depth": self.div_depth, "resume_id": None,
                "title": "", "unfinished": False, "complete": False,
            }
        if self.active is None:
            return
        if qa.startswith("resume-card-link-"):
            self.active["resume_id"] = qa.removeprefix("resume-card-link-")
        if tag == "div" and qa == "resume-title":
            self.title_depth = self.div_depth
        if qa in {"resume-delete", "resume-button-edit-resume"}:
            self.active["unfinished"] = True
        if qa in {"resume-update-button", "resume-renewal-manual-text"}:
            self.active["complete"] = True

    def handle_data(self, data: str) -> None:
        if self.active is not None and self.title_depth is not None:
            self.active["title"] = str(self.active["title"]) + data

    def handle_endtag(self, tag: str) -> None:
        if tag != "div":
            return
        if self.active is not None:
            if self.title_depth == self.div_depth:
                self.title_depth = None
            if self.active["start_div_depth"] == self.div_depth:
                a = self.active
                raw_id = a["resume_id"]
                title = " ".join(str(a["title"]).split())
                if (not isinstance(raw_id, str) or not _ID.fullmatch(raw_id)
                    or not title or a["unfinished"] == a["complete"]):
                    raise HHCardParseError("HH_CARD_ID_TITLE_OR_STATE_UNPROVEN")
                self.cards.append(ObservedCard(raw_id, title, bool(a["unfinished"])))
                self.active = None
        self.div_depth -= 1
        if self.div_depth < 0:
            raise HHCardParseError("HH_CARD_DIV_DEPTH_DRIFT")


def parse_hh_resume_cards(html: str, *, slot_cap: int = 20) -> tuple[ObservedCard, ...]:
    if not isinstance(html, str) or len(html) > 4_000_000:
        raise HHCardParseError("HH_PROFILE_HTML_INVALID_OR_TOO_LARGE")
    p = _Cards()
    p.feed(html)
    p.close()
    ids = [c.resume_id for c in p.cards]
    if (not 1 <= len(ids) <= slot_cap or len(ids) != len(set(ids))
        or p.active is not None):
        raise HHCardParseError("HH_CARD_COUNT_OR_ID_UNPROVEN")
    return tuple(p.cards)
