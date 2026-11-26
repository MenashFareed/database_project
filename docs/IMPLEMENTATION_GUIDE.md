# Reading the implementation

Start at [Architecture](ARCHITECTURE.md). Keep two terminals open, one for development and one for the scripts or test output.

## 1. Bootstrap and contracts

Read `docker-compose.yml`, `database/seed.py`, and the migration in `database/migrations/`. Compose starts the databases, waits for health, and runs the one-shot migration and seed before API startup. Seeded IDs derive from fixed names, with distinct namespaces for auction datasets. Rerunning the seed preserves existing deadlines and auction state. Check the current application build before relying on new migrations or seed changes.

Read `backend/app/schemas.py` and `backend/app/main.py` next. The API translates HTTP requests to normalized engine calls, derives the bidder UUID from the signed token, and keeps currency in integer cents. The `BiddingEngine` protocol describes operations the two stores implement. The browser uses the same contract for both stores.

`backend/app/database.py` establishes bounded client pools. Connections can serve many successive operations. Pooling limits work that a process places on its database at once, and queueing for a free connection contributes to observed acknowledgement latency. Viewer blocking reads use their own connections.

## 2. One auction, two serialization mechanisms

Imagine the current price is 10,000 cents and the required increment is 500 cents. Two bidders independently see 10,000 and submit 10,500. If both read and write the same old state concurrently, the auction can record two equal winning prices or lose a write.

- In `postgres_engine.py`, the first transaction locks the auction row with `SELECT ... FOR UPDATE`. It updates the row, inserts a bid record and an event, and stores its receipt. The second transaction acquires the lock after commit, sees the new price, and rejects its now insufficient offer. Separate auctions lock independent rows. This is why high- and low-contention runs reveal different bottlenecks.
- In `lua/place_bid.lua`, Redis executes the entire bidding script without interleaving commands from another client. A script invocation reads the current hash, consults the request receipt, checks time and price, and records state, event, and receipt. The next invocation reads the advanced state. Redis schedules scripts sequentially on the server, which also creates workload interactions across auction keys.

In either case, resending the first request with the same UUID, bidder, and amount returns the accepted outcome with `replayed: true`. Sending a different amount under the same UUID returns a conflict. Admission checks use the database clock inside the serialization boundary. In PostgreSQL, `clock_timestamp()` matters because a lock wait can consume the last seconds of an auction.

## 3. Deadline and history

Redis hashes represent current state. A Redis sorted set orders open auction IDs by deadline so the worker can select a due range. PostgreSQL uses a partial deadline index on open auctions. The closure operation rechecks the deadline, marks the result, and records one closure event. A closure for an auction with zero accepted bids carries no winner.

Accepted bids and closure events advance the same auction-specific sequence. That sequence tells readers which event is newer even when network arrivals race. Redis Streams retain events under sequence-based IDs and let a viewer read from an independent cursor. Pub/Sub distributes notifications to current subscribers. A viewer disconnected during Pub/Sub delivery fetches a fresh snapshot when it returns. SQL viewers read committed history in sequence order.

## 4. Archival and eventual consistency

Read the worker files under `backend/app/workers/`. In Redis mode, the auction can acknowledge a bid while SQL archival is still behind. This is eventual consistency between the live store and the archive. Viewers in Redis mode see the live state, while database inspection may show a lower archived sequence until processing catches up.

A Stream consumer group lets the archival worker track delivery and a pending list. Reading a message transfers it into the pending list. A SQL transaction commits the bid and event and advances the reconciled projection. The worker then issues `XACK`. A crash can leave a committed message pending and trigger the same delivery again. This is at-least-once processing. The matching duplicate does not create a second bid, while a conflicting payload must surface as an integrity warning.

In Redis's RDB mode, periodic snapshots record a database image. In AOF mode, Redis logs write operations. The configured fsync frequency affects which acknowledged data can be lost under particular failures. A changed run ID distinguishes a restarted process from the process that accepted the original bids. Integrity checks can fence a recovered auction when evidence of complete authoritative history is missing.

## 5. UI and experiments

The `frontend/src` modules implement dashboard and marketplace reads, a live room, an admin form, system status, and the experiment views. Follow the API service into the room's event handling to see how socket snapshots, replay cursors, reconnect delay, and user feedback interact.

The `tests/` tree checks both engines against the same behaviors and uses real services for contention tests. The `benchmarks/` tools provision isolated workloads, capture observations, and build reports from executed trials. Read the [experiment methodology](EXPERIMENT_METHODOLOGY.md) before treating an observed rate or latency as a research result.
