import pytest


@pytest.fixture(autouse=True)
def _no_smtp_from_environment(monkeypatch):
    """No test may ever pick up real mail settings from the developer's environment."""
    for name in ("HOST", "PORT", "USER", "PASSWORD", "FROM", "FROM_NAME", "TO"):
        monkeypatch.delenv(f"SMEARGLE_SMTP_{name}", raising=False)
    monkeypatch.delenv("SMEARGLE_STATUS_URL", raising=False)
