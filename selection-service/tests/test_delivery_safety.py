"""Regression cases for blocked sagas, migration and reviewer notifications."""

import json
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import psycopg

from cfp import DomainError, now
from delivery import EVENT, _envelope, import_demo_database, replay_dead_letter
from delivery.contracts import ASSIGNED, CONFIRMED, DECLINED, RELEASED
from tests.test_delivery import (
    COORD,
    REVIEWER,
    SPEAKER,
    TALK,
    DeliveryCase,
    confirmed_proposal,
    future,
)


class RecoveryTests(DeliveryCase):
    def test_quarantine_blocks_only_one_chain_and_replays_original_id(self) -> None:
        pid, _ = confirmed_proposal(self.app)
        self.app.decline(SPEAKER, pid)
        original = self.by_kind(CONFIRMED)
        with self.s.atomic():
            self.s.db.execute(
                "UPDATE outbox SET payload=(payload::jsonb-'language')::text WHERE id=%s",
                (original["id"],),
            )
        other = self.app.open_round(COORD, "other", future(), ["quality"], 1, 2)["id"]
        independent = self.app.create(SPEAKER, other, TALK)["id"]
        self.worker.run_once()
        self.assertTrue(self.by_kind(CONFIRMED)["dead_lettered_at"])
        self.assertTrue(
            self.s.one(
                "SELECT delivered_at FROM outbox WHERE payload::jsonb->>'proposal_id'=%s",
                (independent,),
            )[0]
        )
        self.assertIsNone(self.by_kind(DECLINED)["published_at"])
        self.assertIsNone(self.s.get("SELECT 1 FROM program_slot_releases"))
        self.assertIsNone(self.s.get("SELECT 1 FROM organizer_notifications"))
        self.assertEqual(self.scalar("SELECT count(*) FROM processed_events"), 0)
        self.assertEqual(self.app.saga(pid)["state"], "releasing_slot")
        self.assertEqual(self.s.one("SELECT proposal_id FROM accepted_slots")[0], pid)
        self.stop()
        self.start()
        self.assertFalse(self.worker.run_once())
        self.assertEqual(
            replay_dead_letter(self.app, original["id"]),
            {"event_id": original["id"], "status": "queued"},
        )
        self.assertEqual(
            _envelope(self.s, self.by_kind(CONFIRMED)), _envelope(self.s, original)
        )
        self.worker.run_once()
        self.assertFalse(self.worker.run_once())
        self.assertEqual(self.app.saga(pid)["state"], "compensated")
        self.assertEqual(self.scalar("SELECT status FROM program_talks"), "released")
        self.assertEqual(self.scalar("SELECT language FROM program_talks"), "ru")
        self.assertEqual(self.scalar("SELECT count(*) FROM processed_events"), 5)
        self.assertEqual(
            self.s.one("SELECT count(*) FROM organizer_notifications")[0], 1
        )
        self.assertEqual(self.s.one("SELECT count(*) FROM dead_letters")[0], 1)
        self.assertIsNone(self.s.get("SELECT 1 FROM delivery_sources"))
        self.assertIsNone(self.s.get("SELECT 1 FROM accepted_slots"))
        for eid, code in ((original["id"], 409), (str(uuid4()), 404)):
            with self.assertRaises(DomainError) as error:
                replay_dead_letter(self.app, eid)
            self.assertEqual(error.exception.status, code)

    def test_lost_payload_is_rebuilt_from_approved_journal_version(self) -> None:
        pid, _ = confirmed_proposal(self.app)
        self.app.decline(SPEAKER, pid)
        self.s.db.execute("UPDATE outbox SET payload='{' WHERE kind=%s", (CONFIRMED,))
        self.s.db.execute("DELETE FROM delivery_sources WHERE kind=%s", (CONFIRMED,))
        self.stop()
        self.start()
        self.worker.run_once()
        row = self.by_kind(CONFIRMED)
        self.assertTrue(row["dead_lettered_at"])
        self.assertIsNone(self.by_kind(DECLINED)["published_at"])
        self.s.db.execute("UPDATE versions SET approval='rejected'")
        with self.assertRaises(DomainError) as error:
            replay_dead_letter(self.app, row["id"])
        self.assertEqual(error.exception.status, 409)
        self.s.db.execute("UPDATE versions SET approval='approved'")
        replay_dead_letter(self.app, row["id"])
        self.worker.run_once()
        self.assertEqual(self.app.saga(pid)["state"], "compensated")
        self.assertEqual(self.scalar("SELECT title FROM program_talks"), TALK["title"])

    def test_legacy_replay_cannot_reopen_released_slot(self) -> None:
        pid, _ = confirmed_proposal(self.app)
        self.app.decline(SPEAKER, pid)
        self.worker.run_once()
        self.assertEqual(self.app.saga(pid)["state"], "compensated")
        self.s.db.execute(
            "UPDATE outbox SET delivered_at=NULL,dead_lettered_at=%s WHERE kind=%s",
            (now(), CONFIRMED),
        )
        with self.assertRaises(DomainError) as error:
            replay_dead_letter(self.app, self.by_kind(CONFIRMED)["id"])
        self.assertEqual(error.exception.status, 409)
        self.assertFalse(self.worker.run_once())
        self.assertEqual(self.scalar("SELECT status FROM program_talks"), "released")

    def test_demo_decline_cannot_invent_slot_or_crm_record(self) -> None:
        pid, _ = confirmed_proposal(self.app)
        self.app.decline(SPEAKER, pid)
        event = _envelope(self.s, self.by_kind(DECLINED))
        for target in ("crm", "program"):
            with self.assertRaises(psycopg.IntegrityError):
                self.demo.consume(target, event)
        self.assertEqual(self.scalar("SELECT count(*) FROM processed_events"), 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM program_talks"), 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM crm_participations"), 0)

    def test_pre_adapter_confirmed_slot_is_restored_once_on_restart(self) -> None:
        pid, _ = confirmed_proposal(self.app)
        self.app.decline(SPEAKER, pid)
        original = {"proposal_id": pid, "edition_id": "edition"}
        self.s.db.execute(
            "UPDATE outbox SET delivered_at=%s,payload=%s WHERE kind=%s",
            (now(), json.dumps(original), CONFIRMED),
        )
        self.stop()
        self.start()
        self.assertEqual(self.scalar("SELECT status FROM program_talks"), "confirmed")
        self.worker.run_once()
        self.assertTrue(self.by_kind(RELEASED)["delivered_at"])
        self.stop()
        self.start()
        self.assertEqual(self.scalar("SELECT status FROM program_talks"), "released")
        self.assertEqual(self.scalar("SELECT count(*) FROM processed_events"), 5)


class AssignmentDeliveryTests(DeliveryCase):
    def proposal(self) -> str:
        rid = self.app.open_round(COORD, "edition", future(), ["quality"], 1, 2)["id"]
        pid = self.app.create(SPEAKER, rid, TALK)["id"]
        self.app.edit(SPEAKER, pid, {"title": "Private draft"})
        self.app.submit(SPEAKER, pid)
        self.app.assign(COORD, pid, REVIEWER)
        return str(pid)

    def test_assignment_survives_restart_and_old_or_duplicate_notices_are_ignored(
        self,
    ) -> None:
        pid = self.proposal()
        self.app.unassign(COORD, pid, REVIEWER)
        self.app.assign(COORD, pid, REVIEWER)
        self.app.assign(COORD, pid, REVIEWER)
        rows = self.s.all(
            "SELECT * FROM outbox WHERE kind=%s ORDER BY seq", (ASSIGNED,)
        )
        self.assertEqual(len(rows), 2)
        self.stop()
        self.start()
        self.worker.run_once()
        event = _envelope(self.s, rows[-1])
        self.worker.receive("reviewer", pid.encode(), json.dumps(event).encode(), 0, 1)
        self.worker.run_once()
        notices = self.s.all("SELECT * FROM reviewer_notifications")
        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0]["event_id"], event["event_id"])
        self.assertEqual(notices[0]["proposal_id"], pid)
        self.assertEqual(notices[0]["version"], 2)
        self.assertEqual(notices[0]["reviewer_id"], REVIEWER)
        self.assertEqual(notices[0]["assigned_at"], event["payload"]["assigned_at"])
        self.assertIsNone(notices[0]["read_at"])
        self.assertIsNone(self.s.get("SELECT 1 FROM outbox WHERE delivered_at IS NULL"))

    def test_review_and_discussion_events_include_version_without_private_materials(
        self,
    ) -> None:
        pid = self.proposal()
        self.app.review(REVIEWER, pid, {"quality": 5}, "Private feedback")
        self.app.edit(SPEAKER, pid, {"title": "Another version"})
        message = self.app.message(COORD, pid, "Private text", "internal", 2)
        self.app.message(SPEAKER, pid, "Private response", "speaker", 3)
        self.app.conflict(REVIEWER, pid, "Private reason")
        self.worker.run_once()
        events = [
            _envelope(self.s, row)
            for row in self.s.all("SELECT * FROM outbox ORDER BY seq")
        ]
        for event in events:
            EVENT.validate(event)
            self.assertNotIn("Private", json.dumps(event))
            self.assertNotIn("quality", json.dumps(event))
            if event["kind"] in (ASSIGNED, "talk.reviewed", "talk.conflict_recorded"):
                self.assertEqual(event["payload"]["reviewer_id"], REVIEWER)
        self.assertEqual(
            [
                x["payload"]["version"]
                for x in events
                if x["kind"] == "talk.draft_saved"
            ],
            [1, 2],
        )
        messages = [x["payload"] for x in events if x["kind"] == "talk.message_posted"]
        self.assertEqual(
            [(x["version"], x["visibility"]) for x in messages],
            [(2, "internal"), (3, "speaker")],
        )
        self.assertEqual(messages[0]["message_id"], message["id"])
        self.assertIsNone(self.s.get("SELECT 1 FROM reviewer_notifications"))
        self.assertIsNone(self.s.get("SELECT 1 FROM outbox WHERE delivered_at IS NULL"))

    def test_old_assignment_with_no_recipient_remains_informational(self) -> None:
        pid = self.proposal()
        payload = {
            "proposal_id": pid,
            "version": 2,
            "edition_id": "edition",
            "speaker_id": SPEAKER,
        }
        self.s.db.execute(
            "UPDATE outbox SET payload=%s WHERE kind=%s",
            (json.dumps(payload), ASSIGNED),
        )
        self.s.db.execute("DELETE FROM delivery_sources WHERE kind=%s", (ASSIGNED,))
        self.stop()
        self.start()
        self.worker.run_once()
        row = self.by_kind(ASSIGNED)
        self.assertTrue(row["delivered_at"])
        self.assertTrue(_envelope(self.s, row)["payload"]["legacy"])
        self.assertIsNone(self.s.get("SELECT 1 FROM reviewer_notifications"))

    def test_corrupted_recipient_does_not_silently_downgrade_new_assignment(
        self,
    ) -> None:
        self.proposal()
        self.s.db.execute(
            "UPDATE outbox SET payload=(payload::jsonb-'reviewer_id'-'assigned_at')::text WHERE kind=%s",
            (ASSIGNED,),
        )
        self.worker.run_once()
        row = self.by_kind(ASSIGNED)
        self.assertTrue(row["dead_lettered_at"])
        replay_dead_letter(self.app, row["id"])
        self.worker.run_once()
        self.assertEqual(
            self.s.one("SELECT reviewer_id FROM reviewer_notifications")[0], REVIEWER
        )


class MigratedDeliveryTests(DeliveryCase):
    def add_duplicate(self, pid: str) -> str:
        """Mirror two already-confirmed v1 proposals in a single edition."""
        other = str(uuid4())
        with self.s.atomic():
            self.s.db.execute(
                """INSERT INTO proposals(id,round_id,speaker_id,status,created_at,updated_at)
                   SELECT %s,round_id,speaker_id,'confirmed',created_at,updated_at FROM proposals WHERE id=%s""",
                (other, pid),
            )
            self.app.save_version(other, 1, {**TALK, "authors": [SPEAKER]})
            original = json.loads(self.by_kind(CONFIRMED)["payload"])
            self.app._event(
                other,
                CONFIRMED,
                "notifying",
                **{
                    k: original[k]
                    for k in (
                        "title",
                        "public_description",
                        "format",
                        "duration_minutes",
                        "language",
                    )
                },
            )
        return other

    def test_duplicate_unpublished_confirmations_recover_in_release_order(self) -> None:
        pid, _ = confirmed_proposal(self.app)
        other = self.add_duplicate(pid)
        self.worker.run_once()
        self.assertEqual(self.scalar("SELECT count(*) FROM program_talks"), 0)
        self.assertEqual(self.s.one("SELECT count(*) FROM blocked_confirmations")[0], 2)
        self.app.decline(SPEAKER, other)
        self.worker.run_once()
        self.assertEqual(self.app.saga(other)["state"], "compensated")
        self.assertEqual(self.app.saga(pid)["state"], "completed")
        self.assertEqual(
            self.scalar(
                "SELECT proposal_id FROM program_talks WHERE status='confirmed'"
            ),
            pid,
        )
        self.assertEqual(
            self.scalar(
                "SELECT count(*) FROM crm_participations WHERE status='confirmed'"
            ),
            1,
        )
        self.assertIsNone(self.s.get("SELECT 1 FROM blocked_confirmations"))

    def test_duplicate_never_creates_second_slot_if_first_already_delivered(
        self,
    ) -> None:
        pid, _ = confirmed_proposal(self.app)
        self.worker.run_once()
        other = self.add_duplicate(pid)
        self.app.decline(SPEAKER, other)
        self.worker.run_once()
        self.assertEqual(self.scalar("SELECT count(*) FROM program_talks"), 1)
        self.assertEqual(self.scalar("SELECT count(*) FROM crm_participations"), 1)
        self.assertEqual(self.app.saga(other)["state"], "releasing_slot")
        self.assertIsNone(self.s.get("SELECT 1 FROM program_slot_releases"))

    def test_declining_previously_delivered_legacy_slot_unblocks_other_proposal(
        self,
    ) -> None:
        pid, _ = confirmed_proposal(self.app)
        other = self.add_duplicate(pid)
        self.s.db.execute(
            """UPDATE outbox SET delivered_at=%s,payload=%s
               WHERE kind=%s AND payload::jsonb->>'proposal_id'=%s""",
            (
                now(),
                json.dumps({"proposal_id": pid, "edition_id": "edition"}),
                CONFIRMED,
                pid,
            ),
        )
        self.stop()
        self.start()
        self.worker.run_once()
        self.assertEqual(self.scalar("SELECT proposal_id FROM program_talks"), pid)
        self.app.decline(SPEAKER, pid)
        self.worker.run_once()
        self.assertEqual(self.app.saga(pid)["state"], "compensated")
        self.assertEqual(self.app.saga(other)["state"], "completed")
        self.assertEqual(
            self.scalar(
                "SELECT proposal_id FROM program_talks WHERE status='confirmed'"
            ),
            other,
        )
        self.assertEqual(
            self.scalar(
                "SELECT count(*) FROM crm_participations WHERE status='confirmed'"
            ),
            1,
        )

    def test_offline_demo_import_is_atomic_and_refuses_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "old.adapters.sqlite3"
            with closing(sqlite3.connect(path)) as db:
                db.executescript("""
                    CREATE TABLE processed_events(consumer,event_id,proposal_id,kind,processed_at);
                    INSERT INTO processed_events VALUES('program','id','pid','speaker.participation_confirmed','date');
                    CREATE TABLE program_talks(proposal_id,edition_id,speaker_id,status,title,public_description,format,duration_minutes,language);
                    INSERT INTO program_talks VALUES ('pid','edition','speaker','confirmed','title','content','format',40,'ru');
                    CREATE TABLE crm_participations(proposal_id,edition_id,speaker_id,status,slot_released);
                    INSERT INTO crm_participations VALUES('pid','edition','speaker','confirmed',0);
                    CREATE TABLE sent_messages(decision_id,proposal_id,recipient_id,subject,body,sent_at);
                    INSERT INTO sent_messages VALUES('decision','pid','speaker','subject','body','date');
                """)
            with self.assertRaisesRegex(RuntimeError, "rollback"):
                with self.s.atomic():
                    import_demo_database(self.s, path)
                    raise RuntimeError("rollback")
            self.assertEqual(self.scalar("SELECT count(*) FROM program_talks"), 0)
            import_demo_database(self.s, path)
            self.assertEqual(self.scalar("SELECT title FROM program_talks"), "title")
            self.assertEqual(self.scalar("SELECT event_id FROM processed_events"), "id")
            self.assertEqual(
                self.scalar("SELECT status FROM crm_participations"), "confirmed"
            )
            self.assertEqual(
                self.scalar("SELECT recipient_id FROM sent_messages"), "speaker"
            )
            with self.assertRaises(ValueError):
                import_demo_database(self.s, path)
