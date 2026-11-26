import json
import tempfile
import unittest
from pathlib import Path
from urllib.request import Request, urlopen

from death_1c.config import AppConfig
from death_1c.monitor import SessionMonitor
from death_1c.rac_client import MockRacClient
from death_1c.web import WebDashboardServer


class MonitorAndWebTests(unittest.TestCase):
    def test_monitor_terminates_earlier_duplicates_and_writes_audit_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            audit_path = Path(tmpdir) / "audit.jsonl"
            cfg = AppConfig.from_dict(
                {
                    "demo": True,
                    "dry_run": False,
                    "audit_log_path": str(audit_path),
                }
            )
            client = MockRacClient()
            monitor = SessionMonitor(cfg, client)

            # Cycle 1: 3 earlier duplicates exist (2 for Иванов, 1 for Петрова)
            report = monitor.run_once()
            self.assertEqual(report.sessions_total, 10)
            self.assertEqual(len(report.duplicate_groups), 2)
            self.assertEqual(len(report.actions), 3)
            self.assertTrue(all(a.executed for a in report.actions))

            # Verify newest sessions remain, earlier ones are gone, and system sessions are untouched
            remaining = client.list_sessions(client.clusters[0].cluster)
            remaining_ids = {s.session for s in remaining}
            self.assertIn("11111111-0001-4000-8000-000000000003", remaining_ids)  # Иванов newest
            self.assertNotIn("11111111-0001-4000-8000-000000000001", remaining_ids)
            self.assertNotIn("11111111-0001-4000-8000-000000000002", remaining_ids)
            self.assertIn("22222222-0002-4000-8000-000000000002", remaining_ids)  # Петрова newest
            self.assertNotIn("22222222-0002-4000-8000-000000000001", remaining_ids)
            self.assertIn("44444444-0004-4000-8000-000000000001", remaining_ids)  # BackgroundJob
            self.assertIn("44444444-0004-4000-8000-000000000002", remaining_ids)  # Designer
            self.assertIn("55555555-0005-4000-8000-000000000001", remaining_ids)  # COMConnection

            # Cycle 2: no duplicates left
            report2 = monitor.run_once()
            self.assertEqual(len(report2.duplicate_groups), 0)
            self.assertEqual(len(report2.actions), 0)

            # Audit log contains 3 JSON lines
            lines = audit_path.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 3)
            parsed = [json.loads(line) for line in lines]
            self.assertTrue(all(item["executed"] is True for item in parsed))

    def test_dry_run_does_not_terminate_sessions(self) -> None:
        cfg = AppConfig.from_dict({"demo": True, "dry_run": True, "audit_log_path": ""})
        client = MockRacClient()
        monitor = SessionMonitor(cfg, client)
        report = monitor.run_once()
        self.assertEqual(len(report.actions), 3)
        self.assertTrue(all(a.action == "dry_run" and not a.executed for a in report.actions))
        self.assertEqual(len(client.terminated_history), 0)
        self.assertEqual(len(client.list_sessions(client.clusters[0].cluster)), 10)

    def test_web_dashboard_endpoints(self) -> None:
        cfg = AppConfig.from_dict({"demo": True, "dry_run": False, "audit_log_path": ""})
        client = MockRacClient()
        monitor = SessionMonitor(cfg, client)
        monitor.run_once()

        server = WebDashboardServer(monitor, host="127.0.0.1", port=0)
        port = server.start()
        try:
            with urlopen(f"http://127.0.0.1:{port}/") as resp:
                html = resp.read().decode("utf-8")
                self.assertEqual(resp.status, 200)
                self.assertIn("Death-1C", html)

            with urlopen(f"http://127.0.0.1:{port}/api/status") as resp:
                status = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(status["stats"]["terminated"], 3)

            # Spawn a duplicate via API and trigger scan
            req = Request(
                f"http://127.0.0.1:{port}/api/demo/spawn-duplicate",
                data=b'{"zombie": false}',
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(req) as resp:
                self.assertEqual(resp.status, 200)

            scan_req = Request(f"http://127.0.0.1:{port}/api/scan", data=b"{}", method="POST")
            with urlopen(scan_req) as resp:
                scan_res = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(len(scan_res["report"]["actions"]), 1)
                self.assertEqual(scan_res["report"]["actions"][0]["terminated_session"]["user_name"], "Сидоров К.В.")
        finally:
            server.stop()


if __name__ == "__main__":
    unittest.main()
