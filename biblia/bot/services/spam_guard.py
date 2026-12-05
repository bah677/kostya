"""Bound per-user paid work before media recognition or feature handlers run."""

from collections import deque
from dataclasses import dataclass, field
from hashlib import sha256
import time
import unicodedata


SPAM_NOTICE = "Слишком много сообщений подряд. Сделайте паузу и попробуйте позже."
MAX_PENDING_MESSAGES = 3


@dataclass
class _UserWindow:
    accepted: deque = field(default_factory=deque)
    fingerprints: dict = field(default_factory=dict)
    blocked_until: float = 0
    last_notice: float = float('-inf')
    touched: float = 0


class SpamGuard:
    def __init__(self, *, clock=time.monotonic):
        self.clock = clock
        self.users: dict[int, _UserWindow] = {}
        self._last_cleanup = 0

    def _window(self, user_id):
        now = self.clock()
        if now - self._last_cleanup > 3600:
            self.users = {uid: w for uid, w in self.users.items()
                          if now - w.touched < 86400 or w.blocked_until > now}
            self._last_cleanup = now
        w = self.users.setdefault(user_id, _UserWindow())
        w.touched = now
        while w.accepted and w.accepted[0] <= now - 86400:
            w.accepted.popleft()
        w.fingerprints = {key: ts for key, ts in w.fingerprints.items() if ts > now - 90}
        return w

    def blocked(self, user_id):
        return self._window(user_id).blocked_until > self.clock()

    def suspend(self, user_id, *, seconds=60):
        w = self._window(user_id)
        w.blocked_until = max(w.blocked_until, self.clock() + seconds)

    def should_notify(self, user_id):
        w = self._window(user_id)
        now = self.clock()
        if now - w.last_notice < 60:
            return False
        w.last_notice = now
        return True

    def admit(self, user_id, fingerprint=''):
        """Return accepted/duplicate/limited; rejected work never reaches an API."""
        w = self._window(user_id)
        now = self.clock()
        if w.blocked_until > now:
            return 'limited'
        # Even duplicate floods count towards the burst limit, so they also
        # cancel work already queued instead of silently accumulating forever.
        if len(w.accepted) >= 150:
            self.suspend(user_id, seconds=max(60, w.accepted[0] + 86400 - now))
            return 'limited'
        recent_hour = [ts for ts in w.accepted if ts > now - 3600]
        if len(recent_hour) >= 60:
            self.suspend(user_id, seconds=max(60, recent_hour[0] + 3600 - now))
            return 'limited'
        if sum(ts > now - 60 for ts in w.accepted) >= 8:
            self.suspend(user_id)
            return 'limited'
        w.accepted.append(now)
        if fingerprint:
            digest = sha256(unicodedata.normalize('NFKC', ' '.join(fingerprint.casefold().split())).encode()).digest()
            if digest in w.fingerprints:
                return 'duplicate'
            w.fingerprints[digest] = now
        return 'accepted'
