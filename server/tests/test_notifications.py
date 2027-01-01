"""Unit tests for native notifications. Stdlib only:

    python3 -m unittest discover -s server/tests -v
"""
import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from vacuula_server.notifications import (
    Notification,
    NotificationConfig,
    NotificationEngine,
    deliver,
    gen3_state_kwargs,
    gen4_state_kwargs,
    parse_code_patterns,
)

CFG = NotificationConfig(
    enabled=True, ntfy_topic="test-topic",
    click_url="https://vacuula.example.com",
    remind_seconds=3600, offline_seconds=90, low_battery_pct=20,
)


def titles(notes):
    return [n.title for n in notes]


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.engine = NotificationEngine(CFG)
        self.engine.on_robots_snapshot(
            {"OPS1": {"name": "Kitchen", "connected": True},
             "OPS2": {"name": "Upstairs", "connected": True}}, now=0)

    def test_first_state_baselines_silently(self):
        notes = self.engine.on_state("OPS1", error="brush_stuck", now=1)
        self.assertEqual(notes, [])
        # Same error again: still no spam. New error: notified.
        self.assertEqual(self.engine.on_state("OPS1", error="brush_stuck", now=2), [])
        notes = self.engine.on_state("OPS1", error="dustbin_missing", now=3)
        self.assertEqual(titles(notes), ["Kitchen error"])
        self.assertEqual(notes[0].message, "Kitchen: Dustbin missing")
        self.assertEqual(notes[0].priority, "high")

    def test_alert_and_cleared(self):
        self.engine.on_state("OPS1", now=1)
        notes = self.engine.on_state("OPS1", alert="dustbin_full", now=2)
        self.assertEqual(titles(notes), ["Kitchen alert"])
        notes = self.engine.on_state("OPS1", now=3)
        self.assertEqual(titles(notes), ["Kitchen alert cleared"])
        self.assertEqual(notes[0].event, "alert_cleared")

    def test_finished_after_pause(self):
        self.engine.on_state("OPS1", cleaning=True, charge=80, now=1)
        self.engine.on_state("OPS1", paused=True, charge=70, now=2)
        notes = self.engine.on_state("OPS1", done=True, docking=True, charge=54, now=3)
        self.assertEqual(titles(notes), ["Kitchen finished cleaning"])
        self.assertIn("docking. Battery 54%.", notes[0].message)
        # Idle again without cleaning: nothing.
        self.assertEqual(self.engine.on_state("OPS1", done=True, now=4), [])

    def test_low_battery_only_undocked(self):
        self.engine.on_state("OPS1", charge=50, now=1)
        notes = self.engine.on_state("OPS1", charge=15, now=2)
        self.assertEqual(titles(notes), ["Kitchen battery low"])
        self.assertEqual(self.engine.on_state("OPS1", charge=14, now=3), [])
        self.engine.on_state("OPS1", charge=90, docked=True, charging=True, now=4)
        self.assertEqual(
            self.engine.on_state("OPS1", charge=10, docked=True, now=5), [])

    def test_offline_debounce_and_online(self):
        snap = {"OPS1": {"name": "Kitchen", "connected": False},
                "OPS2": {"name": "Upstairs", "connected": True}}
        self.assertEqual(self.engine.on_robots_snapshot(snap, now=10), [])
        self.assertEqual(self.engine.tick(now=50), [])  # inside debounce
        notes = self.engine.tick(now=101)
        self.assertEqual(titles(notes), ["Kitchen is offline"])
        self.assertEqual(self.engine.tick(now=200), [])  # not repeated
        snap["OPS1"]["connected"] = True
        notes = self.engine.on_robots_snapshot(snap, now=210)
        self.assertEqual(titles(notes), ["Kitchen is back online"])

    def test_reconnect_inside_debounce_is_silent(self):
        snap = {"OPS2": {"name": "Upstairs", "connected": False}}
        self.engine.on_robots_snapshot(snap, now=10)
        snap["OPS2"]["connected"] = True
        self.assertEqual(self.engine.on_robots_snapshot(snap, now=20), [])
        self.assertEqual(self.engine.tick(now=500), [])

    def test_reminder(self):
        self.engine.on_state("OPS1", now=0)
        self.engine.on_state("OPS1", error="brush_stuck", now=10)
        self.assertEqual(self.engine.tick(now=100), [])
        notes = self.engine.tick(now=10 + 3600)
        self.assertEqual(titles(notes), ["Kitchen error (still active)"])

    def test_event_filter(self):
        engine = NotificationEngine(NotificationConfig(
            enabled=True, ntfy_topic="t", events=frozenset({"error"})))
        engine.on_state("S1", now=0)
        self.assertEqual(engine.on_state("S1", alert="dustbin_full", now=1), [])
        self.assertEqual(len(engine.on_state("S1", error="x_y", now=2)), 1)


class LifecycleTest(unittest.TestCase):
    """started / paused / resumed cleaning lifecycle events."""

    def setUp(self):
        self.engine = NotificationEngine(CFG)
        self.engine.on_robots_snapshot(
            {"OPS1": {"name": "Kitchen", "connected": True}}, now=0)

    def test_started_paused_resumed_finished(self):
        self.engine.on_state("OPS1", done=True, docked=True, now=1)  # baseline
        notes = self.engine.on_state("OPS1", cleaning=True, now=2)
        self.assertEqual([n.event for n in notes], ["started"])
        self.assertEqual(titles(notes), ["Kitchen started cleaning"])
        self.assertEqual(notes[0].priority, "low")
        # Still cleaning: no repeat.
        self.assertEqual(self.engine.on_state("OPS1", cleaning=True, now=3), [])
        notes = self.engine.on_state("OPS1", paused=True, now=4)
        self.assertEqual([n.event for n in notes], ["paused"])
        self.assertEqual(titles(notes), ["Kitchen paused"])
        self.assertEqual(self.engine.on_state("OPS1", paused=True, now=5), [])
        notes = self.engine.on_state("OPS1", cleaning=True, now=6)
        self.assertEqual([n.event for n in notes], ["resumed"])  # not started
        notes = self.engine.on_state(
            "OPS1", done=True, docking=True, charge=60, now=7)
        self.assertEqual([n.event for n in notes], ["finished"])
        # A new clean after finishing is a fresh started.
        notes = self.engine.on_state("OPS1", cleaning=True, now=8)
        self.assertEqual([n.event for n in notes], ["started"])

    def test_baseline_cleaning_or_paused_is_silent(self):
        # Server starts mid-clean: no started spam, pause still reports.
        self.assertEqual(self.engine.on_state("OPS1", cleaning=True, now=1), [])
        notes = self.engine.on_state("OPS1", paused=True, now=2)
        self.assertEqual([n.event for n in notes], ["paused"])
        # Server starts while paused: silent, resume reports.
        engine = NotificationEngine(CFG)
        self.assertEqual(engine.on_state("S1", paused=True, now=1), [])
        notes = engine.on_state("S1", cleaning=True, now=2)
        self.assertEqual([n.event for n in notes], ["resumed"])

    def test_pause_then_dock_is_finished_only(self):
        self.engine.on_state("OPS1", done=True, now=1)
        self.engine.on_state("OPS1", cleaning=True, now=2)
        self.engine.on_state("OPS1", paused=True, now=3)
        notes = self.engine.on_state(
            "OPS1", done=True, docking=True, charge=55, now=4)
        self.assertEqual([n.event for n in notes], ["finished"])
        # Cleaning again after that is started, not resumed.
        notes = self.engine.on_state("OPS1", cleaning=True, now=5)
        self.assertEqual([n.event for n in notes], ["started"])

    def test_error_interruption_does_not_refire_started(self):
        self.engine.on_state("OPS1", done=True, now=1)
        self.engine.on_state("OPS1", cleaning=True, now=2)
        notes = self.engine.on_state("OPS1", error="brush_stuck", now=3)
        self.assertEqual([n.event for n in notes], ["error"])
        # Robot recovers and cleans again in the same session: only the
        # error-cleared push, no duplicate started.
        notes = self.engine.on_state("OPS1", cleaning=True, now=4)
        self.assertEqual([n.event for n in notes], ["error_cleared"])

    def test_lifecycle_event_filter(self):
        engine = NotificationEngine(NotificationConfig(
            enabled=True, ntfy_topic="t",
            events=frozenset({"paused", "finished"})))
        engine.on_state("S1", done=True, now=0)
        self.assertEqual(engine.on_state("S1", cleaning=True, now=1), [])
        notes = engine.on_state("S1", paused=True, now=2)
        self.assertEqual([n.event for n in notes], ["paused"])
        self.assertEqual(engine.on_state("S1", cleaning=True, now=3), [])
        notes = engine.on_state("S1", done=True, docking=True, now=4)
        self.assertEqual([n.event for n in notes], ["finished"])


class DockedChargedTest(unittest.TestCase):
    def setUp(self):
        self.engine = NotificationEngine(CFG)
        self.engine.on_robots_snapshot(
            {"OPS1": {"name": "Kitchen", "connected": True}}, now=0)

    def test_finished_then_docked_then_charged(self):
        self.engine.on_state("OPS1", cleaning=True, charge=40, now=1)
        notes = self.engine.on_state(
            "OPS1", done=True, docking=True, charge=38, now=2)
        self.assertEqual([n.event for n in notes], ["finished"])
        notes = self.engine.on_state(
            "OPS1", done=True, docked=True, charging=True, charge=38, now=3)
        self.assertEqual([n.event for n in notes], ["docked"])
        self.assertEqual(titles(notes), ["Kitchen docked"])
        # Still docked: no repeat. Charging to 100: charged once.
        self.assertEqual(self.engine.on_state(
            "OPS1", docked=True, charging=True, charge=80, now=4), [])
        notes = self.engine.on_state(
            "OPS1", docked=True, charging=True, charge=100, now=5)
        self.assertEqual([n.event for n in notes], ["charged"])
        self.assertEqual(self.engine.on_state(
            "OPS1", docked=True, charging=True, charge=100, now=6), [])
        # 99 does not re-arm (no flap); dropping below 99 does.
        self.engine.on_state("OPS1", docked=True, charging=True, charge=99, now=7)
        self.assertEqual(self.engine.on_state(
            "OPS1", docked=True, charging=True, charge=100, now=8), [])
        self.engine.on_state("OPS1", cleaning=True, charge=90, now=9)
        notes = self.engine.on_state(
            "OPS1", done=True, docked=True, charging=True, charge=100, now=10)
        self.assertIn("charged", [n.event for n in notes])

    def test_baseline_docked_full_is_silent(self):
        self.assertEqual(self.engine.on_state(
            "OPS1", done=True, docked=True, charging=True, charge=100, now=1), [])
        self.assertEqual(self.engine.on_state(
            "OPS1", done=True, docked=True, charging=True, charge=100, now=2), [])
        # Undock and redock reports docked again.
        self.engine.on_state("OPS1", cleaning=True, charge=95, now=3)
        notes = self.engine.on_state(
            "OPS1", done=True, docked=True, charging=True, charge=95, now=4)
        self.assertIn("docked", [n.event for n in notes])


class PausedReminderTest(unittest.TestCase):
    def make_engine(self, **overrides):
        cfg = NotificationConfig(
            enabled=True, ntfy_topic="t",
            **{"paused_remind_seconds": 1800, **overrides})
        engine = NotificationEngine(cfg)
        engine.on_robots_snapshot(
            {"OPS1": {"name": "Kitchen", "connected": True}}, now=0)
        engine.on_state("OPS1", done=True, now=0)
        engine.on_state("OPS1", cleaning=True, now=10)
        engine.on_state("OPS1", paused=True, now=100)
        return engine

    def test_reminder_after_interval_and_repeats(self):
        engine = self.make_engine()
        self.assertEqual(engine.tick(now=100 + 1799), [])
        notes = engine.tick(now=100 + 1800)
        self.assertEqual([n.event for n in notes], ["paused_reminder"])
        self.assertEqual(titles(notes), ["Kitchen still paused"])
        self.assertIn("30 minutes", notes[0].message)
        self.assertEqual(engine.tick(now=100 + 1800 + 60), [])
        notes = engine.tick(now=100 + 3600)  # repeats every interval
        self.assertEqual([n.event for n in notes], ["paused_reminder"])
        self.assertIn("60 minutes", notes[0].message)

    def test_resume_resets_reminder(self):
        engine = self.make_engine()
        engine.on_state("OPS1", cleaning=True, now=1000)  # resumed
        self.assertEqual(engine.tick(now=1000 + 7200), [])
        engine.on_state("OPS1", paused=True, now=9000)
        self.assertEqual(engine.tick(now=9000 + 1799), [])
        notes = engine.tick(now=9000 + 1800)
        self.assertEqual([n.event for n in notes], ["paused_reminder"])

    def test_disabled_and_filtered(self):
        engine = self.make_engine(paused_remind_seconds=0)
        self.assertEqual(engine.tick(now=100 + 7200), [])
        engine = NotificationEngine(NotificationConfig(
            enabled=True, ntfy_topic="t", paused_remind_seconds=60,
            events=frozenset({"paused"})))
        engine.on_state("S1", cleaning=True, now=0)
        engine.on_state("S1", paused=True, now=10)
        self.assertEqual(engine.tick(now=10 + 3600), [])

    def test_repeat_uses_remind_seconds_when_set(self):
        engine = self.make_engine(remind_seconds=600)
        notes = engine.tick(now=100 + 1800)  # first at paused interval
        self.assertEqual([n.event for n in notes], ["paused_reminder"])
        notes = engine.tick(now=100 + 1800 + 600)  # repeat at remind interval
        self.assertEqual([n.event for n in notes], ["paused_reminder"])


class PayloadShapeTest(unittest.TestCase):
    def test_gen3(self):
        kwargs = gen3_state_kwargs({"eventId": "77", "data": {
            "state": 2, "action": 1, "error": None, "alert": "dustbin_full",
            "details": {"charge": 54, "isDocked": False, "isCharging": False}}})
        self.assertTrue(kwargs["cleaning"])
        self.assertEqual(kwargs["alert"], "dustbin_full")
        self.assertEqual(kwargs["charge"], 54)
        self.assertIsNone(gen3_state_kwargs({"eventId": "1", "data": {}}))

    def test_gen4(self):
        kwargs = gen4_state_kwargs({
            "state": "busy", "action": "cleaning",
            "errors": [{"code": "lw_hanging", "severity": "error"},
                       {"code": "dustbin_full", "severity": "warning"}],
            "details": {"charge": 40, "is_docked": False, "is_charging": False}})
        self.assertEqual(kwargs["error"], ["lw_hanging"])
        self.assertEqual(kwargs["alert"], ["dustbin_full"])
        self.assertTrue(kwargs["cleaning"])
        self.assertIsNone(gen4_state_kwargs({"nope": 1}))


class DeliverTest(unittest.TestCase):
    def test_click_url_deep_link(self):
        self.assertEqual(CFG.click_for("OPS 1"),
                         "https://vacuula.example.com/?robot=OPS%201")
        self.assertEqual(CFG.click_for(None), "https://vacuula.example.com")
        self.assertIsNone(NotificationConfig().click_for("OPS1"))

    def test_ntfy_and_webhook_payloads(self):
        received = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                received.append((self.path, dict(self.headers), body))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}"
        cfg = NotificationConfig(
            enabled=True, ntfy_url=base, ntfy_topic="test-topic",
            ntfy_token="sekret", webhook_url=f"{base}/hook",
            click_url="https://vacuula.example.com")
        deliver(cfg, Notification(
            "error", "Kitchen error", "Kitchen: Brush stuck",
            priority="high", tags="rotating_light",
            serial="OPS1", name="Kitchen"))
        server.shutdown()

        (ntfy_path, ntfy_headers, ntfy_body), (_hook_path, _, hook_body) = received
        self.assertEqual(ntfy_path, "/test-topic")
        self.assertEqual(ntfy_headers["Title"], "Kitchen error")
        self.assertEqual(ntfy_headers["Priority"], "high")
        self.assertEqual(ntfy_headers["Click"],
                         "https://vacuula.example.com/?robot=OPS1")
        self.assertEqual(ntfy_headers["Authorization"], "Bearer sekret")
        self.assertEqual(ntfy_body, b"Kitchen: Brush stuck")
        payload = json.loads(hook_body)
        self.assertEqual(payload["event"], "error")
        self.assertEqual(payload["serial"], "OPS1")
        self.assertEqual(payload["click"],
                         "https://vacuula.example.com/?robot=OPS1")


class HumanReadableMessagesTest(unittest.TestCase):
    """Robot codes render as the web app's English messages, not raw codes."""

    def setUp(self):
        self.engine = NotificationEngine(CFG)
        self.engine.on_robots_snapshot(
            {"OPS1": {"name": "Kitchen", "connected": True},
             "OPS2": {"name": "Upstairs", "connected": True}}, now=0)
        self.engine.on_state("OPS1", generation="gen3", now=1)
        self.engine.on_state("OPS2", generation="gen4", now=1)

    def test_gen4_code_maps_to_human_text_and_clears_with_same_text(self):
        notes = self.engine.on_state(
            "OPS2", generation="gen4", error=["lw_hanging"], now=2)
        self.assertEqual(
            notes[0].message,
            "Upstairs: Left wheel off the ground \u2014 put the robot on the floor")
        notes = self.engine.on_state("OPS2", generation="gen4", now=3)
        self.assertEqual(titles(notes), ["Upstairs error cleared"])
        self.assertIn("Left wheel off the ground", notes[0].message)

    def test_gen3_code_maps_to_human_text(self):
        notes = self.engine.on_state(
            "OPS1", generation="gen3", alert="dustbin_full", now=2)
        self.assertEqual(
            notes[0].message,
            "Kitchen: Empty dirt bin & filter and clean drop & wall sensors")

    def test_colliding_code_uses_generation_specific_text(self):
        # dustbin_full exists in both generations with different wording.
        notes = self.engine.on_state(
            "OPS2", generation="gen4", alert=["dustbin_full"], now=2)
        self.assertEqual(notes[0].message,
                         "Upstairs: Dust bin full \u2014 please empty it")

    def test_unknown_code_falls_back_to_humanized(self):
        notes = self.engine.on_state(
            "OPS2", generation="gen4", error=["flux_capacitor_jammed"], now=2)
        self.assertEqual(notes[0].message, "Upstairs: Flux capacitor jammed")

    def test_free_text_and_prefixed_codes(self):
        notes = self.engine.on_state(
            "OPS1", generation="gen3",
            error="Please clear my path and press start", now=2)
        self.assertEqual(
            notes[0].message,
            "Kitchen: Please clear my path and press start")
        notes = self.engine.on_state(
            "OPS2", generation="gen4", error=["neato.gen4.RW_HANGING"], now=2)
        self.assertEqual(
            notes[0].message,
            "Upstairs: Right wheel off the ground \u2014 put the robot on the floor")

    def test_seams_carry_generation(self):
        self.assertEqual(
            gen3_state_kwargs({"data": {"state": 1}})["generation"], "gen3")
        self.assertEqual(
            gen4_state_kwargs({"state": "idle"})["generation"], "gen4")


class CodeFilterTest(unittest.TestCase):
    """NOTIFICATION_IGNORE_CODES / NOTIFICATION_ONLY_CODES per-code filters."""

    def make_engine(self, **overrides):
        cfg = NotificationConfig(
            enabled=True, ntfy_topic="t", remind_seconds=3600, **overrides)
        engine = NotificationEngine(cfg)
        engine.on_robots_snapshot(
            {"OPS2": {"name": "Upstairs", "connected": True}}, now=0)
        engine.on_state("OPS2", generation="gen4", now=1)  # baseline
        return engine

    def test_ignored_code_no_push_no_cleared_no_reminder(self):
        engine = self.make_engine(ignore_codes=("lw_hanging", "rw_hanging"))
        self.assertEqual(engine.on_state(
            "OPS2", generation="gen4", error=["lw_hanging"], now=2), [])
        self.assertEqual(engine.tick(now=2 + 7200), [])  # no reminder
        self.assertEqual(engine.on_state(
            "OPS2", generation="gen4", now=8000), [])  # no cleared

    def test_non_ignored_still_pushes_and_list_is_filtered_per_code(self):
        engine = self.make_engine(ignore_codes=("*_hanging",))
        notes = engine.on_state(
            "OPS2", generation="gen4",
            error=["lw_hanging", "brush_stuck"], now=2)
        self.assertEqual(titles(notes), ["Upstairs error"])
        self.assertNotIn("wheel", notes[0].message)

    def test_ignored_to_real_and_real_to_ignored(self):
        engine = self.make_engine(ignore_codes=("lw_hanging",))
        self.assertEqual(engine.on_state(
            "OPS2", generation="gen4", error=["lw_hanging"], now=2), [])
        notes = engine.on_state(
            "OPS2", generation="gen4", error=["brush_stuck"], now=3)
        self.assertEqual(titles(notes), ["Upstairs error"])
        # Real error replaced by ignored noise: real one reports cleared.
        notes = engine.on_state(
            "OPS2", generation="gen4", error=["lw_hanging"], now=4)
        self.assertEqual(titles(notes), ["Upstairs error cleared"])
        self.assertEqual(engine.on_state(
            "OPS2", generation="gen4", now=5), [])

    def test_case_prefix_and_wildcard_matching(self):
        self.assertEqual(
            parse_code_patterns(" LW_Hanging , neato.gen4.rw_hanging,,"),
            ("lw_hanging", "rw_hanging"))
        engine = self.make_engine(
            ignore_codes=parse_code_patterns("neato.gen4.*_HANGING"))
        self.assertEqual(engine.on_state(
            "OPS2", generation="gen4", error=["RW_HANGING"], now=2), [])
        self.assertEqual(engine.on_state(
            "OPS2", generation="gen4",
            alert=[{"code": "lw_hanging"}], now=3), [])

    def test_only_codes_allowlist_and_ignore_wins(self):
        engine = self.make_engine(only_codes=("brush_stuck", "dustbin_*"))
        self.assertEqual(engine.on_state(
            "OPS2", generation="gen4", error=["lw_hanging"], now=2), [])
        notes = engine.on_state(
            "OPS2", generation="gen4", error=["brush_stuck"], now=3)
        self.assertEqual(titles(notes), ["Upstairs error"])
        engine = self.make_engine(
            only_codes=("*_hanging",), ignore_codes=("lw_hanging",))
        self.assertEqual(engine.on_state(
            "OPS2", generation="gen4", error=["lw_hanging"], now=2), [])
        notes = engine.on_state(
            "OPS2", generation="gen4", error=["rw_hanging"], now=3)
        self.assertEqual(titles(notes), ["Upstairs error"])


if __name__ == "__main__":
    unittest.main()
