"""Run closed-loop steady traffic or periodic shifts between low and peak load."""

from dataclasses import dataclass

from locust import LoadTestShape


@dataclass(frozen=True)
class Traffic:
    clients: int
    pattern: str
    cycle_seconds: float = 12

    def users_at(self, elapsed):
        if self.pattern == "burst" and elapsed % self.cycle_seconds < self.cycle_seconds / 2:
            return max(1, self.clients // 4)
        return self.clients

    @property
    def spawn_rate(self):
        return max(10, self.clients * 2)


class BurstTraffic(LoadTestShape):
    """Interactive Locust shape, also represented by Traffic in the batch runner."""

    def tick(self):
        shape = Traffic(getattr(self.runner.environment.parsed_options, "num_users", None) or 50, "burst")
        return shape.users_at(self.get_run_time()), shape.spawn_rate
