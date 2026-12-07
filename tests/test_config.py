from pathlib import Path

import pytest

from smeargle.config import Settings

CONTACT = "test@example.org"


def test_from_env_defaults():
    s = Settings.from_env({"CRAWLER_CONTACT": CONTACT})
    assert s.crawl_delay_seconds == 5.0
    assert s.crawler_contact == CONTACT
    assert s.data_dir == Path("./data")
    assert s.key_file == Path("./data") / "keys.json"
    assert s.public_url is None
    assert s.allowed_hosts == ["localhost:*", "127.0.0.1:*"]
    assert s.rate_limit_per_minute == 60


def test_overrides():
    s = Settings.from_env({
        "CRAWLER_CONTACT": CONTACT,
        "CRAWL_DELAY_SECONDS": "7.5",
        "SMEARGLE_DATA_DIR": "/x",
        "SMEARGLE_KEY_FILE": "/k.json",
        "PUBLIC_URL": "https://example.invalid",
        "ALLOWED_HOSTS": "a.invalid, b.invalid:*",
        "RATE_LIMIT_PER_MINUTE": "10",
    })
    assert s.crawl_delay_seconds == 7.5
    assert s.data_dir == Path("/x")
    assert s.key_file == Path("/k.json")
    assert s.public_url == "https://example.invalid"
    assert s.allowed_hosts == ["a.invalid", "b.invalid:*"]
    assert s.rate_limit_per_minute == 10


@pytest.mark.parametrize("env", [{}, {"CRAWLER_CONTACT": "  "}])
def test_missing_crawler_contact_raises(env):
    with pytest.raises(ValueError, match="CRAWLER_CONTACT"):
        Settings.from_env(env)


def test_crawl_delay_below_five_rejected():
    with pytest.raises(ValueError, match="CRAWL_DELAY_SECONDS"):
        Settings.from_env({"CRAWLER_CONTACT": CONTACT, "CRAWL_DELAY_SECONDS": "2"})


def test_rate_limit_must_be_positive():
    import pytest as _pt
    from smeargle.config import Settings as _S
    for bad in ("0", "-5"):
        with _pt.raises(ValueError):
            _S.from_env({"CRAWLER_CONTACT": "x", "RATE_LIMIT_PER_MINUTE": bad})


@pytest.mark.parametrize("bad", [
    "operator@example.invalid", "someone@host.invalid", "https://example.invalid/me",
    "OPERATOR@EXAMPLE.INVALID", "no-address-at-all",
])
def test_placeholder_or_malformed_contact_rejected_when_crawling(bad):
    env = {"CRAWLER_CONTACT": bad}
    with pytest.raises(ValueError, match="CRAWLER_CONTACT"):
        Settings.from_env(env)
    Settings.from_env(env, require_contact=False)  # the server never crawls


@pytest.mark.parametrize("good", ["ops@example.org", "https://example.org/contact"])
def test_real_contact_forms_accepted(good):
    assert Settings.from_env({"CRAWLER_CONTACT": good}).crawler_contact == good
