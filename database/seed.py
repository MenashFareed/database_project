"""Run schema migrations and populate the local synthetic auction datasets."""

from argparse import ArgumentParser, Namespace
import asyncio
from hashlib import sha256
import os
from pathlib import Path
from random import Random
from time import time_ns
from uuid import NAMESPACE_URL, uuid5

from psycopg_pool import AsyncConnectionPool

from app.config import Settings
from app.database import open_pool, open_redis
from app.engines.postgres_engine import PostgresEngine

NAMESPACE = uuid5(NAMESPACE_URL, "https://auctionlab.local/synthetic-data")
MIGRATION_PATH = Path(__file__).with_name("migrations")
MIGRATION_LOCK = 2140778194

DEMO_ITEMS = (
    ("Fujifilm X100V", "Photography", "Compact mirrorless camera with a fixed 23 mm lens."),
    ("Studio Monitor Headphones", "Audio", "Closed-back studio headphones with an extra cable."),
    ("Vintage Running Sneakers", "Fashion", "Retro road running trainers, size 9."),
    ("Stainless Steel Field Watch", "Collectibles", "Brushed stainless steel case with a canvas strap."),
    ("Direct Drive Turntable", "Audio", "Manual record player with a dust cover and fitted stylus."),
    ("Portable Gaming Console", "Electronics", "Handheld gaming system with its charging dock."),
    ("Arc Floor Lamp", "Home", "Tall floor lamp with a brushed metal shade and weighted base."),
    ("Carbon Road Bike", "Sports", "Carbon road frame with a compact group set and rim brakes."),
)

CATALOG_CATEGORIES = (
    "Photography", "Audio", "Fashion", "Collectibles", "Electronics", "Home", "Sports",
)
DEMO_STARTING_PRICES = (54000, 8500, 4600, 13200, 15000, 11900, 5400, 48000)


def identifier(name: str) -> str:
    return str(uuid5(NAMESPACE, name))


def users(bidder_count: int = 499) -> list[tuple[str, str, str, str]]:
    if not 1 <= bidder_count <= 1000:
        raise ValueError("bidder_count must be between 1 and 1000")
    records = [(identifier("demo_admin"), "Demo Admin", "demo_admin", "admin")]
    for number in range(1, bidder_count + 1):
        username = f"bidder_{number:03d}"
        records.append((identifier(username), f"Demo Bidder {number:03d}", username, "bidder"))
    return records


def catalog() -> list[tuple[str, str, str, str]]:
    records = [
        (identifier(f"catalog:{index}"), name, description, category)
        for index, (name, category, description) in enumerate(DEMO_ITEMS)
    ]
    for index in range(len(records), 100):
        category = CATALOG_CATEGORIES[index % len(CATALOG_CATEGORIES)]
        records.append((
            identifier(f"catalog:{index}"),
            f"{category} Lot {index + 1:03d}",
            f"Synthetic {category.lower()} item for auction scenarios.",
            category,
        ))
    return records


async def migrate(pool: AsyncConnectionPool) -> None:
    # Serialize initializers. Record a migration only if its statements commit.
    async with pool.connection() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK,))
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version text PRIMARY KEY,
                checksum text NOT NULL,
                applied_at timestamptz NOT NULL DEFAULT clock_timestamp()
            )
        """)
        cursor = await conn.execute("SELECT version, checksum FROM schema_migrations")
        applied = {row["version"]: row["checksum"] for row in await cursor.fetchall()}
        migrations = sorted(MIGRATION_PATH.glob("[0-9]*.sql"))
        if not migrations:
            raise RuntimeError(f"No migrations in {MIGRATION_PATH}")
        for migration in migrations:
            content = migration.read_text(encoding="utf-8")
            digest = sha256(content.encode("utf-8")).hexdigest()
            if migration.name in applied:
                if applied[migration.name] != digest:
                    raise RuntimeError(f"Applied migration changed: {migration.name}")
                continue
            await conn.execute(content, prepare=False)
            await conn.execute(
                "INSERT INTO schema_migrations (version, checksum) VALUES (%s, %s)",
                (migration.name, digest),
            )
            print(f"Applied migration {migration.name}", flush=True)


async def seed_catalog(pool: AsyncConnectionPool, bidder_count: int = 499) -> None:
    async with pool.connection() as conn, conn.transaction(), conn.cursor() as cursor:
        await cursor.executemany(
            """
            INSERT INTO users (id, name, username, role) VALUES (%s, %s, %s, %s)
            ON CONFLICT (id) DO NOTHING
            """,
            users(bidder_count),
        )
        await cursor.executemany(
            """
            INSERT INTO items (id, name, description, category, is_catalog)
            VALUES (%s, %s, %s, %s, true)
            ON CONFLICT (id) DO NOTHING
            """,
            catalog(),
        )
    print("Synthetic users and catalog ready", flush=True)


async def seed_auctions(settings: Settings, pool: AsyncConnectionPool, args: Namespace) -> None:
    seed_rng = Random(args.seed)
    client = None
    try:
        if settings.bidding_engine == "redis":
            from app.engines.redis_engine import RedisEngine

            client = await open_redis(settings)
            engine = RedisEngine(pool, client, settings.event_mode)
        else:
            engine = PostgresEngine(pool)
        demo = args.profile == "demo"
        duration_seconds = args.duration_seconds or (1800 if demo else 21600)
        now_ms = time_ns() // 1_000_000
        dataset = "demo" if demo else f"benchmark:{args.dataset}:{args.seed}"
        items = catalog()[:len(DEMO_ITEMS)] if demo else catalog()
        for index, (item_id, _, _, _) in enumerate(items):
            # Scope UUIDs by engine so switching modes never changes the
            # authoritative store for an active auction.
            auction_id = identifier(f"{settings.bidding_engine}:{dataset}:{index}")
            starting_price = DEMO_STARTING_PRICES[index] if demo else seed_rng.randint(20, 250) * 100
            increment = max(100, (starting_price // 5000) * 100)
            offset_seconds = index * 240 if demo else 0
            await engine.create({
                "id": auction_id,
                "item_id": item_id,
                "creator_id": identifier("demo_admin"),
                "starting_price_cents": starting_price,
                "minimum_increment_cents": increment,
                "deadline_ms": now_ms + (duration_seconds + offset_seconds) * 1000,
            })
        print(f"Ensured {len(items)} {args.profile} auctions for {settings.bidding_engine}", flush=True)
    finally:
        if client is not None:
            await client.aclose()


async def initialize(args: Namespace) -> None:
    settings = Settings()
    pool = await open_pool(settings)
    try:
        await migrate(pool)
        if args.migrate_only:
            return
        await seed_catalog(pool, args.bidder_count)
        seed_demo = os.getenv("SEED_DEMO_AUCTIONS", "1") == "1"
        if not args.no_auctions and (args.profile == "benchmark" or seed_demo):
            await seed_auctions(settings, pool, args)
    finally:
        await pool.close()


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("demo", "benchmark"), default="demo")
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--dataset", default="default", help="Independent benchmark dataset label")
    parser.add_argument("--duration-seconds", type=int, help="Configure new auction deadlines")
    parser.add_argument("--migrate-only", action="store_true")
    parser.add_argument("--no-auctions", action="store_true")
    parser.add_argument("--bidder-count", type=int, default=os.getenv("SEED_BIDDER_COUNT", "499"))
    args = parser.parse_args()
    if not 1 <= args.bidder_count <= 1000:
        parser.error("--bidder-count must be between 1 and 1000")
    if args.duration_seconds is not None and args.duration_seconds < 1:
        parser.error("--duration-seconds must be positive")
    asyncio.run(initialize(args))


if __name__ == "__main__":
    main()
