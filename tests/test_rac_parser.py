import unittest
from datetime import datetime

from death_1c.rac_client import RacClient, RacParser


SAMPLE_CLUSTER_OUT = """
cluster                       : 2dbd2cce-fddc-11e8-a982-2c4d544cf050
host                          : srv-1c-01
port                          : 1541
name                          : "Локальный кластер"
expiration-timeout            : 0
"""

SAMPLE_IB_OUT = """
infobase : e9a18f23-3b12-4c8d-90ab-123456789001
name     : ERP_Prod
descr    : "Основная база: ERP"

infobase : e9a18f23-3b12-4c8d-90ab-123456789002
name     : Buh_Corp
descr    :
"""

SAMPLE_SESSIONS_OUT = (
    "session                          : fdb852aa-9488-11e7-ca95-d017c292ea7a\r\n"
    "session-id                       : 8\r\n"
    "infobase                         : e9a18f23-3b12-4c8d-90ab-123456789001\r\n"
    "connection                       : fd6ae31c-9488-11e7-ca95-d017c292ea7a\r\n"
    "process                          : 27a09dbe-3658-11e7-9089-d017c292ea7a\r\n"
    "user-name                        : \"Иванов И.И.\"\r\n"
    "host                             : WS-IVANOV\r\n"
    "app-id                           : 1CV8C\r\n"
    "locale                           : ru_RU\r\n"
    "started-at                       : 2026-11-26T09:15:00\r\n"
    "last-active-at                   : 2026-11-26T14:23:05\r\n"
    "hibernate                        : yes\r\n"
    "blocked-by-dbms                  : 3\r\n"
    "blocked-by-ls                    : 0\r\n"
    "duration-current                 : 12\r\n"
    "duration-current-dbms            : 10\r\n"
    "memory-current                   : 125000000\r\n"
    "db-proc-info                     : \"pid:14258 state:active\"\r\n"
    "client-ip                        : 10.10.2.15\r\n"
    "\r\n"
    "session                          : aaaaaaaa-1111-2222-3333-444444444444\r\n"
    "session-id                       : 9\r\n"
    "infobase                         : e9a18f23-3b12-4c8d-90ab-123456789001\r\n"
    "user-name                        :\r\n"
    "host                             :\r\n"
    "app-id                           : BackgroundJob\r\n"
    "started-at                       : 2026-11-26T10:00:00\r\n"
    "last-active-at                   :\r\n"
    "hibernate                        : no\r\n"
)


class RacParserTests(unittest.TestCase):
    def test_parse_clusters(self) -> None:
        clusters = RacParser.parse_clusters(SAMPLE_CLUSTER_OUT)
        self.assertEqual(len(clusters), 1)
        self.assertEqual(clusters[0].cluster, "2dbd2cce-fddc-11e8-a982-2c4d544cf050")
        self.assertEqual(clusters[0].name, "Локальный кластер")
        self.assertEqual(clusters[0].port, 1541)

    def test_parse_infobases(self) -> None:
        ibs = RacParser.parse_infobases(SAMPLE_IB_OUT)
        self.assertEqual(len(ibs), 2)
        self.assertEqual(ibs[0].name, "ERP_Prod")
        self.assertEqual(ibs[0].descr, "Основная база: ERP")
        self.assertEqual(ibs[1].descr, "")

    def test_parse_sessions_with_crlf_quotes_and_colons(self) -> None:
        sessions = RacParser.parse_sessions(SAMPLE_SESSIONS_OUT)
        self.assertEqual(len(sessions), 2)

        s0 = sessions[0]
        self.assertEqual(s0.session_id, 8)
        self.assertEqual(s0.user_name, "Иванов И.И.")
        self.assertEqual(s0.app_id, "1CV8C")
        self.assertEqual(s0.started_at, datetime(2026, 11, 26, 9, 15, 0))
        self.assertEqual(s0.last_active_at, datetime(2026, 11, 26, 14, 23, 5))
        self.assertTrue(s0.hibernate)
        self.assertEqual(s0.blocked_by_dbms, 3)
        self.assertEqual(s0.duration_current_dbms, 10)
        self.assertEqual(s0.db_proc_info, "pid:14258 state:active")
        self.assertEqual(s0.client_ip, "10.10.2.15")

        s1 = sessions[1]
        self.assertEqual(s1.user_name, "")
        self.assertIsNone(s1.last_active_at)
        self.assertFalse(s1.hibernate)

    def test_decode_output_utf8_cp866_and_cp1251(self) -> None:
        sample = (
            "Ошибка соединения с сервером localhost:1545. "
            "Подключение не установлено, т.к. конечный компьютер отверг запрос на подключение"
        )
        self.assertEqual(RacClient._decode_output(sample.encode("utf-8")), sample)
        self.assertEqual(RacClient._decode_output(sample.encode("cp866")), sample)
        self.assertEqual(RacClient._decode_output(sample.encode("cp1251")), sample)


if __name__ == "__main__":
    unittest.main()
