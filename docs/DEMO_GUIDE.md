# AuctionLab academic demonstration

Start the stack using the README and open the application in two browser sessions. Use separate browser profiles or a private window so the demo identities stay independent. Prepare an admin session as `demo_admin` and a bidder session as `bidder_001`. Create a new auction with about five minutes remaining and a clear starting price and increment.

## 1. Show the bidding race

1. Open the same auction in both sessions. Point to the current price, minimum bid, count, and live connection indicator.
2. Enter the identical valid minimum amount in both sessions before submitting. Submit the two form actions close together. For a timed and reproducible parallel request demonstration, use the in-app lab or the concurrency tests.
3. Inspect the updated price and history in both sessions. One new bid at that amount succeeds. The other submitted offer can be too low once it reaches the serialization point.
4. Send a new offer above the new minimum. Both viewers see the next accepted history entry without a refresh.
5. Exercise a duplicate request through the demonstration lab and compare the resulting sequence and bid count.

Explain that the browser price represents a snapshot. The two requests compete inside the database, where the current amount is checked again. One accepted request increments the sequence once. Repeating its request UUID with the same payload returns the stored result.

## 2. Show a deadline and winner

Create a short auction. Place an accepted bid, wait for the deadline, and point to the winner once closure is visible. Submit an offer after the deadline through the closure demonstration or API to see the rejection. Prepare a second short auction with no bids to show an empty winner.

Explain that the database time check blocks late acceptance even if the closure worker has not yet updated the browser. Redis's sorted set and PostgreSQL's partial index locate due auctions. The state transition makes closure a distinct ordered event.

## 3. Inspect Redis

```text
docker compose --profile tools up -d redis-insight
```

Open [Redis Insight](http://localhost:5540), add a manual database connection, and set the host to `redis` and port to `6379`. Use the Docker-internal hostname from Redis Insight. Inside the browser auction page, copy the UUID from the room URL or the API snapshot.

Use the key browser or CLI workbench to inspect a hash, the deadline index, the event Stream, and the archival group.

```text
HGETALL auction:<auction-uuid>
ZRANGE auctions:deadlines 0 -1 WITHSCORES
XRANGE auction:<auction-uuid>:events - +
XINFO GROUPS auction:<auction-uuid>:events
XPENDING auction:<auction-uuid>:events archive
```

Explain the distinction between a fast current-state projection and append-only ordered history. The consumer group tracks the archive worker's progress independently from all viewers.

## 4. Repeat with PostgreSQL

Set `BIDDING_ENGINE=postgres` in `.env`. Run `docker compose up -d` again and wait for `/ready`. The marketplace now shows PostgreSQL's independently seeded auctions. Repeat the competing bid and closure examples. Inspect committed SQL rows with the tools below.

```text
docker compose exec postgres psql -U auctionlab -d auctionlab
```

```sql
SELECT id, current_price_cents, sequence, status
FROM auctions
WHERE engine = 'postgres'
ORDER BY created_at DESC
LIMIT 5;

SELECT sequence, type, amount_cents, request_id
FROM auction_events
WHERE auction_id = '<auction-uuid>'
ORDER BY sequence;
```

Explain how locking serializes updates for one auction and permits unrelated auctions to proceed independently. SQL commit makes auction state and events visible together. Switch back to Redis in `.env` for the delivery and failure examples.

## 5. Demonstrate delivery and archival recovery

Run the `viewer` reliability scenario. It creates disposable Pub/Sub and Streams stacks, keeps the viewer offline while bids are accepted, reconnects from its last sequence, and records snapshot and replay outcomes. Compare the manifest and metrics for both modes. Show the current sequence, missed sequences, and replayed sequences. A refreshed snapshot recovers the price display. A replay preserves the sequence of intermediate changes.

Run the `archive` scenario next. The two failpoints show the message pending before SQL commit and pending after commit but before Redis acknowledgement. Compare the SQL count and pending count at both boundaries, then show the drained backlog and one matching archive record. The `backlog` scenario exposes the drain over time. These scenarios manage their own Compose projects, so the live classroom demo keeps running.

## 6. Present measured graphs

Run the quick benchmark and analysis commands from the README before the presentation. Quick mode checks that the pipeline works and supplies real smoke data. Use the full or custom experimental matrix for research claims. Open `results/reports/` and an accompanying plot in `results/charts/`. Display the experiment page after making processed results available to the API as described in the README.

Show the raw run manifest for any chart you discuss. Explain the engine configuration, contention, sample duration, and number of repetitions. Compare accepted bids per second and tail latency alongside rejection counts. When showing Redis persistence results, identify whether the experiment measured a process restart, the retained acknowledged history, or delivery after viewer disconnection.
