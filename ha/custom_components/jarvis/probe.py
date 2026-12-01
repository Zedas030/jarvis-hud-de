"""Ends listening early when what the satellite hears is not the user's voice.

A TV or a video wakes the satellite now and then. Jarvis drops what it says (speaker check, voice_match.py), but
Home Assistant keeps listening until its VAD hears a pause — with a TV talking that is the 15-s cap, and the room's
speakers stay muted all that time (listen_duck). So while the audio still comes in, every window of PROBE_WINDOW_S
goes to Jarvis' /api/hear?probe=1; PROBE_RUNS foreign windows in a row and the stream is cut. A window that sounds
like the user ends the checks for this utterance; an unsure one, or one without enough speech, counts for nothing
(2-s windows of TV scatter into "unsure" now and then; his own come out "match" within the first two).
Plain asyncio (no Home Assistant imports), so it can be tested on its own.
"""
from __future__ import annotations

import asyncio
import logging

from .const import PROBE_RUNS, PROBE_WINDOW_S

_LOGGER = logging.getLogger(__name__)

WINDOW_BYTES = int(PROBE_WINDOW_S * 16000) * 2


class Prober:
    def __init__(self, client, window_bytes: int = WINDOW_BYTES, runs: int = PROBE_RUNS) -> None:
        self._client = client
        self._window = window_bytes
        self._runs = runs
        self._next = window_bytes
        self._task: asyncio.Task | None = None
        self._foreign = 0
        self._done = False          # his voice was heard, or the checks failed: no more windows
        self.cut = False

    def feed(self, audio: bytearray) -> bool:
        """After each chunk: True once listening should stop."""
        if self._task is not None and self._task.done():
            self._take(self._task)
            self._task = None
        if self.cut or self._done:
            return self.cut
        if self._task is None and len(audio) >= self._next:
            window = bytes(audio[self._next - self._window:self._next])
            self._next += self._window
            self._task = asyncio.ensure_future(self._client.probe(window))
        return self.cut

    def _take(self, task: asyncio.Task) -> None:
        try:
            out = task.result()
        except Exception as err:  # noqa: BLE001 — Jarvis busy or down: never cut him off over that
            _LOGGER.debug("voice probe failed: %s", err)
            self._done = True
            return
        voice = out.get("voice")
        if voice == "other":
            self._foreign += 1
            if self._foreign >= self._runs:
                _LOGGER.info("not the user's voice for %d windows: listening stopped", self._foreign)
                self.cut = True
        elif voice == "match" or voice == "off":
            self._done = True

    def close(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None
