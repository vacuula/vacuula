"""Native push notifications for robot events (ntfy / generic webhook).

Disabled unless a channel is configured (see env.py). Robot protocol
handlers only enqueue state snapshots here; delivery happens on a worker
thread with timeouts, so a slow or dead notification server can never
block a robot connection. Notifications are transition-only: the first
state seen for a robot after server start baselines silently.
"""
from __future__ import annotations

import fnmatch
import json
import logging
import queue
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from vacuula_server.error_messages import describe

logger = logging.getLogger(__name__)

ALL_EVENTS = ("error", "alert", "started", "paused", "resumed", "finished",
              "docked", "charged", "paused_reminder",
              "offline", "online", "low_battery")

# Gen3 (numeric state/action, see app/src/types/neato/gen3/state.ts)
_GEN3_CLEANING_ACTIONS = {1, 2, 3, 11}  # house/spot/manual/map cleaning
_GEN3_DOCKING_ACTION = 4


@dataclass(frozen=True)
class NotificationConfig:
    enabled: bool = False
    ntfy_url: str = "https://ntfy.sh"
    ntfy_topic: str | None = None
    ntfy_token: str | None = None
    webhook_url: str | None = None
    click_url: str | None = None  # public base URL of the web app
    events: frozenset = frozenset(ALL_EVENTS)
    # Robot error/alert codes to never notify about / the only ones to
    # notify about. Patterns, fnmatch-style (e.g. "*_hanging").
    ignore_codes: tuple = ()
    only_codes: tuple = ()
    remind_seconds: int = 0  # 0 = never repeat a still-active error/alert
    paused_remind_seconds: int = 1800  # paused this long -> reminder; 0 = off
    offline_seconds: int = 90  # debounce before reporting a robot offline
    low_battery_pct: int = 20
    http_timeout: float = 10.0

    @classmethod
    def from_env(cls) -> NotificationConfig:
        from vacuula_server import env

        events = frozenset(
            e.strip().lower()
            for e in (env.NOTIFICATION_EVENTS or "").split(",")
            if e.strip()
        ) or frozenset(ALL_EVENTS)
        unknown = events - set(ALL_EVENTS)
        if unknown:
            logger.warning("Ignoring unknown NOTIFICATION_EVENTS: %s", sorted(unknown))
            events &= set(ALL_EVENTS)
        return cls(
            enabled=env.NOTIFICATIONS_ENABLED,
            ntfy_url=(env.NTFY_URL or "https://ntfy.sh").rstrip("/"),
            ntfy_topic=env.NTFY_TOPIC,
            ntfy_token=env.NTFY_TOKEN,
            webhook_url=env.NOTIFICATION_WEBHOOK_URL,
            click_url=(env.NOTIFICATION_CLICK_URL or "").rstrip("/") or None,
            events=events,
            ignore_codes=parse_code_patterns(env.NOTIFICATION_IGNORE_CODES),
            only_codes=parse_code_patterns(env.NOTIFICATION_ONLY_CODES),
            remind_seconds=max(0, env.NOTIFICATION_REMIND_SECONDS),
            paused_remind_seconds=max(
                0, env.NOTIFICATION_PAUSED_REMIND_SECONDS),
            offline_seconds=max(0, env.NOTIFICATION_OFFLINE_SECONDS),
            low_battery_pct=env.NOTIFICATION_LOW_BATTERY_PCT,
        )

    @property
    def has_channel(self) -> bool:
        return bool(self.ntfy_topic or self.webhook_url)

    def click_for(self, serial: str | None) -> str | None:
        if not self.click_url:
            return None
        if not serial:
            return self.click_url
        return f"{self.click_url}/?robot={urllib.parse.quote(str(serial), safe='')}"


@dataclass(frozen=True)
class Notification:
    event: str
    title: str
    message: str
    priority: str = "default"  # ntfy scale: min|low|default|high|urgent
    tags: str = "robot"
    serial: str | None = None
    name: str | None = None


@dataclass
class _RobotTrack:
    name: str | None = None
    seen_state: bool = False
    connected: bool | None = None
    offline_since: float | None = None
    offline_reported: bool = False
    error: str = ""
    alert: str = ""
    error_sent_at: float = 0.0
    alert_sent_at: float = 0.0
    was_cleaning: bool = False  # a cleaning session is in progress
    paused_now: bool = False
    paused_since: float | None = None
    paused_reminded_at: float = 0.0
    docked_now: bool = False
    charged_reported: bool = False
    low_battery_reported: bool = False


def _normalize_code(value) -> str:
    """Canonical form for code comparison: lowercase, no dotted prefix."""
    return (str(value).strip().lower().rsplit(".", 1)[-1]
            .replace("-", "_").replace(" ", "_"))


def parse_code_patterns(raw: str | None) -> tuple:
    """Comma-separated code patterns from an env var -> normalized tuple."""
    return tuple(
        _normalize_code(part)
        for part in (raw or "").split(",") if part.strip())


def _code_allowed(code: str, ignore_codes: tuple, only_codes: tuple) -> bool:
    """Whether an error/alert code may notify. Ignore wins over only."""
    key = _normalize_code(code)
    if any(fnmatch.fnmatchcase(key, pat) for pat in ignore_codes):
        return False
    return not only_codes or any(
        fnmatch.fnmatchcase(key, pat) for pat in only_codes)


def _humanize(code: str) -> str:
    text = str(code).replace("_", " ").strip()
    return text[:1].upper() + text[1:] if text else ""


def _clean(value, generation: str | None = None,
           ignore_codes: tuple = (), only_codes: tuple = ()) -> str:
    """Normalize an error/alert field to human-readable text.

    Known robot codes map to the web app's English messages (see
    error_messages.py); unknown codes fall back to a humanized form and
    free-text values pass through untouched. Empty/placeholder values
    mean healthy. Codes filtered out by ignore_codes/only_codes also
    read as healthy, so they produce no push, cleared, or reminder.
    Mapping happens before state is stored, so transition comparisons
    and cleared/reminder messages stay consistent.
    """
    if value is None or value is False:
        return ""
    if isinstance(value, (list, tuple)):
        parts = [_clean(v, generation, ignore_codes, only_codes) for v in value]
        return ", ".join(p for p in parts if p)
    if isinstance(value, dict):
        return _clean(value.get("code") or value.get("message") or "",
                      generation, ignore_codes, only_codes)
    text = str(value).strip()
    if text.lower() in ("", "none", "null", "0", "ok", "false"):
        return ""
    if not _code_allowed(text, ignore_codes, only_codes):
        return ""
    mapped = describe(text, generation)
    if mapped:
        return mapped
    if " " in text:  # already a human sentence, not a code
        return text
    return _humanize(text)


class NotificationEngine:
    """Pure transition logic: feed snapshots, get Notifications out."""

    def __init__(self, config: NotificationConfig):
        self.config = config
        self._robots: dict[str, _RobotTrack] = {}
        self._lock = threading.Lock()

    def _track(self, serial: str) -> _RobotTrack:
        return self._robots.setdefault(serial, _RobotTrack())

    def _name(self, serial: str, track: _RobotTrack) -> str:
        return track.name or serial

    # -- connectivity (from robots_snapshot) ------------------------------
    def on_robots_snapshot(self, snapshot: dict, now: float | None = None) -> list[Notification]:
        now = time.time() if now is None else now
        out: list[Notification] = []
        with self._lock:
            for serial, info in (snapshot or {}).items():
                if not isinstance(info, dict):
                    continue
                track = self._track(serial)
                if info.get("name"):
                    track.name = str(info["name"])
                connected = bool(info.get("connected"))
                if track.connected is None:
                    # First sighting after server start: baseline silently.
                    track.connected = connected
                    if not connected:
                        track.offline_since = now
                    continue
                if connected and not track.connected:
                    track.offline_since = None
                    if track.offline_reported and "online" in self.config.events:
                        name = self._name(serial, track)
                        out.append(Notification(
                            "online", f"{name} is back online",
                            f"{name} reconnected to Vacuula.",
                            priority="low", tags="white_check_mark",
                            serial=serial, name=name))
                    track.offline_reported = False
                elif not connected and track.connected:
                    track.offline_since = now
                track.connected = connected
            out.extend(self._offline_due(now))
        return out

    def _offline_due(self, now: float) -> list[Notification]:
        out = []
        for serial, track in self._robots.items():
            if (track.connected is False and not track.offline_reported
                    and track.offline_since is not None
                    and now - track.offline_since >= self.config.offline_seconds
                    and "offline" in self.config.events):
                name = self._name(serial, track)
                out.append(Notification(
                    "offline", f"{name} is offline",
                    f"{name} has not been connected to Vacuula for "
                    f"{int(now - track.offline_since)} seconds.",
                    priority="high", tags="warning", serial=serial, name=name))
                track.offline_reported = True
        return out

    # -- robot state -------------------------------------------------------
    def on_state(self, serial: str, *, error="", alert="", generation=None,
                 cleaning=False,
                 paused=False, done=False, docking=False, charge=None,
                 docked=False, charging=False, name=None,
                 now: float | None = None) -> list[Notification]:
        now = time.time() if now is None else now
        out: list[Notification] = []
        with self._lock:
            track = self._track(serial)
            if name:
                track.name = name
            display = self._name(serial, track)
            first = not track.seen_state
            track.seen_state = True
            if track.connected is None:
                track.connected = True

            for kind, current in (
                    ("error", _clean(error, generation,
                                     self.config.ignore_codes,
                                     self.config.only_codes)),
                    ("alert", _clean(alert, generation,
                                     self.config.ignore_codes,
                                     self.config.only_codes))):
                previous = getattr(track, kind)
                sent_at = getattr(track, f"{kind}_sent_at")
                if current and current != previous:
                    if not first and kind in self.config.events:
                        out.append(Notification(
                            kind, f"{display} {kind}", f"{display}: {current}",
                            priority="high" if kind == "error" else "default",
                            tags="rotating_light" if kind == "error" else "warning",
                            serial=serial, name=display))
                    setattr(track, f"{kind}_sent_at", now)
                elif (current and self.config.remind_seconds and not first
                        and kind in self.config.events
                        and now - sent_at >= self.config.remind_seconds):
                    out.append(Notification(
                        kind, f"{display} {kind} (still active)",
                        f"{display}: {current}",
                        priority="high" if kind == "error" else "default",
                        tags="warning", serial=serial, name=display))
                    setattr(track, f"{kind}_sent_at", now)
                elif not current and previous and not first and kind in self.config.events:
                    out.append(Notification(
                        f"{kind}_cleared", f"{display} {kind} cleared",
                        f"{display}: {previous} is cleared.",
                        priority="low", tags="white_check_mark",
                        serial=serial, name=display))
                setattr(track, kind, current)

            # Cleaning lifecycle. was_cleaning tracks the whole session
            # (until done), so an error that briefly takes the robot out
            # of the cleaning state does not re-fire "started" when it
            # recovers; paused -> cleaning is "resumed", never "started".
            if not first:
                lifecycle = None
                if paused and track.was_cleaning and not track.paused_now:
                    lifecycle = ("paused", f"{display} paused",
                                 f"{display} cleaning paused.", "pause_button")
                elif cleaning and track.paused_now:
                    lifecycle = ("resumed", f"{display} resumed cleaning",
                                 f"{display} resumed cleaning.", "play_button")
                elif cleaning and not track.was_cleaning:
                    lifecycle = ("started", f"{display} started cleaning",
                                 f"{display} started cleaning.", "broom")
                if lifecycle and lifecycle[0] in self.config.events:
                    event, title, message, tags = lifecycle
                    out.append(Notification(
                        event, title, message, priority="low", tags=tags,
                        serial=serial, name=display))
            if cleaning or paused:
                track.was_cleaning = True
            if paused and not track.paused_now:
                track.paused_since = now
                track.paused_reminded_at = 0.0
            elif not paused:
                track.paused_since = None
                track.paused_reminded_at = 0.0
            track.paused_now = bool(paused)

            # Docked is its own confirmation, distinct from finished
            # (which fires when docking starts / the robot goes idle):
            # finished, then docked seconds later, is two pushes by
            # design; either can be filtered out via NOTIFICATION_EVENTS.
            if docked and not track.docked_now and not first \
                    and "docked" in self.config.events:
                out.append(Notification(
                    "docked", f"{display} docked",
                    f"{display} is back on its dock.",
                    priority="low", tags="house", serial=serial, name=display))
            track.docked_now = bool(docked)

            if isinstance(charge, (int, float)):
                if charge < 99:
                    track.charged_reported = False
                elif (charge >= 100 and (docked or charging)
                        and not track.charged_reported):
                    if not first and "charged" in self.config.events:
                        out.append(Notification(
                            "charged", f"{display} fully charged",
                            f"{display} is fully charged (100%).",
                            priority="low", tags="electric_plug",
                            serial=serial, name=display))
                    track.charged_reported = True
            if done and track.was_cleaning and not first and "finished" in self.config.events:
                battery = f" Battery {charge:.0f}%." if isinstance(charge, (int, float)) else ""
                out.append(Notification(
                    "finished", f"{display} finished cleaning",
                    f"{display} is {'docking' if docking else 'idle'}.{battery}",
                    priority="low", tags="white_check_mark",
                    serial=serial, name=display))
            if done:
                track.was_cleaning = False
                track.paused_now = False

            if isinstance(charge, (int, float)):
                low = (charge <= self.config.low_battery_pct
                       and not docked and not charging)
                if low and not track.low_battery_reported and not first \
                        and "low_battery" in self.config.events:
                    out.append(Notification(
                        "low_battery", f"{display} battery low",
                        f"{display} is at {charge:.0f}% and not on its dock.",
                        tags="battery", serial=serial, name=display))
                track.low_battery_reported = bool(low)
        return out

    def tick(self, now: float | None = None) -> list[Notification]:
        """Periodic sweep: offline debounce + still-active reminders."""
        now = time.time() if now is None else now
        with self._lock:
            out = self._offline_due(now)
            if self.config.paused_remind_seconds and \
                    "paused_reminder" in self.config.events:
                # First reminder after paused_remind_seconds paused;
                # repeats every remind_seconds if set, else every
                # paused_remind_seconds. Cleared by resume/dock/finish
                # (anything that leaves the paused state).
                repeat = (self.config.remind_seconds
                          or self.config.paused_remind_seconds)
                for serial, track in self._robots.items():
                    if track.paused_since is None:
                        continue
                    last = track.paused_reminded_at or track.paused_since
                    interval = (self.config.paused_remind_seconds
                                if not track.paused_reminded_at else repeat)
                    if now - last >= interval:
                        display = self._name(serial, track)
                        minutes = int((now - track.paused_since) // 60)
                        out.append(Notification(
                            "paused_reminder",
                            f"{display} still paused",
                            f"{display} has been paused for {minutes} minutes.",
                            tags="pause_button", serial=serial, name=display))
                        track.paused_reminded_at = now
            if self.config.remind_seconds:
                for serial, track in self._robots.items():
                    if not track.seen_state:
                        continue
                    display = self._name(serial, track)
                    for kind in ("error", "alert"):
                        current = getattr(track, kind)
                        if (current and kind in self.config.events
                                and now - getattr(track, f"{kind}_sent_at")
                                >= self.config.remind_seconds):
                            out.append(Notification(
                                kind, f"{display} {kind} (still active)",
                                f"{display}: {current}",
                                priority="high" if kind == "error" else "default",
                                tags="warning", serial=serial, name=display))
                            setattr(track, f"{kind}_sent_at", now)
            return out


# -- payload normalization for the two generations ------------------------

def gen3_state_kwargs(data: dict) -> dict | None:
    """Gen3 state event/response body -> on_state kwargs (None if not state)."""
    if not isinstance(data, dict):
        return None
    body = data.get("data") if isinstance(data.get("data"), dict) else data
    if not isinstance(body, dict) or "state" not in body:
        return None
    state, action = body.get("state"), body.get("action")
    details = body.get("details") or {}
    return {
        "generation": "gen3",
        "error": body.get("error"), "alert": body.get("alert"),
        "cleaning": action in _GEN3_CLEANING_ACTIONS and state != 3,
        "paused": state == 3,
        "done": state == 1 or action == _GEN3_DOCKING_ACTION,
        "docking": action == _GEN3_DOCKING_ACTION,
        "charge": details.get("charge"),
        "docked": bool(details.get("isDocked")),
        "charging": bool(details.get("isCharging")),
    }


def gen4_state_kwargs(body: dict) -> dict | None:
    """Gen4 peer.state / state.show body -> on_state kwargs."""
    if not isinstance(body, dict) or "state" not in body:
        return None
    errors, alerts = [], []
    for err in body.get("errors") or []:
        if isinstance(err, dict):
            target = alerts if err.get("severity") == "warning" else errors
            target.append(err.get("code", ""))
        else:
            errors.append(err)
    state, action = body.get("state"), body.get("action")
    details = body.get("details") or {}
    return {
        "generation": "gen4",
        "error": errors, "alert": alerts,
        "cleaning": action == "cleaning" and state != "paused",
        "paused": state == "paused",
        "done": state == "idle" or action == "docking",
        "docking": action == "docking",
        "charge": details.get("charge"),
        "docked": bool(details.get("is_docked")),
        "charging": bool(details.get("is_charging")),
    }


# -- delivery ---------------------------------------------------------------

def _post(url: str, data: bytes, headers: dict, timeout: float) -> None:
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        resp.read()


def deliver(config: NotificationConfig, note: Notification) -> None:
    """Send one notification to every configured channel. Raises on failure
    of all channels; per-channel failures are logged."""
    click = config.click_for(note.serial)
    errors = []
    if config.ntfy_topic:
        headers = {"Title": note.title, "Priority": note.priority, "Tags": note.tags}
        if click:
            headers["Click"] = click
        if config.ntfy_token:
            headers["Authorization"] = f"Bearer {config.ntfy_token}"
        try:
            _post(f"{config.ntfy_url}/{urllib.parse.quote(config.ntfy_topic)}",
                  note.message.encode(), headers, config.http_timeout)
        except Exception as e:  # noqa: BLE001 - logged, never propagated to robots
            errors.append(e)
            logger.warning("ntfy notification failed: %s: %s", type(e).__name__, e)
    if config.webhook_url:
        payload = json.dumps({
            "event": note.event, "title": note.title, "message": note.message,
            "priority": note.priority, "tags": note.tags,
            "serial": note.serial, "name": note.name, "click": click,
        }).encode()
        try:
            _post(config.webhook_url, payload,
                  {"Content-Type": "application/json"}, config.http_timeout)
        except Exception as e:  # noqa: BLE001
            errors.append(e)
            logger.warning("webhook notification failed: %s: %s", type(e).__name__, e)
    if errors and len(errors) == bool(config.ntfy_topic) + bool(config.webhook_url):
        raise errors[0]


class NotificationService:
    """Queue + worker thread around the engine. All entry points are
    non-blocking and safe to call from robot protocol handlers."""

    def __init__(self, config: NotificationConfig | None = None):
        self.config = config or NotificationConfig.from_env()
        self.engine = NotificationEngine(self.config)
        self._queue: queue.Queue = queue.Queue(maxsize=100)
        self._thread: threading.Thread | None = None

    @property
    def active(self) -> bool:
        return self.config.enabled and self.config.has_channel

    def start(self) -> bool:
        if not self.config.enabled:
            return False
        if not self.config.has_channel:
            logger.warning(
                "Notifications enabled but no channel configured "
                "(set NTFY_TOPIC or NOTIFICATION_WEBHOOK_URL); staying off")
            return False
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._run, name="vacuula-notifications", daemon=True)
            self._thread.start()
            logger.info(
                "Notifications on (ntfy=%s webhook=%s events=%s%s%s)",
                bool(self.config.ntfy_topic), bool(self.config.webhook_url),
                ",".join(sorted(self.config.events)),
                f" ignore_codes={','.join(self.config.ignore_codes)}"
                if self.config.ignore_codes else "",
                f" only_codes={','.join(self.config.only_codes)}"
                if self.config.only_codes else "")
        return True

    def _enqueue(self, notes: list[Notification]) -> None:
        for note in notes:
            try:
                self._queue.put_nowait(note)
            except queue.Full:
                logger.warning("Notification queue full, dropping: %s", note.title)

    def _run(self) -> None:
        while True:
            try:
                note = self._queue.get(timeout=5)
            except queue.Empty:
                note = None
            if note is not None:
                try:
                    deliver(self.config, note)
                except Exception:  # noqa: BLE001 - already logged in deliver()
                    logger.debug("notification delivery failed (see above)")
            try:
                self._enqueue(self.engine.tick())
            except Exception:
                logger.exception("notification tick failed")

    # Entry points used by the protocol handlers. Each is a no-op (and does
    # no work beyond a flag check) when notifications are not configured.
    def robots_changed(self, snapshot: dict) -> None:
        if self.active:
            self._enqueue(self.engine.on_robots_snapshot(snapshot))

    def gen3_event(self, serial: str, decoded: dict) -> None:
        if not self.active:
            return
        kwargs = gen3_state_kwargs(decoded)
        if kwargs:
            self._enqueue(self.engine.on_state(serial, **kwargs))

    def gen4_event(self, serial: str, data: dict) -> None:
        if not self.active or not isinstance(data, dict):
            return
        service = (data.get("to") or {}).get("service")
        if service == "peer.state":
            kwargs = gen4_state_kwargs(data.get("body") or {})
            if kwargs:
                self._enqueue(self.engine.on_state(serial, **kwargs))
        # robots.error_codes events are intentionally not used here:
        # peer.state already carries the full errors list, and feeding a
        # partial snapshot would look like the other fields cleared.

    def gen4_response(self, serial: str, data: dict) -> None:
        """state.show command responses also carry full state."""
        if not self.active or not isinstance(data, dict):
            return
        kwargs = gen4_state_kwargs(data.get("body") or {})
        if kwargs:
            self._enqueue(self.engine.on_state(serial, **kwargs))


_service: NotificationService | None = None
_service_lock = threading.Lock()


def get_service() -> NotificationService:
    global _service
    with _service_lock:
        if _service is None:
            _service = NotificationService()
        return _service


def start_notifications() -> bool:
    return get_service().start()
