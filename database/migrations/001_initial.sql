CREATE TABLE users (
    id uuid PRIMARY KEY,
    name text NOT NULL CHECK (length(name) BETWEEN 1 AND 150),
    username text NOT NULL UNIQUE CHECK (length(username) BETWEEN 1 AND 64),
    role text NOT NULL DEFAULT 'bidder' CHECK (role IN ('bidder', 'admin')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE items (
    id uuid PRIMARY KEY,
    name text NOT NULL CHECK (length(name) BETWEEN 1 AND 150),
    description text NOT NULL CHECK (length(description) BETWEEN 1 AND 4000),
    category text NOT NULL CHECK (length(category) BETWEEN 1 AND 80),
    is_catalog boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX catalog_items ON items (category, name) WHERE is_catalog;

CREATE TABLE auctions (
    id uuid PRIMARY KEY,
    item_id uuid NOT NULL REFERENCES items(id),
    creator_id uuid REFERENCES users(id),
    engine text NOT NULL CHECK (engine IN ('postgres', 'redis')),
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed', 'recovery_required')),
    starting_price_cents bigint NOT NULL CHECK (starting_price_cents BETWEEN 0 AND 1000000000000),
    minimum_increment_cents bigint NOT NULL CHECK (minimum_increment_cents BETWEEN 1 AND 1000000000000),
    current_price_cents bigint NOT NULL
        CHECK (current_price_cents BETWEEN starting_price_cents AND 1000000000000),
    leader_id uuid REFERENCES users(id),
    deadline_ms bigint NOT NULL CHECK (deadline_ms BETWEEN 0 AND 90000000000000),
    bid_count bigint NOT NULL DEFAULT 0 CHECK (bid_count >= 0),
    sequence bigint NOT NULL DEFAULT 0 CHECK (sequence >= bid_count),
    closed_at_ms bigint CHECK (closed_at_ms >= deadline_ms),
    redis_run_id text,
    archive_reconciled boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((status = 'closed') = (closed_at_ms IS NOT NULL)),
    CHECK ((bid_count = 0) = (leader_id IS NULL))
);

CREATE INDEX auction_open_deadlines ON auctions (engine, deadline_ms, id) WHERE status = 'open';
CREATE INDEX auctions_by_engine ON auctions (engine, id);

CREATE TABLE accepted_bids (
    auction_id uuid NOT NULL REFERENCES auctions(id),
    request_id uuid NOT NULL,
    bidder_id uuid NOT NULL REFERENCES users(id),
    amount_cents bigint NOT NULL CHECK (amount_cents BETWEEN 1 AND 1000000000000),
    sequence bigint NOT NULL CHECK (sequence > 0),
    occurred_at_ms bigint NOT NULL CHECK (occurred_at_ms >= 0),
    PRIMARY KEY (auction_id, request_id),
    UNIQUE (auction_id, sequence)
);

CREATE TABLE auction_events (
    auction_id uuid NOT NULL REFERENCES auctions(id),
    sequence bigint NOT NULL CHECK (sequence > 0),
    type text NOT NULL CHECK (type IN ('bid_accepted', 'auction_closed')),
    bidder_id uuid REFERENCES users(id),
    amount_cents bigint CHECK (amount_cents BETWEEN 1 AND 1000000000000),
    request_id uuid,
    occurred_at_ms bigint NOT NULL CHECK (occurred_at_ms >= 0),
    PRIMARY KEY (auction_id, sequence),
    FOREIGN KEY (auction_id, request_id) REFERENCES accepted_bids (auction_id, request_id),
    CHECK ((bidder_id IS NULL) = (amount_cents IS NULL)),
    CHECK (
        (type = 'bid_accepted' AND request_id IS NOT NULL AND bidder_id IS NOT NULL)
        OR (type = 'auction_closed' AND request_id IS NULL)
    )
);

CREATE UNIQUE INDEX auction_single_close ON auction_events (auction_id) WHERE type = 'auction_closed';

CREATE TABLE bid_request_receipts (
    auction_id uuid NOT NULL REFERENCES auctions(id),
    request_id uuid NOT NULL,
    bidder_id uuid NOT NULL REFERENCES users(id),
    amount_cents bigint NOT NULL,
    response jsonb NOT NULL,
    PRIMARY KEY (auction_id, request_id)
);

CREATE TABLE archive_reconciliation (
    auction_id uuid PRIMARY KEY REFERENCES auctions(id),
    verified_sequence bigint NOT NULL DEFAULT 0 CHECK (verified_sequence >= 0),
    reconciled_at timestamptz,
    warning text,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE worker_heartbeats (
    worker text PRIMARY KEY,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    detail jsonb NOT NULL DEFAULT '{}'::jsonb
);
