"""Looking up one ERATV vehicle type when a user asks for it in the web app.

The API queues a request (an `atlas:EratvRequest` in TripleTrail's `atlas` dataset: a Type ID
to fetch, or an XML export the user uploaded) and a background thread of the worker
(atlas.eratv.store2.LookupService) does it, so every request to
ERATV goes through one place: one session per type (its page, then its export: two
requests), at most `lookups_per_hour` of them across all users.

ERATV shows a CAPTCHA after a few pages. Lookups never try to get past it: the request
fails with reason `captcha`, lookups pause for an hour, and the web app offers to
upload the XML export instead (downloaded by hand from the type's ERATV page).
"""
from __future__ import annotations

import logging
import math
import time
from collections import deque

from ..config import Settings
from . import vocab as vocab_mod
from .client import Blocked, CaptchaRequired, Client
from .parse import TYPE_ID, parse, state_from_filename

log = logging.getLogger(__name__)

RECENT = 3600            # a refresh within this many seconds of the last fetch returns the stored type
CAPTCHA_PAUSE = 3600
BLOCKED_PAUSE = 900

# per reason: what a lookup says that ran into it, and what the ones after it say during the pause
MSG = {
    "captcha": ("ERATV asked for a CAPTCHA, which RINF Atlas does not answer. Lookups are paused for {left}. Open "
                "the type in ERATV, download its XML export and upload it here.",
                "ERATV asked for a CAPTCHA a while ago, which RINF Atlas does not answer, so lookups are paused for "
                "everybody. Try again in {left}, or open the type in ERATV, download its XML export and upload it here."),
    "blocked": ("ERATV did not answer. Lookups are paused for {left}. Try again after that, or upload the type's XML "
                "export.",
                "ERATV did not answer a moment ago, so lookups are paused for everybody. Try again in {left}, or upload "
                "the type's XML export."),
}


class Failed(Exception):
    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason, self.message = reason, message


def _backend(conn):
    """The storage backend (atlas.eratv.store2.TTBackend)."""
    return conn


class Lookups:
    """Does one queued request at a time; the state lives here (rate, pauses, vocabulary).
    `conn`: the storage backend (atlas.eratv.store2.TTBackend)."""

    def __init__(self, cfg: Settings, client_factory=None, clock=time.time):
        self.cfg = cfg
        e = cfg.eratv
        # a user is waiting and uploads queue behind a fetch: one retry after a short wait, not five
        self.client_factory = client_factory or (lambda: Client(e.base_url, e.delay_seconds, e.user_agent(),
                                                                attempts=2, backoff=10))
        self.clock = clock
        self.fetches: deque[float] = deque()
        self.paused_until = 0.0
        self.paused_reason = ""
        self._vocab: tuple[str | None, vocab_mod.Vocab | None] = (None, None)

    # -- queue -------------------------------------------------------------------------
    def sweep(self, conn) -> None:
        _backend(conn).sweep()

    def step(self, conn) -> bool:
        """Does the oldest queued request. False when there was none."""
        b = _backend(conn)
        row = b.claim()
        if row is None:
            return False
        try:
            tid, msg = self.handle(b, row)
            b.finish(row["id"], "done", tid, None, msg)
        except Failed as f:
            b.rollback()
            log.info("ERATV lookup %s: %s", row.get("type_id") or row.get("filename") or row["id"], f.message)
            b.finish(row["id"], "failed", None, f.reason, f.message)
        except Exception as e:  # noqa: BLE001 - one bad request must not stop the others
            b.rollback()
            log.exception("ERATV lookup %s failed", row["id"])
            b.finish(row["id"], "failed", None, "error", f"the lookup failed: {e}")
        return True

    # -- one request -------------------------------------------------------------------
    def vocab(self, b) -> vocab_mod.Vocab:
        version = b.vocab_version()
        if version is None:
            raise Failed("error", "the ERA ontology is not loaded yet; try again once an environment is indexed")
        if self._vocab[0] != version:
            self._vocab = (version, b.vocab())
        return self._vocab[1]

    def handle(self, b, row: dict) -> tuple[str, str | None]:
        if row["xml"] is not None:
            return self.upload(b, bytes(row["xml"]), row["filename"])
        return self.fetch(b, row["type_id"], bool(row["refresh"]))

    def upload(self, b, xml: bytes, filename: str | None) -> tuple[str, str | None]:
        _, state = state_from_filename(f'attachment; filename="{filename}"') if filename else (None, None)
        if state and state != "PUBLISHED":
            raise Failed("not_public", f"this file is a {state.lower()} record; only published types are used")
        try:
            rec = parse(xml)
        except Exception as e:  # noqa: BLE001
            raise Failed("invalid", f"this is not an ERATV XML export ({e})") from None
        if not TYPE_ID.match(rec.type_id):
            raise Failed("invalid", "this is not an ERATV XML export (no Type ID)")
        # An upload is not trusted (anyone can send one): it never replaces a type fetched
        # from ERATV or imported by the operator, which is then the one the user gets.
        src = b.source(rec.type_id)
        if src is not None and src != "upload":
            return rec.type_id, "already stored from ERATV: that copy is used"
        tid, _ = b.store(self.vocab(b), xml, source="upload")
        return tid, "read from the uploaded file"

    def fetch(self, b, tid: str | None, refresh: bool) -> tuple[str, str | None]:
        if not tid or not TYPE_ID.match(tid):
            raise Failed("invalid", "a Type ID looks like 11-256-0001-3-002-001")
        if not self.cfg.eratv.lookup:
            raise Failed("disabled", "looking types up in ERATV is turned off here; upload the type's XML export")
        age = b.age(tid)  # a copy a user uploaded does not count as stored: it is not trusted
        if age is not None and (not refresh or age < RECENT):
            return tid, "already stored"
        vocab = self.vocab(b)
        now = self.clock()
        if now < self.paused_until:
            raise self._paused(tried=False)
        while self.fetches and self.fetches[0] < now - 3600:
            self.fetches.popleft()
        if len(self.fetches) >= self.cfg.eratv.lookups_per_hour:
            wait = int((self.fetches[0] + 3600 - now) / 60) + 1
            raise Failed("limit", f"RINF Atlas looked up many types in ERATV in the last hour; try again in "
                                  f"{wait} minutes, or upload the type's XML export")
        self.fetches.append(now)
        try:
            with self.client_factory() as client:      # a new session for every type
                iid = client.view(tid)
                if iid is None:
                    raise Failed("not_found", f"ERATV has no type {tid}")
                if iid == 0:
                    b.withdraw(tid, "NOT_PUBLIC")
                    raise Failed("not_public", f"{tid} is not public in ERATV (a draft or a cancelled type)")
                ex = client.export(iid, viewed=True)
        except CaptchaRequired:
            self._pause("captcha", CAPTCHA_PAUSE)
            raise self._paused(tried=True) from None
        except Blocked:
            self._pause("blocked", BLOCKED_PAUSE)
            raise self._paused(tried=True) from None
        b.note_id(iid, ex.type_id, ex.state)
        if ex.state != "PUBLISHED" or not ex.xml:
            raise Failed("not_public", f"ERATV did not export {tid} as a published type ({ex.state or 'nothing'})")
        got, _ = b.store(vocab, ex.xml, iid, source="eratv")
        return got, None

    def _paused(self, tried: bool) -> Failed:
        """Why there is no answer, with the time left of the pause (whole minutes, at least 1)."""
        n = max(1, math.ceil((self.paused_until - self.clock()) / 60))
        return Failed(self.paused_reason, MSG[self.paused_reason][0 if tried else 1].format(
            left=f"{n} minute{'' if n == 1 else 's'}"))

    def _pause(self, reason: str, seconds: float) -> None:
        self.paused_until = self.clock() + seconds
        self.paused_reason = reason
        log.warning("ERATV lookups paused for %d minutes (%s)", seconds // 60, reason)
