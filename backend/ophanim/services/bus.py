"""Interner Nachrichtenverteiler für die Live-Aktualisierung der Oberfläche."""

import asyncio


class Bus:
    def __init__(self):
        self._subs: set[asyncio.Queue] = set()
        self._loop: asyncio.AbstractEventLoop | None = None

    def attach(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)

    def publish(self, msg: dict) -> None:
        """Darf aus jedem Thread aufgerufen werden."""
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._deliver, msg)

    def _deliver(self, msg: dict) -> None:
        for q in list(self._subs):
            if not q.full():  # Langsame Empfänger verpassen Nachrichten, bremsen aber niemanden.
                q.put_nowait(msg)


bus = Bus()
