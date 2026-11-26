# Database design

## Ownership

PostgreSQL stores synthetic identity, item metadata, and auction definitions for both engines. SQL auctions use their auction rows as live state. Redis auctions use a Redis hash as live state, and their SQL rows act as asynchronous archival projections. Reading a Redis auction with missing authoritative state surfaces its archived projection as a recovery state unless closure has already been reconciled.

```mermaid
erDiagram
    USERS ||--o{ AUCTIONS : creates
    USERS ||--o{ ACCEPTED_BIDS : submits
    USERS ||--o{ BID_REQUEST_RECEIPTS : owns
    ITEMS ||--o{ AUCTIONS : lists
    AUCTIONS ||--o{ ACCEPTED_BIDS : records
    AUCTIONS ||--o{ AUCTION_EVENTS : orders
    AUCTIONS ||--o{ BID_REQUEST_RECEIPTS : scopes
    AUCTIONS ||--o| ARCHIVE_RECONCILIATION : tracks
    ACCEPTED_BIDS o|--o| AUCTION_EVENTS : references
    USERS {
        uuid id PK
        text username UK
        text role
    }
    ITEMS {
        uuid id PK
        text name
        text category
        boolean is_catalog
    }
    AUCTIONS {
        uuid id PK
        uuid item_id FK
        uuid leader_id FK
        bigint current_price_cents
        bigint deadline_ms
        bigint sequence
        text engine
        text status
    }
    ACCEPTED_BIDS {
        uuid auction_id PK, FK
        uuid request_id PK
        uuid bidder_id FK
        bigint sequence
        bigint amount_cents
    }
    AUCTION_EVENTS {
        uuid auction_id PK, FK
        bigint sequence PK
        text type
        uuid request_id FK
        bigint occurred_at_ms
    }
    BID_REQUEST_RECEIPTS {
        uuid auction_id PK, FK
        uuid request_id PK
        uuid bidder_id FK
        bigint amount_cents
        jsonb response
    }
    ARCHIVE_RECONCILIATION {
        uuid auction_id PK, FK
        bigint verified_sequence
        timestamptz reconciled_at
        text warning
    }
```

The DDL is in [001_initial.sql](../database/migrations/001_initial.sql). It also defines `worker_heartbeats`, which records worker timestamps and details. The partial `auction_open_deadlines` index serves the due-auction query, and the composite keys on accepted bids and events enforce uniqueness and support ordered history. The partial `auction_single_close` index enforces at most one closure event per auction. Price, status, sequence, winner, and event-type checks constrain persisted rows. Time is represented by timezone-aware SQL metadata timestamps and UTC milliseconds in auction deadlines and wire events. The migration runner records content checksums and serializes migration with a database advisory lock.

## Redis data structures

Redis operates as a single local instance. In the table, `<id>` is the auction UUID.

| Key or channel | Type | Purpose and lifetime |
| --- | --- | --- |
| `auction:<id>` | Hash | Active authoritative state. Holds current and starting cents, increment, leader, deadline, status, sequence, bid and request counts, run ID, and registration status. Retained after closure. |
| `auction:<id>:events` | Stream | Bids and closure, indexed by an explicit `<sequence>-0` Stream entry ID. Auction history stays retained for this bounded lab dataset. |
| `auction:<id>:requests` | Hash | Request UUID to authenticated bidder, amount, and original outcome. Retained with the auction so retries after closure remain idempotent. |
| `auctions:deadlines` | Sorted set | Auction ID members ordered by deadline in UTC milliseconds. The closure script removes an entry when it closes the auction. |
| `auction:<id>:live` | Pub/Sub channel | Ephemeral live events when Pub/Sub mode is selected. Redis retains the parallel Stream for archival. |
| `archive` | Stream consumer group | Independent delivery cursor and pending list per auction Stream. Worker acknowledges entries after SQL commit. |

The prototype keeps history and receipts for the life of the dataset, so storage grows with requests and events. A longer-lived deployment would need a verified archive boundary and an explicit retry and replay retention window. Removing live history while the current Lua integrity checks expect a full sequence can fence the auction.

## Serialization and idempotency

PostgreSQL uses its default READ COMMITTED isolation and serializes bids on the same auction through `SELECT ... FOR UPDATE`. After acquiring the row lock, a receipt query can see a previous bidder's commit. A fresh `clock_timestamp()` check prevents a transaction that waited for the lock from accepting a late bid. A bid, its immutable event, the updated projection, and its receipt commit together.

A single Redis Lua invocation serializes the same operations. The script checks arguments, key types, receipt counts, sequence bounds, and Stream continuity before applying writes. Lua numbers represent these bounded integers exactly. Atomic execution prevents interleaving. A runtime error after a write can leave changes in Redis, so the validation order and integrity checks matter.

Both engines accept a request UUID once per auction and bind its receipt to the original authenticated bidder and amount. A retry of a rejected bid repeats the same rejection. To try a higher amount send a new request UUID. Archival verifies the full stored event payload when a uniqueness constraint indicates a duplicate and keeps the projection sequence monotonic and tracks a separate contiguous prefix for reconciliation.
