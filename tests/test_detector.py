import unittest
from datetime import datetime, timedelta

from death_1c.config import AppConfig
from death_1c.detector import DuplicateDetector
from death_1c.models import ClusterInfo, InfobaseInfo, SessionInfo


def make_session(
    uid: str,
    sid: int,
    user: str,
    started_at: datetime,
    app_id: str = "1CV8C",
    ib: str = "ib-1",
    host: str = "WS-1",
    hibernate: bool = False,
    duration_current_dbms: int = 0,
) -> SessionInfo:
    return SessionInfo(
        session=uid,
        session_id=sid,
        infobase=ib,
        user_name=user,
        app_id=app_id,
        started_at=started_at,
        host=host,
        hibernate=hibernate,
        duration_current_dbms=duration_current_dbms,
    )


class DuplicateDetectorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 11, 26, 15, 0, 0)
        self.cluster = ClusterInfo(cluster="cl-1", name="Main")
        self.ibs = [
            InfobaseInfo(infobase="ib-1", name="ERP"),
            InfobaseInfo(infobase="ib-2", name="BUH"),
        ]

    def test_terminates_all_earlier_sessions_and_keeps_newest(self) -> None:
        cfg = AppConfig.from_dict({"dry_run": False})
        detector = DuplicateDetector(cfg)
        sessions = [
            make_session("s-mid", 20, "Иванов", self.now - timedelta(hours=2)),
            make_session("s-old", 10, "Иванов", self.now - timedelta(hours=5)),
            make_session("s-new", 30, "Иванов", self.now - timedelta(minutes=3)),
        ]
        elig, groups, actions, zombies = detector.analyze_cluster(
            self.cluster, self.ibs, sessions, now=self.now
        )
        self.assertEqual(elig, 3)
        self.assertEqual(len(groups), 1)
        self.assertEqual([s.session for s in groups[0].keep], ["s-new"])
        self.assertEqual([a.session.session for a in actions], ["s-old", "s-mid"])
        self.assertTrue(all(a.action == "terminate" for a in actions))
        self.assertEqual(zombies, [])

    def test_ignores_system_apps_and_empty_users(self) -> None:
        cfg = AppConfig.from_dict({})
        detector = DuplicateDetector(cfg)
        sessions = [
            make_session("bg-1", 1, "Иванов", self.now - timedelta(hours=1), app_id="BackgroundJob"),
            make_session("bg-2", 2, "Иванов", self.now - timedelta(minutes=5), app_id="BackgroundJob"),
            make_session("des-1", 3, "Иванов", self.now - timedelta(hours=3), app_id="Designer"),
            make_session("com-1", 4, "Exchange", self.now - timedelta(hours=2), app_id="COMConnection"),
            make_session("com-2", 5, "Exchange", self.now - timedelta(minutes=2), app_id="COMConnection"),
            make_session("empty-1", 6, "", self.now - timedelta(hours=1)),
            make_session("empty-2", 7, "", self.now - timedelta(minutes=1)),
            make_session("def-1", 8, "DefUser", self.now - timedelta(hours=1)),
            make_session("def-2", 9, "DefUser", self.now - timedelta(minutes=1)),
            make_session("cli-1", 10, "Иванов", self.now - timedelta(minutes=1), app_id="1CV8C"),
        ]
        elig, groups, actions, _ = detector.analyze_cluster(
            self.cluster, self.ibs, sessions, now=self.now
        )
        self.assertEqual(elig, 1)
        self.assertEqual(groups, [])
        self.assertEqual(actions, [])

    def test_per_user_limits_and_different_infobases_not_mixed(self) -> None:
        cfg = AppConfig.from_dict({"user_limits": {"ГлавБух": 2}})
        detector = DuplicateDetector(cfg)
        sessions = [
            # ГлавБух has 3 sessions in ib-1 -> keep 2 newest, terminate 1 oldest
            make_session("gb-1", 1, "ГлавБух", self.now - timedelta(hours=4), ib="ib-1"),
            make_session("gb-2", 2, "ГлавБух", self.now - timedelta(hours=2), ib="ib-1"),
            make_session("gb-3", 3, "ГлавБух", self.now - timedelta(minutes=5), ib="ib-1"),
            # Петров has 1 session in ib-1 and 1 in ib-2 -> NOT duplicates across different IBs
            make_session("p-1", 4, "Петров", self.now - timedelta(hours=3), ib="ib-1"),
            make_session("p-2", 5, "Петров", self.now - timedelta(minutes=10), ib="ib-2"),
        ]
        _, groups, actions, _ = detector.analyze_cluster(
            self.cluster, self.ibs, sessions, now=self.now
        )
        self.assertEqual(len(groups), 1)
        self.assertEqual([a.session.session for a in actions], ["gb-1"])

    def test_safety_guards_hibernated_dbms_and_min_age(self) -> None:
        cfg = AppConfig.from_dict(
            {
                "only_hibernated": True,
                "protect_active_dbms": True,
                "min_newest_age_sec": 10,
            }
        )
        detector = DuplicateDetector(cfg)
        sessions = [
            make_session("old-act", 1, "А", self.now - timedelta(hours=1), hibernate=False),
            make_session("new-act", 2, "А", self.now - timedelta(seconds=20)),
            make_session("old-hib", 3, "Б", self.now - timedelta(hours=1), hibernate=True),
            make_session("too-new", 4, "Б", self.now - timedelta(seconds=3)),
        ]
        _, _, actions, _ = detector.analyze_cluster(
            self.cluster, self.ibs, sessions, now=self.now
        )
        self.assertEqual(len(actions), 2)
        self.assertTrue(all(a.action == "skipped" for a in actions))

        # Wait until newest is old enough -> old-hib is now eligible for termination
        later = self.now + timedelta(seconds=15)
        _, _, actions_later, _ = detector.analyze_cluster(
            self.cluster, self.ibs, sessions, now=later
        )
        by_id = {a.session.session: a for a in actions_later}
        self.assertEqual(by_id["old-act"].action, "skipped")
        self.assertEqual(by_id["old-hib"].action, "terminate")

    def test_zombie_detection_across_cycles(self) -> None:
        cfg = AppConfig.from_dict({"zombie_after_sec": 30})
        detector = DuplicateDetector(cfg)
        s_old = make_session("z-old", 1, "Иванов", self.now - timedelta(hours=2))
        s_new = make_session("z-new", 2, "Иванов", self.now - timedelta(minutes=1))

        _, _, actions1, zombies1 = detector.analyze_cluster(
            self.cluster, self.ibs, [s_old, s_new], now=self.now
        )
        self.assertEqual(len(actions1), 1)
        self.assertEqual(zombies1, [])
        detector.mark_terminate_attempted("z-old", self.now)

        # Still present after 45 seconds -> flagged as zombie
        _, _, _, zombies2 = detector.analyze_cluster(
            self.cluster,
            self.ibs,
            [s_old, s_new],
            now=self.now + timedelta(seconds=45),
        )
        self.assertEqual([z.session for z in zombies2], ["z-old"])


if __name__ == "__main__":
    unittest.main()
