"""Locust users share the same HTTP behavior across engines."""

from dataclasses import dataclass
from itertools import count
from random import Random
from uuid import NAMESPACE_URL, uuid5

from locust import HttpUser, task

BUSINESS_REJECTIONS = {"bid_too_low", "auction_closed"}


@dataclass
class Workload:
    seed: int
    ids: list[str]
    tokens: list[str]
    first_slot: int = 0

    def __post_init__(self):
        self.slots = count(self.first_slot)


class Bidder(HttpUser):
    def on_start(self):
        source = self.environment.auction_workload
        self.slot = next(source.slots)
        self.seed = source.seed
        self.random = Random(source.seed + self.slot * 9179)
        self.auctions = source.ids
        self.headers = {"Authorization": f"Bearer {source.tokens[(self.slot - source.first_slot) % len(source.tokens)]}"}
        self.iterations = count()

    def wait_time(self):
        return self.random.uniform(0.05, 0.25)

    @task
    def read_and_bid(self):
        auction_id = self.random.choice(self.auctions)
        base = f"/api/auctions/{auction_id}"
        context = {"auction_id": auction_id}
        samples = getattr(self.environment, "experiment_samples", None)
        if samples is not None:
            samples.request_started("get")
        snapshot = self.client.get(base, name="/api/auctions/:id", context=context)
        if snapshot.status_code != 200:
            return
        view = snapshot.json()
        increment = view["minimum_increment_cents"]
        cents = view["current_price_cents"] + increment * self.random.randint(1, 4)
        if self.random.random() < 0.1:
            cents = view["current_price_cents"]
        request_id = str(uuid5(NAMESPACE_URL, f"{self.seed}:{self.slot}:{next(self.iterations)}"))

        if samples is not None:
            samples.request_started("post")
        with self.client.post(
            f"{base}/bid", name="/api/auctions/:id/bid",
            headers=self.headers, json={"amount_cents": cents, "request_id": request_id},
            catch_response=True, context=context,
        ) as response:
            try:
                payload = response.json()
            except ValueError:
                payload = {}
            response.request_meta["context"].update(payload)
            if response.status_code == 200 and payload.get("outcome") == "accepted":
                response.success()
            elif response.status_code == 409 and payload.get("outcome") in BUSINESS_REJECTIONS:
                response.success()
            else:
                response.failure(f"Unexpected bid response: {response.status_code} {payload.get('outcome')}")
