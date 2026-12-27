"""Notices to the owner for recorded spend and provider balance refusals."""

from datetime import datetime
from threading import Lock
from zoneinfo import ZoneInfo

from ..safety import fail_open
from . import limits
from .channels import OWN
from .words import tr


class SpendNotices:
    def __init__(self, post_message):
        self.post_message = post_message
        self._lock = Lock()
        self._pending = set()
        self._sent = {}

    def _send_once(self, topic, key, text):
        token = (topic, key)
        with self._lock:
            if self._sent.get(topic) == key or token in self._pending:
                return
            self._pending.add(token)
        try:
            delivered = self.post_message(text).ok
            if delivered:
                with self._lock:
                    self._sent[topic] = key
        finally:
            with self._lock:
                self._pending.remove(token)

    @fail_open
    def daily(self, *, platform=None, **_event):
        if platform not in OWN:
            return
        config = limits.settings()
        zone = ZoneInfo(config.timezone)
        windows = limits.collect(config=config, now=datetime.now(zone), zone=zone)
        daily = next((window for window in windows if window.scope == limits.DAY), None)
        if daily is None or daily.reached is None:
            return
        self._send_once(
            "daily", (daily.start, daily.reached),
            tr("Эгида достигла {reached} дневного лимита по записанным расходам. "
               "Списано ${charged}, оценено ${estimated}, лимит ${limit}. "
               "Вызовов без полной цены: {unpriced}. Подробности в /spend.",
               reached=f"{daily.reached:.0%}", charged=f"{daily.charged:f}", estimated=f"{daily.estimated:f}",
               limit=f"{daily.limit:f}", unpriced=daily.unpriced),
        )

    @fail_open
    def balance(self, *, platform=None, reason=None, status_code=None, provider="", turn_id="", **_event):
        if platform not in OWN or (reason != "billing" and status_code != 402):
            return
        self._send_once(
            "balance", (provider, turn_id),
            tr("Поставщик отклонил запрос из-за баланса или лимита счёта. Проверьте кабинет поставщика."),
        )
