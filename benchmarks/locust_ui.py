"""Optional interactive load generator for the running local demo."""

from locust import events

from benchmarks.lab import AuctionClient
from benchmarks.locustfile import Bidder as Bidder, Workload


@events.test_start.add_listener
def prepare_workload(environment, **_unused):
    with AuctionClient(environment.host) as client:
        auctions = client.http.get("/api/auctions", params={"status": "open"}).raise_for_status().json()
        if not auctions:
            raise RuntimeError("Create an open demo auction before starting interactive load")
        tokens = [client.login(f"bidder_{index:03}") for index in range(1, 251)]
        environment.auction_workload = Workload(35127, [auction["id"] for auction in auctions], tokens)
