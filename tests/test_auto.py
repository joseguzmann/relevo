import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from relevo import auto
from relevo.store import Store

NOW = datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc)  # 10:00 in Quito


class Cfg:
    def __init__(self, folder):
        self.token = str(Path(folder) / "gmail-send.json")
        Path(self.token).write_text("{}")


class AutoTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = Store(f"{self.dir}/r.db")
        self.cv = Path(self.dir) / "cv.pdf"
        self.cv.write_bytes(b"%PDF")
        self.sent = []

    def add(self, job_id, to="hr@acme.io", body="Hi, I build LLM systems.", posted=NOW - timedelta(days=2),
            warning=None, status="ready"):
        data = {"job": {"id": job_id, "company": "Acme", "title": "AI Engineer", "posted_at": posted.isoformat()},
                "email": {"to": to, "subject": "AI Engineer - Jose", "body": body, "cv": str(self.cv)}}
        if warning:
            data["warning"] = warning
        return self.store.add(job_id, "email", status, data)

    def fake_send(self, cfg, store, item_id):
        self.sent.append(item_id)
        store.finish(item_id, "sent", "email sent")

    def test_clean_email_goes_to_queue(self):
        self.add(1)
        review, queue = auto.classify(self.store, NOW)
        self.assertEqual(([], 1), (review, len(queue)))

    def test_country_doubt_still_goes(self):
        self.add(1, warning={"discard": False, "text": "No dice desde qué países"})
        self.assertEqual(1, len(auto.classify(self.store, NOW)[1]))

    def test_review_reasons(self):
        self.add(1, warning={"discard": True, "text": "Solo India"})
        self.add(2, posted=NOW - timedelta(days=40), to="a@b.io")
        self.add(3, body="To: talent@squadup.la\nHi", to="c@d.io")
        self.add(4, to="not-an-email")
        review, queue = auto.classify(self.store, NOW)
        self.assertEqual([], queue)
        self.assertEqual(4, len(review))

    def test_spanish_todo_is_fine(self):
        self.add(1, body="Mi trabajo ha sido sobre todo en IA.")
        self.assertEqual(1, len(auto.classify(self.store, NOW)[1]))

    def test_two_open_to_same_address_both_go(self):
        self.add(1)
        self.add(2)
        self.assertEqual(2, len(auto.classify(self.store, NOW)[1]))

    def test_approved_skips_soft_checks_not_hard_ones(self):
        a = self.add(1, warning={"discard": True, "text": "Solo India"}, posted=NOW - timedelta(days=60))
        b = self.add(2, to="broken")
        for i in (a, b):
            it = self.store.get(i)
            self.store.save_data(i, {**it["data"], "approved": True})
        review, queue = auto.classify(self.store, NOW)
        self.assertEqual([a], [i["id"] for i in queue])
        self.assertEqual([b], [i["id"] for i in review])

    def test_placeholder_blocks_even_when_approved(self):
        a = self.add(1, body="Current CTC: [to confirm]")
        it = self.store.get(a)
        self.store.save_data(a, {**it["data"], "approved": True})
        review, queue = auto.classify(self.store, NOW)
        self.assertEqual([], queue)
        self.assertTrue(review[0]["why"][0].startswith(auto.STOP))

    def test_old_reply_address_can_be_written_again(self):
        a = self.add(1)
        self.store.finish(a, "sent", "email sent")
        self.store.db.execute("update items set updated_at=? where id=?", ((NOW - timedelta(days=20)).isoformat(), a))
        self.add(2)
        self.assertEqual(1, len(auto.classify(self.store, NOW)[1]))

    def test_off_by_default_and_daytime_only(self):
        cfg = Cfg(self.dir)
        self.add(1)
        self.assertIsNone(auto.tick(cfg, self.store, self.fake_send, now=NOW))
        auto.set_on(self.store, True)
        night = datetime(2026, 12, 23, 4, 0, tzinfo=timezone.utc)  # 23:00 in Quito
        self.assertIsNone(auto.tick(cfg, self.store, self.fake_send, now=night))
        self.assertIsNotNone(auto.tick(cfg, self.store, self.fake_send, now=NOW))

    def test_pace_and_cap(self):
        cfg = Cfg(self.dir)
        auto.set_on(self.store, True)
        for n in range(3):
            self.add(n + 1, to=f"x{n}@acme.io")
        self.assertIsNotNone(auto.tick(cfg, self.store, self.fake_send, now=NOW))
        self.assertIsNone(auto.tick(cfg, self.store, self.fake_send, now=NOW + timedelta(minutes=5)))
        self.assertIsNotNone(auto.tick(cfg, self.store, self.fake_send, now=NOW + timedelta(minutes=21)))
        old = auto.DAILY_CAP
        auto.DAILY_CAP = 2
        try:
            self.assertIsNone(auto.tick(cfg, self.store, self.fake_send, now=NOW + timedelta(minutes=60)))
        finally:
            auto.DAILY_CAP = old

    def test_already_written_address_waits(self):
        a = self.add(1)
        self.store.finish(a, "sent", "email sent")
        self.add(2)
        review, queue = auto.classify(self.store, NOW)
        self.assertEqual([], queue)
        self.assertIn("Ya le escribimos", review[0]["why"][0])


if __name__ == "__main__":
    unittest.main()
