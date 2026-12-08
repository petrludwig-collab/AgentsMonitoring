"""Read-only stale bridge configuration detection (issue #10)."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agentsmon import bridges, config, dashboard, detect, keepalive, probe, status


class ConfigRestartNeeded(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.a = self.root / "a.json"
        self.b = self.root / "b.json"
        self.a.write_text("SECRET-FIXTURE")
        self.b.write_text("SECRET-FIXTURE")
        os.utime(self.a, (950, 950))
        os.utime(self.b, (700, 700))
        self.spec_a = {"name":"A", "bridge_config":str(self.a), "restart":"fixture"}
        self.spec_b = {"name":"B", "bridge_config":str(self.b)}
        self.cfg = {"daemons":[self.spec_a, self.spec_b],
                    "services":[{"name":"Telegram Bridge","kind":"bridges"}]}
        self.running = [(123, {"config":str(self.a)}), (456, {"config":str(self.b)})]
        for mock in (patch.object(bridges, "processes", return_value=self.running),
                     patch("time.time", return_value=1000)):
            mock.start()
            self.addCleanup(mock.stop)
        age_patch = patch.object(detect, "_proc_age", return_value=100)
        self.age = age_patch.start()
        self.addCleanup(age_patch.stop)

    def test_issue10_shared_card_names_only_stale_bridge_without_changing_liveness(self):
        up, detail = bridges.health(self.cfg)
        self.assertTrue(up)
        self.assertEqual(detail, "2/2 bridges running; config changed — restart needed: A")
        self.assertNotIn("SECRET-FIXTURE", detail)
        self.assertNotIn(str(self.a), detail)

    def test_issue10_health_warning_clears_after_restart(self):
        self.assertIn("restart needed", bridges.health(self.cfg)[1])
        self.age.return_value = 10
        self.assertEqual(bridges.health(self.cfg), (True, "2/2 bridges running"))

    def test_issue10_only_enabled_running_bridges_are_checked(self):
        self.spec_a["enabled"] = False
        self.assertEqual(bridges.health(self.cfg), (True,"1/1 bridges running"))
        self.age.assert_called_once_with(456)
        self.spec_a["enabled"] = True
        self.running.pop(0)
        self.assertEqual(bridges.health(self.cfg), (False,"1/2 bridges running; down: A"))

    def test_issue10_missing_or_unknown_metadata_does_not_invent_stale_status(self):
        self.age.return_value = None
        self.assertNotIn("restart needed", bridges.health(self.cfg)[1])
        self.a.unlink()
        self.age.return_value = 100
        self.assertNotIn("restart needed", bridges.health(self.cfg)[1])

    def test_issue10_does_not_read_config_content(self):
        with patch.object(Path, "read_text", side_effect=AssertionError("secret read")), \
             patch.object(Path, "read_bytes", side_effect=AssertionError("secret read")), \
             patch("builtins.open", side_effect=AssertionError("secret read")):
            self.assertIn("restart needed: A", bridges.health(self.cfg)[1])

    def test_issue10_unknown_age_and_future_mtime_are_not_false_alarms(self):
        self.age.return_value = -1
        self.assertNotIn("restart needed", bridges.health(self.cfg)[1])
        self.age.return_value = 100
        os.utime(self.a, (1100,1100))
        self.assertNotIn("restart needed", bridges.health(self.cfg)[1])

    def test_issue10_subsecond_start_ambiguity_is_conservative(self):
        os.utime(self.a, (900.5,900.5))
        self.assertNotIn("restart needed", bridges.health(self.cfg)[1])
        os.utime(self.a, (902,902))
        self.assertIn("restart needed: A", bridges.health(self.cfg)[1])

    def test_issue10_daemon_status_and_cli_expose_advisory(self):
        rows = detect.daemon_status(self.cfg["daemons"])
        self.assertEqual([r["up"] for r in rows], [True,True])
        self.assertEqual([r.get("restart_needed") for r in rows], [True,False])
        with patch.object(detect, "configured_agents", return_value=[]), \
             patch.object(status, "_dashboard_lines", return_value=[]):
            rendered = status.render(self.cfg)
        self.assertIn("config changed — restart needed", rendered)
        self.assertEqual(rendered.count("restart needed"), 1)

    def test_issue10_probe_and_dashboard_display_detail_without_outage(self):
        with patch.object(probe.db, "record") as record:
            probe.probe_once(self.cfg)
        args = record.call_args.args
        self.assertEqual(args[:3], ("Telegram Bridge", True, None))
        self.assertIn("restart needed: A",args[3])
        cur={"detail":args[3],"up":True,"latency":None,"ts":1000}
        with patch.object(dashboard.db,"last",return_value=cur), \
             patch.object(dashboard.db,"sla",return_value=(100.0,1)), \
             patch.object(dashboard.db,"avg_latency",return_value=None), \
             patch.object(dashboard.db,"uptime_seconds",return_value=100), \
             patch.object(dashboard.db,"timeline",return_value=[]), \
             patch.object(dashboard,"_service_rows",return_value=[]):
            card=dashboard._service_state(self.cfg)[0]
        self.assertEqual(card["state"], "operational")
        self.assertTrue(card["show_detail"])
        self.assertIn("restart needed: A",card["detail"])
        self.assertIn('class="svc-detail',dashboard.PAGE)
        self.assertIn('detail.textContent=s.show_detail',dashboard.PAGE)

    def test_issue10_advisory_does_not_restart_healthy_bridge(self):
        with patch.object(config,"state_dir",return_value=self.root), \
             patch.object(keepalive.detect,"discover_agents",return_value=[]), \
             patch.object(keepalive.detect,"tmux_sessions",return_value=[]), \
             patch.object(keepalive.detect,"_proc_table",return_value=({},{})), \
             patch.object(keepalive,"_log"), patch("agentsmon.managed.action") as action:
            self.assertEqual(keepalive.tick(self.cfg),0)
            action.assert_not_called()
