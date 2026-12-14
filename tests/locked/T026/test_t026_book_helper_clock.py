"""Locked tests for T026: the reminder tests' booking helper must not depend on the time of day."""
import os
import pathlib
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

ROOT = pathlib.Path(__file__).resolve().parents[3]
os.environ["CLINIC_NO_AUTOAPP"] = "1"
os.environ["CLINIC_NO_SCHEDULER"] = "1"
os.environ["CLINIC_LOG_DIR"] = str(ROOT / "logs" / "tests")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import test_reminders as tr  # noqa: E402
from conftest import FakeLLM  # noqa: E402

from assistant.api.app import create_app  # noqa: E402


class TestBookHelper(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        app = create_app(db_path=pathlib.Path(self.tmp.name) / "b.db", llm=FakeLLM())
        self.store = app.state.store
        self.real_now = tr.now_riyadh
        with self.store.db() as c:
            doc = c.execute("SELECT id FROM doctors WHERE specialty='dentistry' LIMIT 1").fetchone()[0]
            self.taken = c.execute("SELECT start FROM slots WHERE doctor_id=? ORDER BY start DESC LIMIT 1",
                                   (doc,)).fetchone()[0]
        self.doc = doc

    def tearDown(self):
        tr.now_riyadh = self.real_now
        self.tmp.cleanup()

    def test_clash_with_a_demo_slot_is_avoided(self):
        start = datetime.strptime(self.taken, "%Y-%m-%d %H:%M")
        tr.now_riyadh = lambda: start - timedelta(hours=50)      # "now" is exactly 50 h before a demo slot
        aid, sid = tr.book(self.store, 2, 50)                      # used to raise IntegrityError
        with self.store.db() as c:
            got = c.execute("SELECT start, doctor_id, booked FROM slots WHERE id=?", (sid,)).fetchone()
            appt = c.execute("SELECT slot_id, status FROM appointments WHERE id=?", (aid,)).fetchone()
        self.assertNotEqual(got[0], self.taken)
        new = datetime.strptime(got[0], "%Y-%m-%d %H:%M")
        self.assertTrue(timedelta(0) < new - start <= timedelta(minutes=5), got[0])
        self.assertEqual((got[1], got[2]), (self.doc, 1))
        self.assertEqual((appt[0], appt[1]), (sid, "booked"))

    def test_no_clash_keeps_the_exact_time(self):
        fixed = datetime(2031, 3, 4, 13, 17)
        tr.now_riyadh = lambda: fixed
        _, sid = tr.book(self.store, 2, 30)
        with self.store.db() as c:
            got = c.execute("SELECT start FROM slots WHERE id=?", (sid,)).fetchone()[0]
        self.assertEqual(got, (fixed + timedelta(hours=30)).strftime("%Y-%m-%d %H:%M"))

    def test_two_bookings_same_time(self):
        fixed = datetime(2031, 3, 4, 13, 17)
        tr.now_riyadh = lambda: fixed
        _, s1 = tr.book(self.store, 2, 30)
        _, s2 = tr.book(self.store, 2, 30)
        self.assertNotEqual(s1, s2)


if __name__ == "__main__":
    unittest.main()
