"""Transactional command receipts, saga steps and ordered delivery queues."""

WORKFLOW = """
CREATE TABLE commands(
  actor text NOT NULL, key text NOT NULL, fingerprint text NOT NULL, response text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(actor,key));

CREATE TABLE outbox(
  id text PRIMARY KEY, kind text NOT NULL, payload text NOT NULL,
  created_at text NOT NULL, delivered_at text, attempts integer NOT NULL DEFAULT 0,
  last_error text, published_at text, next_attempt_at text, dead_lettered_at text,
  seq bigserial NOT NULL UNIQUE);

CREATE TABLE notifications(
  decision_id text PRIMARY KEY REFERENCES decisions(id), status text NOT NULL,
  attempts integer NOT NULL DEFAULT 0, last_error text, sent_at text, next_attempt_at text,
  seq bigserial NOT NULL UNIQUE);

CREATE TABLE program_slot_releases(
  event_id text PRIMARY KEY, proposal_id text NOT NULL REFERENCES proposals(id), released_at text NOT NULL);

CREATE TABLE organizer_notifications(
  event_id text PRIMARY KEY, proposal_id text NOT NULL REFERENCES proposals(id), created_at text NOT NULL);

CREATE TABLE sagas(
  proposal_id text PRIMARY KEY REFERENCES proposals(id), state text NOT NULL,
  pivot_at text, updated_at text NOT NULL);

CREATE TABLE saga_steps(
  id bigserial PRIMARY KEY, proposal_id text NOT NULL REFERENCES sagas(proposal_id),
  version integer NOT NULL, step text NOT NULL, state text NOT NULL,
  event_id text REFERENCES outbox(id), created_at text NOT NULL);

CREATE VIEW active_acceptances AS
  SELECT p.round_id,p.speaker_id,p.id AS proposal_id,
         CASE WHEN s.state='releasing_slot' THEN 'releasing_slot' ELSE p.status END AS status
    FROM proposals p LEFT JOIN sagas s ON s.proposal_id=p.id
   WHERE p.status IN ('accepted','confirmed') OR s.state='releasing_slot'
      OR (p.status='decision_pending' AND EXISTS (
          SELECT 1 FROM decisions d WHERE d.proposal_id=p.id
             AND d.outcome='accepted' AND d.published_at IS NULL));

CREATE INDEX saga_history ON saga_steps(proposal_id,id);
CREATE INDEX notification_queue ON notifications(status,next_attempt_at);
CREATE INDEX event_queue ON outbox(delivered_at,next_attempt_at);

CREATE FUNCTION cfp_safe_json(value text) RETURNS jsonb
LANGUAGE plpgsql IMMUTABLE STRICT AS $$
BEGIN
  RETURN value::jsonb;
EXCEPTION WHEN data_exception THEN
  RETURN NULL;
END;
$$;

CREATE TABLE projection_revision(
  singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton), revision bigint NOT NULL DEFAULT 0);
INSERT INTO projection_revision DEFAULT VALUES;

CREATE FUNCTION cfp_change_revision() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  UPDATE projection_revision SET revision=revision+1;
  RETURN NULL;
END;
$$;
"""
