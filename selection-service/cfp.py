"""Conference talk selection service: domain rules and SQLite persistence."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class DomainError(Exception):
    def __init__(self, status: int, message: str):
        self.status, self.message = status, message


class Principal(str):
    """Authenticated subject plus edition-scoped JWT permission claims."""
    def __new__(cls, user_id: str, permissions: list[dict]):
        instance = super().__new__(cls, user_id)
        instance.permissions = permissions
        return instance

    def has(self, permission: str, edition_id: str | None = None) -> bool:
        return any(p.get("name") == permission and
                   (p.get("edition_id") == "*" or edition_id is None or p.get("edition_id") == edition_id)
                   for p in self.permissions)


class Store:
    def __init__(self, path: str | None = None):
        self.path = path or os.getenv("DATABASE_PATH", "./data/cfp.sqlite3")
        self.lock = threading.RLock()
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS rounds(
          id TEXT PRIMARY KEY, edition_id TEXT NOT NULL UNIQUE, deadline TEXT NOT NULL,
          criteria TEXT NOT NULL, min_reviews INTEGER NOT NULL CHECK(min_reviews > 0),
          status TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS proposals(
          id TEXT PRIMARY KEY, round_id TEXT NOT NULL REFERENCES rounds(id), speaker_id TEXT NOT NULL,
          status TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, confirmation_deadline TEXT,
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS versions(
          proposal_id TEXT NOT NULL REFERENCES proposals(id), version INTEGER NOT NULL,
          title TEXT NOT NULL, abstract TEXT NOT NULL, public_description TEXT NOT NULL,
          committee_notes TEXT NOT NULL, authors TEXT NOT NULL, created_at TEXT NOT NULL,
          PRIMARY KEY(proposal_id, version));
        CREATE TABLE IF NOT EXISTS assignments(
          proposal_id TEXT NOT NULL REFERENCES proposals(id), reviewer_id TEXT NOT NULL,
          status TEXT NOT NULL, assigned_at TEXT NOT NULL, PRIMARY KEY(proposal_id,reviewer_id));
        CREATE TABLE IF NOT EXISTS conflicts(
          proposal_id TEXT NOT NULL, reviewer_id TEXT NOT NULL, reason TEXT NOT NULL,
          PRIMARY KEY(proposal_id,reviewer_id));
        CREATE TABLE IF NOT EXISTS reviews(
          proposal_id TEXT NOT NULL, reviewer_id TEXT NOT NULL, version INTEGER NOT NULL,
          scores TEXT NOT NULL, justification TEXT NOT NULL, created_at TEXT NOT NULL,
          PRIMARY KEY(proposal_id,reviewer_id,version));
        CREATE TABLE IF NOT EXISTS messages(
          id TEXT PRIMARY KEY, proposal_id TEXT NOT NULL, version INTEGER NOT NULL,
          author_id TEXT NOT NULL, visibility TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS decisions(
          id TEXT PRIMARY KEY, proposal_id TEXT NOT NULL, version INTEGER NOT NULL,
          outcome TEXT NOT NULL, speaker_feedback TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS outbox(
          id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL,
          created_at TEXT NOT NULL, delivered_at TEXT, attempts INTEGER NOT NULL DEFAULT 0,
          last_error TEXT);
        CREATE TABLE IF NOT EXISTS notifications(
          decision_id TEXT PRIMARY KEY, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
          last_error TEXT, sent_at TEXT);
        CREATE TABLE IF NOT EXISTS program_slot_releases(
          event_id TEXT PRIMARY KEY, proposal_id TEXT NOT NULL, released_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS organizer_notifications(
          event_id TEXT PRIMARY KEY, proposal_id TEXT NOT NULL, created_at TEXT NOT NULL);
        """)
        self.db.commit()

    def get(self, sql: str, args: tuple = ()):
        return self.db.execute(sql, args).fetchone()

    def all(self, sql: str, args: tuple = ()):
        return self.db.execute(sql, args).fetchall()

    def emit(self, kind: str, payload: dict[str, Any]):
        self.db.execute("INSERT INTO outbox(id,kind,payload,created_at) VALUES(?,?,?,?)",
                        (str(uuid.uuid4()), kind, json.dumps(payload), now()))

    def proposal(self, pid: str):
        p = self.get("SELECT * FROM proposals WHERE id=?", (pid,))
        if not p:
            raise DomainError(404, "Proposal not found")
        return p


class CFP:
    def __init__(self, store: Store): self.s = store

    def open_round(self, actor: str, edition_id: str, deadline: str, criteria: list[str], min_reviews: int):
        self.require_permission(actor, "round.manage", edition_id)
        if not criteria or any(not c.strip() for c in criteria): raise DomainError(400, "Criteria are required")
        if min_reviews < 1: raise DomainError(400, "min_reviews must be positive")
        try:
            parsed_deadline = datetime.fromisoformat(deadline)
            if parsed_deadline.tzinfo is None: raise ValueError("timezone required")
        except ValueError: raise DomainError(400, "deadline must be an ISO datetime")
        rid = str(uuid.uuid4())
        try:
            self.s.db.execute("INSERT INTO rounds VALUES(?,?,?,?,?,?,?)", (rid,edition_id,deadline,json.dumps(criteria),min_reviews,"open",now()))
            self.s.db.commit()
        except sqlite3.IntegrityError: raise DomainError(409, "An edition can have only one selection round")
        return {"id": rid, "edition_id": edition_id, "deadline": deadline, "status": "open", "criteria": criteria}

    def create(self, actor: str, round_id: str, data: dict):
        r = self.round(round_id)
        self.require_permission(actor, "proposal.submit", r["edition_id"])
        if r["status"] != "open" or datetime.fromisoformat(r["deadline"]) <= datetime.now(timezone.utc):
            raise DomainError(409, "Submission period is closed")
        self.validate_content(data)
        if actor not in data["authors"]: raise DomainError(400,"Speaker must be included in authors")
        pid, t = str(uuid.uuid4()), now()
        with self.s.db:
            self.s.db.execute("INSERT INTO proposals VALUES(?,?,?,?,?,?,?,?)", (pid,round_id,actor,"draft",1,None,t,t))
            self.save_version(pid,1,data)
        return self.detail(pid, actor, "speaker")

    def submit(self, actor: str, pid: str):
        p=self.owned(pid,actor); r=self.round(p["round_id"])
        if p["status"] not in ("draft", "revision_requested"): raise DomainError(409,"Proposal cannot be submitted in this state")
        if r["status"] != "open" or datetime.fromisoformat(r["deadline"]) <= datetime.now(timezone.utc): raise DomainError(409,"Submission period is closed")
        with self.s.db:
            self.s.db.execute("UPDATE proposals SET status='submitted',updated_at=? WHERE id=?",(now(),pid))
            self.s.emit("talk.submitted",{"proposal_id":pid,"version":p["version"]})
        return {"id":pid,"status":"submitted"}

    def edit(self, actor: str, pid: str, data: dict):
        p=self.owned(pid,actor); r=self.round(p["round_id"])
        if p["status"] in ("confirmed","withdrawn","declined_after_confirmation","rejected","not_confirmed","accepted","revision_pending"):
            raise DomainError(409,"Proposal cannot be edited in this state")
        late=datetime.fromisoformat(r["deadline"]) <= datetime.now(timezone.utc) or r["status"]=="closed"
        if late and p["status"]!="revision_requested": raise DomainError(409,"After-deadline changes require a committee revision request")
        self.validate_content(data); v=self.s.get("SELECT COALESCE(MAX(version),0)+1 n FROM versions WHERE proposal_id=?",(pid,))["n"]
        if actor not in data["authors"]: raise DomainError(400,"Speaker must be included in authors")
        with self.s.db:
            self.save_version(pid,v,data)
            self.s.db.execute("UPDATE proposals SET version=?,status=?,updated_at=? WHERE id=?",(v,"revision_pending" if late else "draft",now(),pid))
            if late: self.s.db.execute("UPDATE assignments SET status='removed' WHERE proposal_id=?",(pid,))
        return self.detail(pid,actor,"speaker")

    def approve_revision(self,actor:str,pid:str,approved:bool):
        p=self.s.proposal(pid); edition=self.round(p["round_id"])["edition_id"]
        if self.is_author(actor,pid): raise DomainError(403,"Authors are recused from committee actions on their proposal")
        self.require_permission(actor,"decision.manage",edition)
        if p["status"]!="revision_pending": raise DomainError(409,"No revision is awaiting approval")
        with self.s.db:
            if approved:
                self.s.db.execute("UPDATE assignments SET status='removed' WHERE proposal_id=?",(pid,))
                self.s.db.execute("UPDATE proposals SET status='submitted',updated_at=? WHERE id=?",(now(),pid))
                self.s.emit("talk.revision_approved",{"proposal_id":pid,"version":p["version"]})
                status="submitted"
            else:
                self.s.db.execute("UPDATE proposals SET version=version-1,status='revision_requested',updated_at=? WHERE id=?",(now(),pid))
                status="revision_requested"
        return {"id":pid,"status":status}

    def withdraw(self, actor: str,pid:str):
        p=self.owned(pid,actor)
        if p["status"]=="confirmed": raise DomainError(409,"Confirmed participation must use decline")
        if p["status"] in ("withdrawn","rejected","declined_after_confirmation"): raise DomainError(409,"Proposal is already closed")
        with self.s.db:
            self.s.db.execute("UPDATE proposals SET status='withdrawn',updated_at=? WHERE id=?",(now(),pid))
            self.s.db.execute("UPDATE assignments SET status='removed' WHERE proposal_id=?",(pid,))
            self.s.emit("talk.withdrawn",{"proposal_id":pid})
        return {"id":pid,"status":"withdrawn"}

    def assign(self, actor:str,pid:str, reviewer:str):
        p=self.s.proposal(pid); edition=self.round(p["round_id"])["edition_id"]
        if self.is_author(actor,pid): raise DomainError(403,"Authors are recused from committee actions on their proposal")
        self.require_permission(actor,"review.assignment.manage",edition); ver=self.version(pid,p["version"])
        if p["status"] not in ("submitted","in_review"): raise DomainError(409,"Proposal is not reviewable")
        if reviewer == p["speaker_id"] or reviewer in json.loads(ver["authors"]): raise DomainError(409,"Reviewer is an author")
        if self.s.get("SELECT 1 FROM conflicts WHERE proposal_id=? AND reviewer_id=?",(pid,reviewer)): raise DomainError(409,"Reviewer has a conflict of interest")
        with self.s.db:
            self.s.db.execute("INSERT OR REPLACE INTO assignments VALUES(?,?,?,?)",(pid,reviewer,"assigned",now()))
            self.s.db.execute("UPDATE proposals SET status='in_review' WHERE id=?",(pid,))
        return {"proposal_id":pid,"reviewer_id":reviewer,"status":"assigned"}

    def unassign(self,actor:str,pid:str,reviewer:str):
        p=self.s.proposal(pid); edition=self.round(p["round_id"])["edition_id"]
        if self.is_author(actor,pid): raise DomainError(403,"Authors are recused from committee actions on their proposal")
        self.require_permission(actor,"review.assignment.manage",edition)
        cur=self.s.db.execute("UPDATE assignments SET status='removed' WHERE proposal_id=? AND reviewer_id=? AND status='assigned'",(pid,reviewer))
        self.s.db.commit()
        if not cur.rowcount: raise DomainError(404,"Active reviewer assignment not found")
        return {"proposal_id":pid,"reviewer_id":reviewer,"status":"removed"}

    def conflict(self, actor:str,pid:str,reason:str):
        p=self.s.proposal(pid); edition=self.round(p["round_id"])["edition_id"]
        self.require_permission(actor,"review.submit",edition); self.assignment(pid,actor)
        with self.s.db:
            self.s.db.execute("INSERT OR REPLACE INTO conflicts VALUES(?,?,?)",(pid,actor,reason))
            self.s.db.execute("UPDATE assignments SET status='removed' WHERE proposal_id=? AND reviewer_id=?",(pid,actor))
        return {"status":"conflict_recorded"}

    def review(self,actor:str,pid:str,scores:dict,justification:str):
        p=self.s.proposal(pid); edition=self.round(p["round_id"])["edition_id"]
        self.require_permission(actor,"review.submit",edition); self.assignment(pid,actor)
        r=self.round(p["round_id"]); keys=set(json.loads(r["criteria"]))
        if keys != set(scores) or any(not isinstance(v,(int,float)) for v in scores.values()): raise DomainError(400,"Scores for every configured criterion are required")
        if not justification.strip(): raise DomainError(400,"Justification is required")
        if self.s.get("SELECT 1 FROM conflicts WHERE proposal_id=? AND reviewer_id=?",(pid,actor)): raise DomainError(403,"Reviewer has a conflict")
        if actor == p["speaker_id"] or actor in json.loads(self.version(pid,p["version"])["authors"]): raise DomainError(403,"Reviewer cannot review own proposal")
        with self.s.db:
            self.s.db.execute("INSERT OR REPLACE INTO reviews VALUES(?,?,?,?,?,?)",(pid,actor,p["version"],json.dumps(scores),justification,now()))
        return {"proposal_id":pid,"version":p["version"],"status":"reviewed"}

    def message(self,actor:str,pid:str,body:str,visibility:str,version:int|None=None):
        p=self.s.proposal(pid)
        edition=self.round(p["round_id"])["edition_id"]
        if self.is_author(actor,pid) and p["speaker_id"]!=actor:
            raise DomainError(403,"Coauthors cannot access committee discussion through this MVP")
        if visibility not in ("internal","speaker"): raise DomainError(400,"visibility must be internal or speaker")
        if not body.strip(): raise DomainError(400,"Message cannot be empty")
        if p["speaker_id"]==actor:
            if isinstance(actor,Principal) and not actor.has("discussion.speaker",edition): raise DomainError(403,"Missing speaker discussion permission")
            if p["speaker_id"]!=actor or visibility!="speaker": raise DomainError(403,"Forbidden")
        else:
            if isinstance(actor,Principal) and not actor.has("discussion.internal",edition): raise DomainError(403,"Missing committee discussion permission")
            self.require_permission(actor,"discussion.internal",edition)
        v=version or p["version"]
        if not self.s.get("SELECT 1 FROM versions WHERE proposal_id=? AND version=?",(pid,v)): raise DomainError(404,"Version not found")
        mid=str(uuid.uuid4())
        self.s.db.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?)",(mid,pid,v,actor,visibility,body,now())); self.s.db.commit()
        return {"id":mid,"version":v,"visibility":visibility}

    def decide(self,actor:str,pid:str,outcome:str,feedback:str=""):
        p=self.s.proposal(pid); r=self.round(p["round_id"])
        if self.is_author(actor,pid): raise DomainError(403,"Authors are recused from committee actions on their proposal")
        self.require_permission(actor,"decision.manage",r["edition_id"])
        if outcome not in ("accepted","rejected","revision_requested"): raise DomainError(400,"Invalid decision")
        if p["status"] not in ("submitted","in_review"): raise DomainError(409,"Proposal cannot be decided in this state")
        if r["status"]!="closed" and datetime.fromisoformat(r["deadline"])>datetime.now(timezone.utc): raise DomainError(409,"Intake must be closed before decisions")
        n=self.s.get("SELECT COUNT(DISTINCT reviewer_id) n FROM reviews WHERE proposal_id=? AND version=?",(pid,p["version"]))["n"]
        if n < r["min_reviews"]: raise DomainError(409,"Not enough completed reviews")
        t, did=now(),str(uuid.uuid4())
        confirmation_deadline=None
        if outcome=="accepted" and os.getenv("CONFIRMATION_DAYS"):
            confirmation_deadline=(datetime.now(timezone.utc)+timedelta(days=int(os.getenv("CONFIRMATION_DAYS")))).isoformat()
        newstatus={"accepted":"accepted","rejected":"rejected","revision_requested":"revision_requested"}[outcome]
        with self.s.db:
            self.s.db.execute("INSERT INTO decisions VALUES(?,?,?,?,?,?)",(did,pid,p["version"],outcome,feedback,t))
            self.s.db.execute("UPDATE proposals SET status=?,confirmation_deadline=?,updated_at=? WHERE id=?",(newstatus,confirmation_deadline,t,pid))
            self.s.db.execute("INSERT INTO notifications(decision_id,status) VALUES(?,'pending')",(did,))
            self.s.emit("talk.decision_published",{"proposal_id":pid,"decision_id":did,"outcome":outcome})
        # Email delivery is an independent retryable side effect; decision remains in DB.
        return {"id":did,"proposal_id":pid,"outcome":outcome,"speaker_feedback":feedback,"created_at":t,"email_status":"pending"}

    def confirm(self,actor:str,pid:str):
        p=self.owned(pid,actor)
        if p["status"]!="accepted": raise DomainError(409,"Only an accepted proposal can be confirmed")
        if p["confirmation_deadline"] and datetime.fromisoformat(p["confirmation_deadline"])<=datetime.now(timezone.utc):
            raise DomainError(409,"Confirmation period expired")
        with self.s.db:
            edition=self.s.get("SELECT edition_id FROM rounds WHERE id=?",(p["round_id"],))["edition_id"]
            self.s.db.execute("UPDATE proposals SET status='confirmed',updated_at=? WHERE id=?",(now(),pid))
            self.s.emit("speaker.participation_confirmed",{"proposal_id":pid,"edition_id":edition})
        return {"id":pid,"status":"confirmed"}

    def expire_confirmations(self,actor:str,edition_id:str):
        self.require_permission(actor,"participation.expire",edition_id); t=now()
        with self.s.db:
            rows=self.s.all("""SELECT p.id FROM proposals p JOIN rounds r ON r.id=p.round_id
              WHERE p.status='accepted' AND p.confirmation_deadline IS NOT NULL AND p.confirmation_deadline<=? AND r.edition_id=?""",(t,edition_id))
            for p in rows:
                self.s.db.execute("UPDATE proposals SET status='not_confirmed',updated_at=? WHERE id=?",(t,p["id"]))
                self.s.emit("speaker.confirmation_expired",{"proposal_id":p["id"]})
        return {"expired":len(rows)}

    def decline(self,actor:str,pid:str):
        p=self.owned(pid,actor)
        if p["status"] not in ("accepted","confirmed"): raise DomainError(409,"Only an accepted talk can be declined")
        confirmed=p["status"]=="confirmed"; status="declined_after_confirmation" if confirmed else "declined"
        with self.s.db:
            self.s.db.execute("UPDATE proposals SET status=?,updated_at=? WHERE id=?",(status,now(),pid))
            self.s.emit("speaker.declined_after_confirmation" if confirmed else "speaker.declined",{"proposal_id":pid})
        return {"id":pid,"status":status}

    def close_round(self,actor:str,rid:str):
        round_=self.round(rid)
        self.require_permission(actor,"round.manage",round_["edition_id"])
        self.s.db.execute("UPDATE rounds SET status='closed' WHERE id=?",(rid,)); self.s.db.commit()
        return {"id":rid,"status":"closed"}

    def detail(self,pid:str,actor:str,role:str):
        p=self.s.proposal(pid)
        if role in ("coordinator","reviewer") and self.is_author(actor,pid):
            raise DomainError(403,"Authors cannot access committee review of their proposal")
        if role=="speaker":
            if p["speaker_id"]!=actor: raise DomainError(403,"Forbidden")
        elif role=="reviewer": self.assignment(pid,actor)
        elif role not in ("coordinator",): raise DomainError(403,"Forbidden")
        v=self.version(pid,p["version"])
        out=dict(p); out["current_version"]={k:v[k] for k in ("version","title","abstract","public_description","authors","created_at")}
        out["current_version"]["authors"]=json.loads(v["authors"])
        if role=="coordinator":
            out["current_version"]["committee_notes"]=v["committee_notes"]
            out["versions"]=[]
            for row in self.s.all("SELECT * FROM versions WHERE proposal_id=? ORDER BY version",(pid,)):
                item=dict(row); item["authors"]=json.loads(item["authors"]); out["versions"].append(item)
            out["reviews"]=[]
            for row in self.s.all("SELECT reviewer_id,version,scores,justification,created_at FROM reviews WHERE proposal_id=?",(pid,)):
                item=dict(row); item["scores"]=json.loads(item["scores"]); out["reviews"].append(item)
        if role in ("speaker","coordinator"):
            out["messages"]=[dict(x) for x in self.s.all("SELECT version,author_id,visibility,body,created_at FROM messages WHERE proposal_id=? AND (visibility='speaker' OR ?='coordinator') ORDER BY created_at",(pid,role))]
            out["decisions"]=[dict(x) for x in self.s.all("SELECT id,outcome,speaker_feedback,created_at FROM decisions WHERE proposal_id=?",(pid,))]
        return out

    def list_for(self,actor:str,role:str):
        if role=="speaker": rows=self.s.all("SELECT id FROM proposals WHERE speaker_id=? ORDER BY created_at DESC",(actor,))
        elif role=="reviewer": rows=self.s.all("SELECT proposal_id id FROM assignments WHERE reviewer_id=? AND status='assigned'",(actor,))
        elif role=="coordinator": rows=self.s.all("SELECT id FROM proposals ORDER BY created_at DESC")
        else: raise DomainError(403,"Forbidden")
        return [self.detail(x["id"],actor,role) for x in rows]

    def retry_email(self,actor:str,did:str):
        n=self.s.get("SELECT * FROM notifications WHERE decision_id=?",(did,))
        if not n: raise DomainError(404,"Notification not found")
        proposal=self.s.proposal(self.s.get("SELECT proposal_id FROM decisions WHERE id=?",(did,))["proposal_id"])
        if self.is_author(actor,proposal["id"]): raise DomainError(403,"Authors cannot manage committee notifications for their proposal")
        edition=self.round(proposal["round_id"])["edition_id"]
        self.require_permission(actor,"notification.retry",edition)
        # Demo adapter intentionally fails when DEMO_EMAIL_FAIL=1; replace with real provider adapter.
        attempts=n["attempts"]+1
        failed=os.getenv("DEMO_EMAIL_FAIL","0")=="1"
        self.s.db.execute("UPDATE notifications SET status=?,attempts=?,last_error=?,sent_at=? WHERE decision_id=?",("failed" if failed else "sent",attempts,"Demo mail provider unavailable" if failed else None, None if failed else now(),did)); self.s.db.commit()
        return {"decision_id":did,"status":"failed" if failed else "sent","attempts":attempts}

    def drain_outbox(self,limit:int=100):
        rows=self.s.all("SELECT * FROM outbox WHERE delivered_at IS NULL ORDER BY created_at LIMIT ?",(limit,)); result=[]
        for x in rows:
            try:
                # Demo program adapter records idempotently by event id; real adapters can publish to a broker.
                if os.getenv("DEMO_PROGRAM_FAIL","0")=="1": raise RuntimeError("Demo program unavailable")
                with self.s.db:
                    if x["kind"] == "speaker.declined_after_confirmation":
                        payload=json.loads(x["payload"])
                        self.s.db.execute("INSERT OR IGNORE INTO program_slot_releases VALUES(?,?,?)",(x["id"],payload["proposal_id"],now()))
                        self.s.db.execute("INSERT OR IGNORE INTO organizer_notifications VALUES(?,?,?)",(x["id"],payload["proposal_id"],now()))
                    self.s.db.execute("UPDATE outbox SET delivered_at=?,attempts=attempts+1,last_error=NULL WHERE id=?",(now(),x["id"]))
                result.append({"event_id":x["id"],"status":"delivered"})
            except Exception as e:
                self.s.db.execute("UPDATE outbox SET attempts=attempts+1,last_error=? WHERE id=?",(str(e),x["id"]))
                self.s.db.commit(); result.append({"event_id":x["id"],"status":"pending"})
        return result

    def require_permission(self,actor,permission,edition_id):
        if not isinstance(actor,Principal) or not actor.has(permission,edition_id):
            raise DomainError(403,"Missing permission: "+permission)
    def owned(self,pid,actor):
        p=self.s.proposal(pid)
        edition=self.round(p["round_id"])["edition_id"]
        if p["speaker_id"]!=actor or not isinstance(actor,Principal) or not actor.has("proposal.submit",edition): raise DomainError(403,"Forbidden")
        return p
    def is_author(self,actor,pid):
        p=self.s.proposal(pid)
        authors=json.loads(self.version(pid,p["version"])["authors"])
        return str(actor)==p["speaker_id"] or str(actor) in authors
    def assignment(self,pid,actor):
        if not self.s.get("SELECT 1 FROM assignments WHERE proposal_id=? AND reviewer_id=? AND status='assigned'",(pid,actor)): raise DomainError(403,"Not assigned to this proposal")
    def round(self,rid):
        r=self.s.get("SELECT * FROM rounds WHERE id=?",(rid,))
        if not r: raise DomainError(404,"Round not found")
        return r
    def version(self,pid,n):
        v=self.s.get("SELECT * FROM versions WHERE proposal_id=? AND version=?",(pid,n))
        if not v: raise DomainError(404,"Version not found")
        return v
    @staticmethod
    def validate_content(d):
        for k in ("title","abstract","public_description"):
            if not isinstance(d.get(k),str) or not d[k].strip(): raise DomainError(400,f"{k} is required")
        if not isinstance(d.get("authors"),list) or not d["authors"]: raise DomainError(400,"authors are required")
    def save_version(self,pid,v,d):
        self.s.db.execute("INSERT INTO versions VALUES(?,?,?,?,?,?,?,?)",(pid,v,d["title"],d["abstract"],d["public_description"],d.get("committee_notes",""),json.dumps(d["authors"]),now()))
