"""ProposalTests through FastAPI and PostgreSQL."""

import json

from tests.http_case import ACCEPT, CONTENT, HTTPCase, grants


class ProposalTests(HTTPCase):
    def test_scoped_rights_live_revocation_and_shard_read_models(self) -> None:
        self.call(None, "GET", "/proposals", code=401)
        self.call("blocked", "POST", f"/rounds/{self.rid}/close", code=403)
        second = self.open_round("edition-2")
        self.call("other", "POST", f"/rounds/{second['id']}/proposals", {}, 403)
        self.submitted()
        self.submitted(rid=second["id"])
        self.assertEqual(2, len(self.call(None, "GET", "/public/rounds")))
        self.assertEqual(
            2, len(self.call("chair", "GET", "/proposals?role=coordinator"))
        )
        self.assertEqual([], self.call("owner", "GET", "/proposals?role=coordinator"))
        for index, edition in enumerate(("edition-1", "edition-2")):
            self.assertEqual(
                [edition], [r["edition_id"] for r in self.main.shards.public(index)]
            )
            for link in ("/public/rounds", "/rounds", "/proposals"):
                self.call("chair", "GET", f"/shards/{index}" + link, code=404)
        self.users["owner"] = []
        self.assertEqual([], self.call("owner", "GET", "/proposals"))

    def test_draft_completeness_idempotency_and_stale_version(self) -> None:
        target = f"/rounds/{self.rid}/proposals"
        data = {"title": "Черновик", "duration_minutes": None}
        first = self.call("owner", "POST", target, data, 201, "draft-1")
        self.assertEqual(
            first, self.call("owner", "POST", target, data, 201, "draft-1")
        )
        self.call("owner", "POST", target, {}, 409, "draft-1")
        self.assertEqual(1, len(self.call("owner", "GET", "/proposals")))
        self.assertEqual([], self.call("chair", "GET", "/proposals"))
        path = "/proposals/" + first["id"]
        self.call("chair", "GET", path, code=403)
        self.call("other", "GET", path, code=403)
        self.call(
            "owner", "POST", path + "/submit", {"version": 1}, code=400, key="submit"
        )
        self.call(
            "owner",
            "PUT",
            path + "/content",
            {**CONTENT, "expected_status": "draft", "base_version": 1},
        )
        self.call(
            "owner",
            "PUT",
            path + "/content",
            {"expected_status": "draft", "base_version": 1, "title": "Старые данные"},
            409,
        )
        for _ in range(2):
            self.call("owner", "POST", path + "/submit", {"version": 2}, key="submit")
        self.call("owner", "POST", path + "/submit", {"version": 2}, code=409)
        self.call(
            "owner",
            "PUT",
            path + "/content",
            {"expected_status": "submitted", "base_version": 2, "title": "Правка"},
        )
        committee = self.call("chair", "GET", path)
        self.assertEqual("submitted", committee["status"])
        self.assertEqual(
            CONTENT["committee_notes"], committee["current_version"]["committee_notes"]
        )

    def test_withdrawing_an_unsubmitted_draft_does_not_expose_it_to_committee(
        self,
    ) -> None:
        draft = self.call(
            "owner", "POST", f"/rounds/{self.rid}/proposals", {"title": "Личное"}, 201
        )
        path = "/proposals/" + draft["id"]
        self.call("owner", "POST", path + "/withdraw")
        self.assertEqual([], self.call("chair", "GET", "/proposals"))
        self.call("chair", "GET", path, code=403)

    def test_withdrawal_visibility_uses_the_current_version_in_list_and_detail(
        self,
    ) -> None:
        private = self.submitted()
        pid = private.split("/")[-1]
        store = self.main.shards.by_edition("edition-1").s
        # A v1 edit could leave v2 private even after v1 had been submitted.
        with store.atomic():
            store.db.execute(
                """INSERT INTO versions
                (proposal_id,version,title,abstract,public_description,committee_notes,authors,created_at)
                SELECT proposal_id,2,'Private v2',abstract,public_description,'Private notes',authors,created_at
                FROM versions WHERE proposal_id=%s AND version=1""",
                (pid,),
            )
            store.db.execute(
                """UPDATE proposals SET status='withdrawn',version=2,approved_version=2
                WHERE id=%s""",
                (pid,),
            )
            store.db.execute(
                """UPDATE saga_steps SET step='legacy_submitted'
                WHERE proposal_id=%s AND step='talk.submitted'""",
                (pid,),
            )
        self.assertEqual([], self.call("chair", "GET", "/proposals"))
        self.call("chair", "GET", "/shards/0/proposals", code=404)
        self.call("chair", "GET", private, code=403)
        self.call("chair", "GET", private + "/notifications", code=403)
        self.call(
            "chair",
            "POST",
            private + "/messages",
            {"body": "Вопрос", "version": 2},
            403,
        )
        self.call(
            "chair", "POST", private + "/decisions", {**ACCEPT, "version": 1}, 403
        )
        owner = self.call("owner", "GET", private)
        self.assertEqual("Private v2", owner["current_version"]["title"])
        self.assertTrue(owner["demo_delivery"])
        public = self.submitted()
        self.call(
            "owner",
            "PUT",
            public + "/content",
            {
                "expected_status": "submitted",
                "base_version": 1,
                "title": "Поданная правка",
            },
        )
        self.call("owner", "POST", public + "/withdraw")
        self.assertEqual(
            ["Поданная правка"],
            [x["title"] for x in self.call("chair", "GET", "/proposals")],
        )
        self.assertEqual(2, self.call("chair", "GET", public)["version"])

    def test_previous_authors_cannot_use_committee_rights_even_after_edit(self) -> None:
        path = self.submitted(data={**CONTENT, "authors": ["owner", "dual"]})
        self.call(
            "owner",
            "PUT",
            path + "/content",
            {"base_version": 1, "expected_status": "submitted", "authors": ["owner"]},
        )
        self.call("dual", "GET", path, code=403)
        self.call("dual", "POST", path + "/decisions", ACCEPT, 403)
        self.call("chair", "POST", path + "/assignments", {"reviewer_id": "dual"}, 409)
        self.assertEqual([], self.call("dual", "GET", "/proposals"))
        own = self.submitted(actor="dual")
        self.assertEqual(
            "speaker", self.call("dual", "GET", own + "?role=coordinator")["role"]
        )
        self.call(
            "dual", "POST", own + "/assignments", {"reviewer_id": "reviewer"}, 403
        )

    def test_submitted_history_excludes_drafts_notes_and_draft_coauthor_names(
        self,
    ) -> None:
        private = {
            "title": "Скрытый набросок",
            "committee_notes": "Личные цитаты",
            "authors": ["owner", "dual"],
        }
        pid = self.call("owner", "POST", f"/rounds/{self.rid}/proposals", private, 201)[
            "id"
        ]
        path = f"/proposals/{pid}"
        self.call(
            "owner",
            "PUT",
            path + "/content",
            {
                **CONTENT,
                "base_version": 1,
                "expected_status": "draft",
                "authors": ["owner"],
            },
        )
        self.call("owner", "POST", path + "/submit", {"version": 2})
        self.call("dual", "GET", path, code=403)
        refused = self.call(
            "chair", "POST", path + "/assignments", {"reviewer_id": "dual"}, 409
        )
        self.assertEqual(
            refused["detail"], "Этот участник недоступен для рецензирования заявки"
        )
        self.reviewed(path)
        self.users["reviewer"] += grants(("discussion.internal",), "edition-1")
        for actor in ("chair", "reviewer"):
            view = self.call(actor, "GET", path)
            self.assertEqual([2], [v["version"] for v in view["versions"]])
            self.assertIsNone(view["current_version"]["base_version"])
            self.assertNotIn("dual", view["names"])
            self.assertNotIn(private["title"], json.dumps(view, ensure_ascii=False))
            self.assertNotIn(
                private["committee_notes"], json.dumps(view, ensure_ascii=False)
            )
        for actor in ("owner", "chair", "reviewer"):
            self.call(
                actor,
                "POST",
                path + "/messages",
                {"version": 1, "body": "Черновик"},
                404,
            )
        self.call(
            "owner", "POST", path + "/messages", {"version": 2, "body": "Вопрос"}, 201
        )
        self.assertEqual(
            [2], [m["version"] for m in self.call("chair", "GET", path)["messages"]]
        )
        self.close()
        self.call(
            "owner",
            "PUT",
            path + "/content",
            {"base_version": 2, "expected_status": "in_review", "title": "Предложение"},
        )
        revision = self.call("chair", "GET", path)
        self.assertEqual([2, 3], [v["version"] for v in revision["versions"]])
        self.assertEqual(2, revision["current_version"]["base_version"])
