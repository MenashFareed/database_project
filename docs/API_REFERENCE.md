# API reference

Swagger is available at [localhost:8000/docs](http://localhost:8000/docs). The browser reaches the API and WebSocket routes through the application origin at [localhost:8080](http://localhost:8080). Start with the OpenAPI schema for request limits and field validation.

| Method and path | Contract |
| --- | --- |
| `GET /health` | API liveness |
| `GET /ready` | Required service and SQL seed readiness |
| `GET /api/config` | Engine, event mode, persistence setting, app mode, and pool size |
| `GET /api/users` | Synthetic identities with IDs, usernames, display names, and roles |
| `GET /api/items` | Seeded item catalog |
| `POST /api/auth/demo-login` | Submit a seeded username and receive a token and user |
| `GET /api/auctions` | Snapshots for the selected engine. Filters include `q`, `status`, and `category`. |
| `POST /api/auctions` | Create a lot using an admin bearer token |
| `GET /api/auctions/{id}` | Authoritative snapshot for an auction UUID |
| `POST /api/auctions/{id}/bid` | Submit an authenticated bid with integer cents and a request UUID |
| `GET /api/auctions/{id}/bids` | Accepted events after a sequence cursor |
| `GET /api/auctions/{id}/events` | Accepted and closure events after a sequence cursor |
| `GET /api/metrics` | API-process counters and pool stats |
| `GET /api/system/status` | Engine and worker status, health probes, and available archival metrics |
| `GET /api/experiments` | Real processed experiment summaries |
| `GET /api/experiments/{id}` | Summary for the specified experiment |
| `WS /ws/auctions/{id}?after=42` | Live snapshot and sequenced events with optional reconnect cursor |

Send `{"username":"demo_admin"}` to obtain a local administrator token. The mutation header is `Authorization: Bearer <token>`. The synthetic login selector exists for a local lab deployment. Use conventional account authentication and a managed signing secret for any different deployment model.

## Create an auction

```json
{
  "name": "Studio turntable",
  "description": "Synthetic demonstration item",
  "category": "Audio",
  "starting_price_cents": 10000,
  "minimum_increment_cents": 500,
  "duration_seconds": 300
}
```

An optional `item_id` references a catalog item. A successful request returns HTTP 201 and a snapshot. Snapshots include `current_price_cents`, nullable `leader_id`, `deadline_ms`, `bid_count`, `sequence`, and `status`. Status is `open`, `closed`, or `recovery_required`. The minimum acceptable offer is the current price plus the minimum increment.

## Place a bid

```json
{
  "amount_cents": 10500,
  "request_id": "cf3731ef-6d18-4288-bf2c-c83d340a22af"
}
```

A bid supplies no bidder ID. The API resolves the bidder from the token. A retry must reuse the same UUID with the same token subject and amount.

| Outcome | HTTP | Interpretation |
| --- | --- | --- |
| `accepted` | 200 | The engine acknowledged the result. `replayed: true` means the original acceptance was returned. |
| `bid_too_low` | 409 | The offer was below the minimum at serialization time. |
| `auction_closed` | 409 | The deadline passed or closure already finished. |
| `request_conflict` | 409 | This auction already has a receipt for the UUID with another bidder or amount. |
| `not_found` | 404 | The auction UUID is unavailable in the selected engine. |
| `unauthorized` | 401 | The bearer token is missing, invalid, or expired. |
| `recovery_required` | 503 | Authoritative state requires verification before a new bid can succeed. |
| `service_unavailable` | 503 | A required database operation failed. |
| Validation error | 422 | The request shape or a value violates the API contract. |

Bid responses report the outcome, replay flag, available prices and sequence, and `database_ack_ms`, the engine-call duration measured by the API. Successful engine returns follow the Lua acknowledgement or SQL commit.

## Reconnect and history

Every accepted bid and closure has an auction-specific sequence. History supports `after` and `limit`. Socket messages use `{"type":"snapshot","auction":{...}}`, `{"type":"event","event":{...}}`, and `{"type":"heartbeat"}`. Each event includes auction ID, sequence, type, timestamp, and any applicable bidder, amount, and request ID. Reconnect Streams and SQL viewers with the last observed sequence for bounded replay followed by a snapshot. Pub/Sub viewers receive a current snapshot when reconnecting. Clients can use a sequence comparison and the REST history endpoint to detect or inspect missed delivery.
