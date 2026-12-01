"""What plane_mirror.py does about the firewall in front of hosted Plane. Not run on its own.

Hosted Plane's API sits behind a firewall that turns away a request whose text looks like an attack, and a
ledger quotes shell commands and SQL. The firewall judges the request before Plane sees it, so its refusal is
a page where Plane's would be JSON, and it says nothing about which text it disliked. This file holds the
three things the mirror does about that, mildest first:

- escaped(): the same text written as HTML character references, which Plane shows as the same characters and
  the firewall, as measured in December 2026, does not read. Nothing is lost. The firewall may learn to read
  them, which is why the next two stay.
- refused_parts(): which lines of a text the firewall refuses, found by asking it about halves, so only those
  are left out. Each question it refuses is one more refused request, and a firewall may turn on a sender it
  refuses often, so questions are capped for one item and for one run.
- WITHHELD: the notice shown in place of a text none of that got through.

send_text() is the one place a write tries those in turn.

Standard library only.
"""

from __future__ import annotations

import html
import json
import re
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

FORBIDDEN = 403
TITLE = re.compile(r"<title>(.*?)</title>", re.DOTALL | re.IGNORECASE)
TAG = re.compile(r"(<[^>]*>)")
WITHHELD = (
    "Plane's firewall refused this item's text however it was written, so it is withheld here. "
    "Read it in the repository's ledger."
)
LEFT_OUT = "(A line is left out here: Plane's firewall refuses it however it is written. The ledger has it.)"
# What the notices said before text was tried escaped. A work item still showing one is written again, once.
OLD_NOTICES = ("One line is left out here:", "so it is not shown here")
ESCAPED = "written escaped"  # counted like a write: texts let through only as character references
PROBED = "firewall questions"  # counted like a write: requests spent finding the lines the firewall refuses
PROBES_PER_ITEM, PROBES_PER_RUN = 20, 60


class RefusedError(Exception):
    """Plane, or the firewall in front of it, said no to one call, or could not be reached."""

    def __init__(
        self, call: str, status: int, said: str, *, front_door: bool, answered: bool = False
    ) -> None:
        super().__init__(f"{call}: {status} {said}" if status else f"{call}: {said}")
        self.front_door = front_door  # a firewall in front of Plane turned the request away for what it held
        self.answered = answered  # Plane itself replied, so the request got past whatever stands in front


def refusal(call: str, status: int, text: str, ray: str) -> RefusedError:
    """What a refused reply said, kept short. Plane answers in JSON; a page means something else answered.

    Only a 403 page is the firewall judging the request. Any other page, such as a gateway's 502 while Plane
    is down, says nothing about the text, so the text is not withheld for it.
    """
    try:
        json.loads(text)
    except ValueError:
        title = TITLE.search(text)
        page = " ".join(title.group(1).split()) if title else " ".join(text.split())[:120]
        said = f"a page instead of Plane's reply, titled {page!r}" + (
            f", Cloudflare ray {ray}" if ray else ""
        )
        return RefusedError(call, status, said, front_door=status == FORBIDDEN)
    return RefusedError(call, status, text[:300], front_door=False, answered=True)


class Sender(Protocol):
    """What this file needs of the mirror's connection to Plane: a way to write, and where it keeps count."""

    counts: dict[str, int]
    warnings: list[str]

    def send(self, what: str, method: str, path: str, body: dict) -> dict:
        """One write to Plane, counted under what; a refusal is raised as a RefusedError."""
        ...


def escaped(markup: str, *, every: bool) -> str:
    """The same HTML with its text written as character references; the tags are kept as they are.

    With every False only what is not a letter, a digit or a space is written so, which leaves the words
    readable to Plane's search; with every True each character is.
    """

    def reference(text: str) -> str:
        plain = html.unescape(text)
        return "".join(c if not every and (c.isalnum() or c == " ") else f"&#{ord(c)};" for c in plain)

    return "".join(part if n % 2 else reference(part) for n, part in enumerate(TAG.split(markup)))


def ways(markup: str) -> Iterator[str]:
    """The same HTML written so the firewall may let it through, the mildest way first."""
    yield escaped(markup, every=False)
    yield escaped(markup, every=True)


def refused_parts(parts: list[str], passes: Callable[[list[str]], bool], questions: int) -> list[int]:
    """Which of these parts, refused together, the firewall refuses one by one; [] when that cannot be found.

    Found by halving: ask whether the first half passes, and look further in whichever half does not. A half
    is not asked about when the other half passed, since the refused text must then be in it. It gives up
    when the questions allowed are spent, or when a reply is neither a pass nor the firewall's refusal.
    """
    left = questions

    def ask(part: list[str]) -> bool:
        nonlocal left
        if left <= 0:
            raise LookupError("no questions left")
        left -= 1
        return passes(part)

    def within(lo: int, hi: int) -> list[int]:
        if hi - lo == 1:
            return [lo]
        mid = (lo + hi) // 2
        if ask(parts[lo:mid]):
            return within(mid, hi)
        return within(lo, mid) + ([] if ask(parts[mid:hi]) else within(mid, hi))

    try:
        return within(0, len(parts)) if parts else []
    except (LookupError, RefusedError):
        return []


def send_text(plane: Sender, key: str, call: tuple[str, str, str], body: dict, *, forms: Iterable) -> dict:
    """One write whose text the firewall may refuse: as it is, then each lesser form until one gets through.

    call is what to count the write under, the method and the path. forms gives, best first, the fields to
    change, what to count the form under, and what to tell a person ("" when the whole text is still shown).
    key names the item in that message. A refusal that is Plane's own, or the last form's, is raised.
    """
    try:
        return plane.send(*call, body)
    except RefusedError as error:
        if not error.front_door:
            raise
        first = last = error
    for changed, count, did in forms:
        try:
            reply = plane.send(*call, body | changed)
        except RefusedError as error:
            if not error.front_door:
                raise
            last = error
            continue
        plane.counts[count] = plane.counts.get(count, 0) + 1
        if did:
            plane.warnings.append(
                f"{key}: its text was refused ({first}), so {did}. "
                "It is tried again when the item's text changes."
            )
        return reply
    raise last
