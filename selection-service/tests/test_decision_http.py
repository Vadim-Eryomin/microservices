"""DecisionTests through FastAPI and PostgreSQL."""

import json
from datetime import timedelta
from unittest.mock import patch

from tests.http_case import ACCEPT, REVIEW, HTTPCase


class DecisionTests(HTTPCase):
    def test_decision_visibility_r31_and_single_acceptance_until_decline(self) -> None:
        path = self.submitted()
        second = self.submitted()
        self.reviewed(path)
        self.reviewed(second)
        self.call("chair", "POST", path + "/decisions", ACCEPT, 409)
        self.close()
        did = self.decide(path)
        self.call("chair", "POST", second + "/decisions", ACCEPT, 409)
        self.call("chair", "POST", second + f"/decisions/{did}/publish", code=404)
        self.call("reviewer", "POST", path + "/reviews", REVIEW, 409)
        self.call("owner", "POST", path + "/confirm", code=409)
        self.call("owner", "POST", path + f"/decisions/{did}/publish", code=403)
        self.assertEqual([], self.call("chair", "GET", path + "/notifications"))
        self.assertEqual("decision_pending", self.call("chair", "GET", path)["status"])
        owner = self.call("owner", "GET", path)
        self.assertEqual("in_review", owner["status"])
        self.assertEqual([], owner["decisions"])
        self.assertNotIn(
            ACCEPT["speaker_feedback"], json.dumps(owner, ensure_ascii=False)
        )
        self.assertEqual(
            {"in_review"},
            {x["status"] for x in self.call("owner", "GET", "/proposals")},
        )
        self.publish(path, did)
        self.publish(path, did)
        published = self.call("owner", "GET", path)
        self.assertEqual("accepted", published["status"])
        self.assertTrue(published["decisions"][0]["published_at"])
        self.assertEqual(
            ACCEPT["speaker_feedback"], published["decisions"][0]["speaker_feedback"]
        )
        for denied in ("owner", "reviewer", "other"):
            self.call(denied, "GET", path + "/notifications", code=403)
            self.call(denied, "POST", f"/notifications/{did}/retry", code=403)
        notifications = self.call("chair", "GET", path + "/notifications")
        self.assertEqual(
            [(did, "pending", 0)],
            [(n["decision_id"], n["status"], n["attempts"]) for n in notifications],
        )
        self.call("chair", "POST", f"/notifications/{did}/retry")
        self.call("owner", "POST", path + "/decline")
        self.assertEqual(
            "compensated", self.call("chair", "GET", path)["participation"]["state"]
        )
        self.decide(second)

    def test_confirmation_idempotency_pivot_and_post_confirmation_decline(self) -> None:
        path = self.submitted()
        self.reviewed(path)
        self.close()
        self.publish(path, self.decide(path))
        self.call("other", "POST", path + "/confirm", code=403)
        for _ in range(2):
            self.assertEqual(
                "confirmed",
                self.call("owner", "POST", path + "/confirm", key="confirm")["status"],
            )
        self.call("owner", "POST", path + "/withdraw", code=409)
        self.call("owner", "POST", path + "/decline", code=409, key="confirm")
        self.call("owner", "POST", path + "/decline")
        after = self.call("chair", "GET", path)
        self.assertEqual("declined_after_confirmation", after["status"])
        self.assertNotIn("saga", after)
        saga = self.main.shards.by_edition("edition-1").saga(after["id"])
        self.assertTrue(saga["pivot_at"])
        self.assertEqual("releasing_slot", after["participation"]["state"])
        steps = [s["step"] for s in saga["steps"]]
        self.assertEqual(1, steps.count("speaker.participation_confirmed"))
        self.assertNotIn("program.slot_released", steps)

    def test_deadline_and_expiration_are_applied_on_access_without_workers(
        self,
    ) -> None:
        path = self.submitted()
        self.reviewed(path)
        with patch("cfp.now", return_value=self.deadline.isoformat()):
            self.assertEqual([], self.call(None, "GET", "/public/rounds"))
            self.assertEqual(
                "closed", self.call("chair", "GET", "/rounds/" + self.rid)["status"]
            )
            self.call("owner", "POST", f"/rounds/{self.rid}/proposals", {}, 409)
            self.publish(path, self.decide(path))
        with patch(
            "cfp.now", return_value=(self.deadline + timedelta(days=2)).isoformat()
        ):
            self.call("owner", "POST", path + "/confirm", code=409)
            self.assertEqual("not_confirmed", self.call("owner", "GET", path)["status"])
            self.call("owner", "POST", path + "/withdraw", code=409)
            self.assertEqual(
                {"expired": 0},
                self.call(
                    "chair",
                    "POST",
                    "/internal/confirmations/expire",
                    {"edition_id": "edition-1"},
                ),
            )

    def test_rejected_proposal_cannot_be_withdrawn_or_confirmed(self) -> None:
        path = self.submitted()
        self.reviewed(path)
        self.close()
        self.publish(path, self.decide(path, {"outcome": "rejected"}))
        for action in ("withdraw", "confirm", "decline", "submit"):
            self.call(
                "owner",
                "POST",
                path + "/" + action,
                {"version": 1} if action == "submit" else None,
                code=409,
            )
