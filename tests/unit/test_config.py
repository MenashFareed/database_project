import pytest

from app.config import Settings


@pytest.mark.parametrize("engine", ["redis", "postgres"])
@pytest.mark.parametrize("event_mode", ["streams", "pubsub"])
def test_engine_and_event_mode_are_independent_settings(monkeypatch, engine, event_mode):
    monkeypatch.setenv("BIDDING_ENGINE", engine)
    monkeypatch.setenv("EVENT_MODE", event_mode)
    settings = Settings()
    assert settings.bidding_engine == engine
    assert settings.event_mode == event_mode


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("BIDDING_ENGINE", "sqlite"),
        ("EVENT_MODE", "poll"),
        ("APP_MODE", "production"),
        ("REDIS_PERSISTENCE", "unspecified"),
        ("POOL_SIZE", "0"),
        ("POOL_SIZE", "97"),
    ],
)
def test_invalid_settings_fail_early(monkeypatch, variable, value):
    monkeypatch.setenv(variable, value)
    with pytest.raises(ValueError, match=variable):
        Settings()
