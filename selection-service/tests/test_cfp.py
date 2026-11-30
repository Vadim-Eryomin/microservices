import os
import unittest
from datetime import datetime, timezone, timedelta

from cfp import Store, CFP, DomainError, Principal

class CFPTests(unittest.TestCase):
    def setUp(self):
        self.db=Store(":memory:"); self.app=CFP(self.db)
        scope = "edition-1"
        def principal(uid, *permissions):
            return Principal(uid, [{"name": permission, "edition_id": scope} for permission in permissions])
        self.coord=principal("coord", "round.manage", "proposal.manage", "review.assignment.manage", "decision.manage", "discussion.internal", "participation.expire", "notification.retry")
        self.speaker=principal("speaker", "proposal.submit", "proposal.edit", "proposal.withdraw", "discussion.speaker", "participation.confirm", "participation.decline")
        self.other=principal("other", "proposal.submit", "discussion.speaker")
        self.reviewer=principal("reviewer", "review.assignment.view", "review.submit")
        self.reviewer2=principal("reviewer2", "review.assignment.view", "review.submit")
        deadline=(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()
        self.round=self.app.open_round(self.coord,"edition-1",deadline,["relevance","quality"],2)
        self.content={"title":"Talk","abstract":"Abstract","public_description":"Public text","committee_notes":"Private note","authors":["speaker"]}
        self.pid=self.app.create(self.speaker,self.round["id"],self.content)["id"]
        self.app.submit(self.speaker,self.pid)
    def tearDown(self):
        self.db.db.close()
    def fails(self,code,fn,*args,**kwargs):
        with self.assertRaises(DomainError) as e: fn(*args,**kwargs)
        self.assertEqual(e.exception.status,code)
    def test_access_own_and_foreign_reviewer(self):
        self.fails(409,self.app.assign,self.coord,self.pid,"speaker")
        self.fails(403,self.app.detail,self.pid,self.other,"speaker")
        self.fails(403,self.app.detail,self.pid,self.reviewer,"reviewer")
    def test_conflict_blocks_review_and_review_requires_all_fields(self):
        self.app.assign(self.coord,self.pid,self.reviewer)
        self.app.conflict(self.reviewer,self.pid,"prior collaboration")
        self.fails(403,self.app.review,self.reviewer,self.pid,{"relevance":4,"quality":3},"Reason")
        self.app.assign(self.coord,self.pid,self.reviewer2)
        self.fails(400,self.app.review,self.reviewer2,self.pid,{"relevance":4},"Reason")
    def test_coordinator_can_remove_assignment(self):
        self.app.assign(self.coord,self.pid,self.reviewer)
        self.assertEqual("removed",self.app.unassign(self.coord,self.pid,self.reviewer)["status"])
        self.fails(403,self.app.detail,self.pid,self.reviewer,"reviewer")
    def test_role_permissions_are_resolved_in_the_proposal_edition(self):
        mixed=Principal("reviewer",[
            {"name":"round.manage","edition_id":"another-edition"},
            {"name":"review.assignment.view","edition_id":"edition-1"},
            {"name":"review.submit","edition_id":"edition-1"},
        ])
        self.app.assign(self.coord,self.pid,mixed)
        result=self.app.review(mixed,self.pid,{"relevance":4,"quality":4},"Edition scoped reviewer role")
        self.assertEqual("reviewed",result["status"])
        dual=Principal("dual",[
            {"name":"round.manage","edition_id":"edition-1"},
            {"name":"proposal.manage","edition_id":"edition-1"},
            {"name":"proposal.submit","edition_id":"edition-1"},
        ])
        own_content={**self.content,"authors":["dual"]}
        own=self.app.create(dual,self.round["id"],own_content)
        self.assertEqual("dual",own["speaker_id"])
        self.fails(403,self.app.detail,own["id"],dual,"coordinator")
    def test_author_with_committee_permissions_is_recused_from_own_proposal(self):
        conflicted=Principal("speaker",[
            {"name":"proposal.submit","edition_id":"edition-1"},
            {"name":"proposal.manage","edition_id":"edition-1"},
            {"name":"review.assignment.manage","edition_id":"edition-1"},
            {"name":"decision.manage","edition_id":"edition-1"},
        ])
        self.fails(403,self.app.detail,self.pid,conflicted,"coordinator")
        self.fails(403,self.app.assign,conflicted,self.pid,"reviewer")
        self.fails(403,self.app.decide,conflicted,self.pid,"accepted")
    def test_decision_mail_failure_does_not_lose_decision_and_retry_is_separate(self):
        self.app.assign(self.coord,self.pid,self.reviewer)
        self.app.assign(self.coord,self.pid,self.reviewer2)
        self.app.review(self.reviewer,self.pid,{"relevance":4,"quality":3},"Good case")
        self.app.review(self.reviewer2,self.pid,{"relevance":4,"quality":4},"Strong case")
        self.app.close_round(self.coord,self.round["id"])
        result=self.app.decide(self.coord,self.pid,"accepted","Welcome")
        os.environ["DEMO_EMAIL_FAIL"]="1"
        self.assertEqual("failed",self.app.retry_email(self.coord,result["id"])["status"])
        self.assertEqual("accepted",self.app.detail(self.pid,self.speaker,"speaker")["status"])
        os.environ.pop("DEMO_EMAIL_FAIL",None)
        self.assertEqual("sent",self.app.retry_email(self.coord,result["id"])["status"])
        self.assertEqual(1,self.db.get("SELECT COUNT(*) n FROM decisions")["n"])
    def test_confirmed_decline_outbox_survives_program_failure_then_releases_slot(self):
        self.app.assign(self.coord,self.pid,self.reviewer)
        self.app.assign(self.coord,self.pid,self.reviewer2)
        self.app.review(self.reviewer,self.pid,{"relevance":4,"quality":3},"Good case")
        self.app.review(self.reviewer2,self.pid,{"relevance":4,"quality":4},"Strong case")
        self.app.close_round(self.coord,self.round["id"])
        self.app.decide(self.coord,self.pid,"accepted")
        self.app.confirm(self.speaker,self.pid)
        self.app.decline(self.speaker,self.pid)
        os.environ["DEMO_PROGRAM_FAIL"]="1"
        self.assertEqual("pending",self.app.drain_outbox()[-1]["status"])
        self.assertEqual(0,self.db.get("SELECT COUNT(*) n FROM program_slot_releases")["n"])
        os.environ.pop("DEMO_PROGRAM_FAIL",None)
        self.assertEqual("delivered",self.app.drain_outbox()[-1]["status"])
        self.assertEqual(1,self.db.get("SELECT COUNT(*) n FROM program_slot_releases")["n"])
        self.assertEqual(1,self.db.get("SELECT COUNT(*) n FROM organizer_notifications")["n"])
        self.fails(409,self.app.decide,self.coord,self.pid,"accepted")
    def test_internal_notes_and_messages_are_not_exposed(self):
        self.app.assign(self.coord,self.pid,self.reviewer)
        self.app.message(self.coord,self.pid,"private committee discussion","internal")
        speaker_view=self.app.detail(self.pid,self.speaker,"speaker")
        self.assertNotIn("committee_notes",speaker_view["current_version"])
        self.assertEqual(["speaker"],speaker_view["current_version"]["authors"])
        self.assertEqual([],speaker_view["messages"])
        coordinator_view=self.app.detail(self.pid,self.coord,"coordinator")
        self.assertEqual(1,len(coordinator_view["versions"]))
    def test_revision_requires_committee_approval_and_is_rereviewed(self):
        self.app.assign(self.coord,self.pid,self.reviewer)
        self.app.assign(self.coord,self.pid,self.reviewer2)
        self.app.review(self.reviewer,self.pid,{"relevance":4,"quality":3},"Review one")
        self.app.review(self.reviewer2,self.pid,{"relevance":4,"quality":4},"Review two")
        self.app.close_round(self.coord,self.round["id"])
        self.app.decide(self.coord,self.pid,"revision_requested","Please clarify")
        changed={**self.content,"abstract":"Revised abstract"}
        self.assertEqual("revision_pending",self.app.edit(self.speaker,self.pid,changed)["status"])
        self.assertEqual(2,len(self.app.detail(self.pid,self.coord,"coordinator")["versions"]))
        self.fails(403,self.app.detail,self.pid,self.reviewer,"reviewer")
        self.fails(409,self.app.decide,self.coord,self.pid,"accepted")
        self.assertEqual("submitted",self.app.approve_revision(self.coord,self.pid,True)["status"])
        self.app.assign(self.coord,self.pid,self.reviewer)
        self.app.assign(self.coord,self.pid,self.reviewer2)
        self.app.review(self.reviewer,self.pid,{"relevance":4,"quality":4},"New version")
        self.app.review(self.reviewer2,self.pid,{"relevance":5,"quality":4},"New version")
        self.assertEqual("accepted",self.app.decide(self.coord,self.pid,"accepted")["outcome"])
    def test_confirmation_expiry_uses_decision_deadline(self):
        old=os.environ.get("CONFIRMATION_DAYS"); os.environ["CONFIRMATION_DAYS"]="0"
        try:
            self.app.assign(self.coord,self.pid,self.reviewer)
            self.app.assign(self.coord,self.pid,self.reviewer2)
            self.app.review(self.reviewer,self.pid,{"relevance":4,"quality":3},"One")
            self.app.review(self.reviewer2,self.pid,{"relevance":4,"quality":4},"Two")
            self.app.close_round(self.coord,self.round["id"])
            self.app.decide(self.coord,self.pid,"accepted")
            self.fails(409,self.app.confirm,self.speaker,self.pid)
            self.assertEqual(1,self.app.expire_confirmations(self.coord,"edition-1")["expired"])
            self.assertEqual("not_confirmed",self.db.proposal(self.pid)["status"])
        finally:
            if old is None: os.environ.pop("CONFIRMATION_DAYS",None)
            else: os.environ["CONFIRMATION_DAYS"]=old

if __name__=="__main__": unittest.main()
