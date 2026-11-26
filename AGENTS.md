# AuctionLab development

AuctionLab compares Redis 7.4 and PostgreSQL 16 under concurrent synthetic bidding. Read docs/project-proposal.pdf and docs/IMPLEMENTATION_STATUS.md before changing experiment semantics.

- Preserve identical HTTP contracts, request scopes, currency limits, minimum increments, and database-clock deadline checks across engines.
- Keep PostgreSQL baseline bidding and event delivery independent of Redis. Redis owns live Redis auction state, while PostgreSQL holds catalog data and the asynchronous archive.
- Commit SQL before broadcasting or acknowledging Stream records. Verify duplicate records and protect against Redis restart or inconsistent history.
- Use fresh isolated datasets for experiments. Record actual settings, seeds, timings, failures, and limitations. Never commit fabricated or oversized results.
- Verify behavior with real database containers. Keep local credentials and generated artifacts out of Git.
- Docker Compose is the Windows-portable entry point. Use the existing checkout in cloud tasks.
