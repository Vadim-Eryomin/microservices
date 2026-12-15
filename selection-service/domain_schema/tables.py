"""PostgreSQL tables owned by a single edition shard."""

SELECTION = """
CREATE TABLE rounds(
  id text PRIMARY KEY, edition_id text NOT NULL UNIQUE,
  deadline text NOT NULL, criteria text NOT NULL,
  min_reviews integer NOT NULL CHECK(min_reviews > 0),
  status text NOT NULL CHECK(status IN ('open','closed')), created_at text NOT NULL,
  title text NOT NULL DEFAULT '', confirmation_days integer CHECK(confirmation_days > 0));

CREATE TABLE proposals(
  id text PRIMARY KEY, round_id text NOT NULL REFERENCES rounds(id), speaker_id text NOT NULL,
  status text NOT NULL, version integer NOT NULL DEFAULT 1 CHECK(version > 0),
  confirmation_deadline text, created_at text NOT NULL, updated_at text NOT NULL,
  approved_version integer NOT NULL DEFAULT 1 CHECK(approved_version > 0),
  UNIQUE (round_id,speaker_id,id));

CREATE TABLE versions(
  proposal_id text NOT NULL REFERENCES proposals(id), version integer NOT NULL CHECK(version > 0),
  title text NOT NULL, abstract text NOT NULL, public_description text NOT NULL,
  committee_notes text NOT NULL, authors text NOT NULL, created_at text NOT NULL,
  audience text NOT NULL DEFAULT '', benefit text NOT NULL DEFAULT '', format text NOT NULL DEFAULT '',
  duration_minutes integer, language text NOT NULL DEFAULT '', approval text NOT NULL DEFAULT 'approved',
  base_version integer, previous_status text,
  PRIMARY KEY(proposal_id,version));

CREATE TABLE assignments(
  proposal_id text NOT NULL REFERENCES proposals(id), reviewer_id text NOT NULL,
  status text NOT NULL, assigned_at text NOT NULL, PRIMARY KEY(proposal_id,reviewer_id));

CREATE TABLE conflicts(
  proposal_id text NOT NULL REFERENCES proposals(id), reviewer_id text NOT NULL, reason text NOT NULL,
  PRIMARY KEY(proposal_id,reviewer_id));

CREATE TABLE reviews(
  proposal_id text NOT NULL, reviewer_id text NOT NULL, version integer NOT NULL,
  scores text NOT NULL, justification text NOT NULL, created_at text NOT NULL,
  PRIMARY KEY(proposal_id,reviewer_id,version),
  FOREIGN KEY(proposal_id,version) REFERENCES versions(proposal_id,version));

CREATE TABLE messages(
  id text PRIMARY KEY, proposal_id text NOT NULL, version integer NOT NULL,
  author_id text NOT NULL, visibility text NOT NULL, body text NOT NULL, created_at text NOT NULL,
  FOREIGN KEY(proposal_id,version) REFERENCES versions(proposal_id,version));

CREATE TABLE decisions(
  id text PRIMARY KEY, proposal_id text NOT NULL, version integer NOT NULL,
  outcome text NOT NULL, speaker_feedback text NOT NULL, created_at text NOT NULL,
  published_at text, previous_status text,
  FOREIGN KEY(proposal_id,version) REFERENCES versions(proposal_id,version));

CREATE TABLE decision_reviews(
  decision_id text NOT NULL REFERENCES decisions(id), reviewer_id text NOT NULL,
  scores text NOT NULL, justification text NOT NULL, created_at text NOT NULL,
  PRIMARY KEY(decision_id,reviewer_id));

CREATE TABLE accepted_slots(
  round_id text NOT NULL, speaker_id text NOT NULL, proposal_id text NOT NULL UNIQUE,
  PRIMARY KEY(round_id,speaker_id),
  FOREIGN KEY (round_id,speaker_id,proposal_id) REFERENCES proposals(round_id,speaker_id,id));

CREATE TABLE acceptance_resolutions(
  replaced_id text PRIMARY KEY REFERENCES proposals(id),
  retained_id text NOT NULL REFERENCES proposals(id),
  actor text NOT NULL, resolved_at text NOT NULL, CHECK (replaced_id<>retained_id));

CREATE INDEX proposal_round_speaker ON proposals(round_id,speaker_id,status);
CREATE INDEX reviewer_assignments ON assignments(reviewer_id,status);
CREATE INDEX decision_history ON decisions(proposal_id,created_at);
CREATE UNIQUE INDEX pending_decision ON decisions(proposal_id) WHERE published_at IS NULL;
CREATE INDEX open_rounds ON rounds(status,deadline);
CREATE INDEX reminders ON proposals(status,confirmation_deadline);
"""
