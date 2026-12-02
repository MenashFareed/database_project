# AuctionLab architecture

AuctionLab runs a single FastAPI contract against two authoritative bidding stores. Change `BIDDING_ENGINE` to select an engine when starting the application. Each auction keeps the engine assigned at creation. Demo auction UUIDs are scoped to their engine, so changing the setting exposes a separate set of auctions.

```mermaid
flowchart LR
    Browser["React browser"]
    Proxy["Nginx"]
    API["FastAPI + WebSocket gateway"]
    PG[("PostgreSQL 16")]
    Redis[("Redis 7.4")]
    Archive["Archival worker"]
    Closure["Deadline worker"]
    Recovery["Recovery worker"]
    Browser -->|"HTTP and WebSocket"| Proxy --> API
    API -->|"Users, catalog, definitions"| PG
    API -->|"PostgreSQL mode — locked transactions and committed events"| PG
    API -->|"Redis mode — Lua, snapshots, live events"| Redis
    Redis -->|"Stream consumer group"| Archive
    Archive -->|"Verified SQL archive"| PG
    Archive -->|"XACK after commit"| Redis
    Closure -->|"Selected engine closes due auctions"| PG
    Closure -->|"Selected engine closes due auctions"| Redis
    Recovery --> Redis
    Recovery --> PG
```

## Request and auction creation flow

1. The browser selects a synthetic identity and obtains an expiring signed bearer token. FastAPI resolves the token subject to a user and checks the current role in PostgreSQL.
2. FastAPI validates integer cents, UUIDs, required fields, and auction duration. Auction creation requires the demo administrator. The API passes the same normalized payload to either engine.
3. PostgreSQL mode commits the item reference and auction row. Redis mode first creates inactive Redis state and a PostgreSQL registration, commits the registration, then activates the hash. An incomplete or missing registration can require inspection. Retrying a known registration must preserve its deadline and accepted history.
4. Auction state and time limits are enforced at each database's own server. The browser countdown serves as a display.

## Bidding and closure

```mermaid
sequenceDiagram
    participant C as Client
    participant A as FastAPI
    participant D as Selected engine
    participant V as Viewer
    C->>A: Authenticated bid with request UUID
    A->>D: Submit normalized amount and identity
    Note over D: Lua serializes Redis writes<br/>SQL obtains auction row lock
    D->>D: Resolve receipt, compare database time, enforce increment
    D->>D: Save state, ordered event, and receipt
    D-->>A: Outcome after script or COMMIT
    A-->>C: Outcome and measured engine latency
    D-->>V: Gateway sends ordered event
```

The idempotency scope is the pair of auction ID and request UUID. A retry with the same authenticated bidder and amount returns the prior result and leaves the event sequence unchanged. The closure worker uses Redis's deadline sorted set or PostgreSQL's partial deadline index to find due rows. A second authoritative clock check prevents early closure. Closure advances the sequence once and names the current leader when one exists. Bid validation stops accepting offers as soon as the database clock reaches the deadline, even if the worker finalizes the visible status on a later tick.

## Event delivery

- **Redis Streams** uses an independent cursor per WebSocket. Redis blocking reads wake viewers, and ordered retained history supports reconnect. The gateway checks whether the requested sequence range is contiguous and fits its bounded replay window. When replay fits, the gateway sends replayed events before a synchronized snapshot. Otherwise it sends the current snapshot.
- **Redis Pub/Sub** starts the subscription before reading the snapshot. Events that arrive during synchronization queue on the subscription. The gateway discards sequences covered by the snapshot and fetches another snapshot on a gap. The separate archival Stream continues receiving events in this mode.
- **PostgreSQL** polls committed events using the auction ID and sequence. The auction state, accepted bids, history, and live events remain in PostgreSQL. The polling interval should be considered when interpreting WebSocket latency.

Browser connections receive heartbeats and track sequence numbers. Viewers have separate Redis connections for blocking reads so they do not occupy the bid pool. Archival uses its own consumer group independent of viewer cursors.

## Archival and restart

```mermaid
sequenceDiagram
    participant R as Redis Stream
    participant W as Archive worker
    participant P as PostgreSQL
    W->>R: XREADGROUP or XAUTOCLAIM
    R-->>W: New or pending event
    W->>P: Insert or verify existing payload
    W->>P: Advance projection and verify prefix, then COMMIT
    W->>R: XACK
```

A failure before commit leaves the message pending. A failure after commit and before acknowledgement can redeliver a message whose exact payload is already in PostgreSQL. Unique keys and payload comparisons protect the projection from duplicate and conflicting delivery.

Redis hashes bind to an instance run ID. Missing state, unexpected types, a changed run ID, or inconsistent sequence evidence fences the auction. A Redis process that responds to `PING` can still contain auctions marked `recovery_required`. See [Reliability experiments](RELIABILITY.md) for the distinction between recovered history and safe resumption.

## Bid path and operational complexity

| Concern | Redis with PostgreSQL archive | PostgreSQL only |
| --- | --- | --- |
| Accepting a bid | FastAPI authenticates the user in SQL. One Lua call checks the Redis receipt and server clock, updates the auction, and appends an ordered event. FastAPI can acknowledge before the archive commits. | FastAPI authenticates the user in SQL. A READ COMMITTED transaction locks the auction row, reads the receipt and a fresh database clock, then commits the accepted bid, projection, event, and receipt before acknowledgement. |
| Live views | The gateway reads the active Redis state and uses Streams or Pub/Sub. Retained Streams support bounded replay. Pub/Sub recovery starts from a snapshot. | The gateway reads the SQL projection and polls committed events. The same ordered event table supports replay. |
| Runtime services in the benchmark | API, PostgreSQL, closure worker, Redis, archive worker, and recovery worker. The archive must deduplicate and validate every event, commit SQL, then acknowledge the Stream record. Recovery checks whether Redis state can still be trusted. | API, PostgreSQL, and closure worker. One transaction owns bid history and live state, and the same database handles recovery. |
| Outage and restart | Live snapshots can survive PostgreSQL downtime, while the SQL authentication step prevents bid acknowledgements in the measured outage. A Redis restart can fence active auctions. | Losing PostgreSQL interrupts snapshots, bids, and SQL event polling. Synchronous WAL recovery restored the acknowledged bids in the measured process-crash runs. |

A scoped source count found 88 nonblank, non-comment lines in the PostgreSQL
bid method and row-lock helper, and 86 in the Redis bid wrapper and dedicated
Lua script. The Redis implementation also loads a 126-line shared Lua file
used by multiple auction operations, plus a 314-line archive module and an
18-line recovery-check module. These counts describe that source scope. They
include embedded SQL and exclude the common API, tests, and deployment
configuration.

The measured latency benefit was largest when bidders competed for one
auction. Higher acceptance throughput across many auctions also exposed the
cost of keeping the SQL archive current. The leaderboard test showed a
smaller read-latency difference at its tested load.
[Performance and recovery evidence](IMPLEMENTATION_STATUS.md#testing-checklist)
