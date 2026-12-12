"""Fake websocket connections and a fake clock for the streaming adapters
(Phase 16 D4). No socket is opened."""

import json

from channels.adapters.wsclient import WsClosed

# Script markers.
IDLE = "__idle__"  # nothing arrives for the whole recv timeout
STOP = "__stop__"  # the runner asks the session to stop


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


class FakeSession:
    """The runner's `StreamSession` surface: `stop` and `mark_ok()`."""

    class _Flag:
        def __init__(self):
            self._set = False

        def set(self):
            self._set = True

        def is_set(self):
            return self._set

    def __init__(self):
        self.stop = self._Flag()
        self.oks = 0

    def mark_ok(self):
        self.oks += 1


class FakeWs:
    """Plays `script` to the adapter: a dict/str is a received text frame,
    `IDLE` lets the recv timeout pass on the clock, `STOP` sets the
    session's stop flag, a `WsClosed` is raised, a callable is called.
    An exhausted script is a dropped connection (`network`)."""

    def __init__(self, script, *, clock, session=None, on_send=None):
        self.script = list(script)
        self.clock = clock
        self.session = session
        self.on_send = on_send
        self.sent = []
        self.pings = 0
        self.closed_with = None
        self.last_activity = clock()

    def recv(self, timeout):
        if not self.script:
            raise WsClosed("network")
        item = self.script.pop(0)
        if item == IDLE:
            self.clock.now += timeout
            return None
        if item == STOP:
            self.session.stop.set()
            return None
        if isinstance(item, WsClosed):
            raise item
        if callable(item):
            item()
            return None
        self.last_activity = self.clock()
        return item if isinstance(item, str) else json.dumps(item)

    def send_text(self, text):
        frame = json.loads(text)
        self.sent.append(frame)
        if self.on_send is not None:
            self.on_send(frame)

    def ping(self):
        self.pings += 1

    def close(self, code=1000):
        self.closed_with = code


class Dialer:
    """A `ws_connect` stand-in: hands out the queued FakeWs connections and
    records the URLs dialled."""

    def __init__(self, *connections):
        self.connections = list(connections)
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        if not self.connections:
            raise WsClosed("network")
        return self.connections.pop(0)
