CREATE TABLE users (
    id text PRIMARY KEY,
    email text NOT NULL,
    display_name text NOT NULL CHECK (btrim(display_name) <> ''),
    password_hash text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX users_email_ci ON users (lower(email));

CREATE TABLE groups (
    id text PRIMARY KEY,
    group_name text NOT NULL,
    edition_id text NOT NULL,
    permissions text[] NOT NULL CHECK (cardinality(permissions) > 0),
    created_by text NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (group_name, edition_id)
);

CREATE TABLE memberships (
    group_id text NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    user_id text NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    added_by text NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (group_id, user_id)
);

CREATE INDEX memberships_user ON memberships(user_id);

CREATE TABLE revoked_tokens (
    digest text PRIMARY KEY,
    expires_at bigint NOT NULL
);

CREATE INDEX revoked_tokens_expiry ON revoked_tokens(expires_at);

CREATE TABLE access_requests (
    user_id text NOT NULL REFERENCES users(id),
    edition_id text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, edition_id)
);
