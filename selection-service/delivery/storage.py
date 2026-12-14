"""PostgreSQL queues and per-aggregate scheduling."""

from cfp import Store


def init_delivery_schema(s: Store) -> None:
    """Install the delivery tables and trigger functions in the shard schema."""
    with s.atomic():
        s.db.execute("""
            CREATE TABLE IF NOT EXISTS delivery_inbox(
                event_id TEXT NOT NULL REFERENCES outbox(id), consumer TEXT NOT NULL,
                received_at TEXT NOT NULL, completed_at TEXT,
                PRIMARY KEY(event_id, consumer));
            CREATE TABLE IF NOT EXISTS dead_letters(
                seq BIGSERIAL UNIQUE NOT NULL, failure_id TEXT PRIMARY KEY, message TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at TEXT, published_at TEXT);
            CREATE TABLE IF NOT EXISTS reviewer_notifications(
                event_id TEXT PRIMARY KEY REFERENCES outbox(id),
                proposal_id TEXT NOT NULL REFERENCES proposals(id), reviewer_id TEXT NOT NULL,
                version INTEGER NOT NULL, assigned_at TEXT NOT NULL, created_at TEXT NOT NULL,
                read_at TEXT, FOREIGN KEY(proposal_id,version) REFERENCES versions(proposal_id,version));
            CREATE INDEX IF NOT EXISTS reviewer_notices
                ON reviewer_notifications(reviewer_id,read_at,created_at);
            CREATE INDEX IF NOT EXISTS steps_by_event ON saga_steps(event_id);
            CREATE INDEX IF NOT EXISTS pending_outbox_seq ON outbox(seq) WHERE delivered_at IS NULL;
            CREATE INDEX IF NOT EXISTS pending_dlq_seq ON dead_letters(seq) WHERE published_at IS NULL;
            CREATE INDEX IF NOT EXISTS delivered_confirmations
              ON outbox((cfp_safe_json(payload)->>'proposal_id'))
              WHERE kind='speaker.participation_confirmed' AND delivered_at IS NOT NULL;
            CREATE INDEX IF NOT EXISTS released_proposals ON program_slot_releases(proposal_id);

            CREATE TABLE IF NOT EXISTS delivery_sources(
                id TEXT PRIMARY KEY REFERENCES outbox(id), kind TEXT NOT NULL,
                payload TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE OR REPLACE FUNCTION maintain_delivery_source()
            RETURNS trigger LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
            BEGIN
                IF NEW.delivered_at IS NOT NULL THEN
                    DELETE FROM delivery_sources WHERE id=NEW.id;
                ELSIF TG_OP='INSERT' THEN
                    INSERT INTO delivery_sources VALUES(NEW.id,NEW.kind,NEW.payload,NEW.created_at);
                END IF;
                RETURN NULL;
            END; $$;
            CREATE OR REPLACE TRIGGER capture_delivery
                AFTER INSERT OR UPDATE OF delivered_at ON outbox
                FOR EACH ROW EXECUTE FUNCTION maintain_delivery_source();
            INSERT INTO delivery_sources
                SELECT id,kind,payload,created_at FROM outbox WHERE delivered_at IS NULL
                ON CONFLICT(id) DO NOTHING;
        """)
        s.db.execute(_BLOCKED)


# Earlier releases allowed duplicate acceptances. A speaker may now withdraw
# one of two never-dispatched confirmations. Finish that compensation first.
# If the competing confirmation may already have reached Program, require
# reconciliation instead of guessing that a second slot is safe.
_BLOCKED = """
    CREATE OR REPLACE VIEW blocked_confirmations AS
    WITH occupied AS (
        SELECT * FROM active_acceptances WHERE status IN ('confirmed','releasing_slot')
    ), conflicts AS (
        SELECT a.* FROM occupied a
        WHERE EXISTS (SELECT 1 FROM occupied b
                      WHERE b.round_id=a.round_id AND b.speaker_id=a.speaker_id
                      AND b.proposal_id<>a.proposal_id)
    ), pending AS (
        SELECT a.*, EXISTS (
            SELECT 1 FROM delivery_sources src JOIN outbox o ON o.id=src.id
            WHERE src.kind='speaker.participation_confirmed'
              AND cfp_safe_json(src.payload)->>'proposal_id'=a.proposal_id
              AND o.attempts=0 AND o.delivered_at IS NULL AND o.published_at IS NULL
              AND NOT EXISTS (SELECT 1 FROM delivery_inbox i WHERE i.event_id=o.id)
        ) AS unsent
        FROM conflicts a
    )
    SELECT a.round_id,a.speaker_id,a.proposal_id FROM pending a
    WHERE a.status='confirmed' OR EXISTS (
        SELECT 1 FROM pending b WHERE b.round_id=a.round_id AND b.speaker_id=a.speaker_id
          AND b.proposal_id<>a.proposal_id AND
          (NOT b.unsent OR (a.unsent AND b.status='releasing_slot' AND b.proposal_id<a.proposal_id)))
"""


# Find each chain head BEFORE applying quarantine or backoff filters. The
# journal takes precedence even if corruption removed the entire payload.
DUE = """
    WITH pending AS (
        SELECT o.seq, o.id,
            COALESCE((SELECT h.proposal_id FROM saga_steps h WHERE h.event_id=o.id LIMIT 1),
                     cfp_safe_json(coalesce(src.payload,o.payload))->>'proposal_id') AS pid,
            cfp_safe_json(coalesce(src.payload,o.payload))->>'round_id' AS rid
        FROM outbox o LEFT JOIN delivery_sources src ON src.id=o.id
        WHERE o.delivered_at IS NULL
    ), heads AS (
        SELECT min(seq) AS seq,pid FROM pending
        GROUP BY pid,CASE WHEN pid IS NULL THEN coalesce(rid,id) END
    )
    SELECT o.*, (src.id IS NOT NULL AND
        (src.kind,src.payload,src.created_at)<>(o.kind,o.payload,o.created_at)) AS altered
    FROM heads h JOIN outbox o ON o.seq=h.seq LEFT JOIN delivery_sources src ON src.id=o.id
    WHERE o.dead_lettered_at IS NULL AND (o.next_attempt_at IS NULL OR o.next_attempt_at<=%s)
      AND (o.kind<>'speaker.participation_confirmed' OR NOT EXISTS (
          SELECT 1 FROM blocked_confirmations b WHERE b.proposal_id=h.pid))
      AND (o.kind<>'speaker.declined_after_confirmation' OR EXISTS (
          SELECT 1 FROM outbox c WHERE c.kind='speaker.participation_confirmed'
            AND c.delivered_at IS NOT NULL AND cfp_safe_json(c.payload)->>'proposal_id'=h.pid))
      AND (o.kind<>'program.slot_released' OR EXISTS (
          SELECT 1 FROM program_slot_releases r WHERE r.proposal_id=h.pid))
    ORDER BY o.seq LIMIT %s
"""
