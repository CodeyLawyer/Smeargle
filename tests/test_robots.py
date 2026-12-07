"""RFC 9309 matcher (wildcards, longest match) and the digest gate between runs."""
import pytest

from smeargle import robots
from smeargle.robots import RobotsRules, acknowledge, diff_summary, make_gate
from smeargle.store import Store

AGENT = "SmeargleBot"


def rules(text):
    return RobotsRules(text, AGENT)


@pytest.mark.parametrize("rule,path,allowed", [
    ("/*loeschungsverfahren*", "/de/x/loeschungsverfahren/a.pdf", False),
    ("/*loeschungsverfahren*", "/de/x/anderes/a.pdf", True),
    ("/index.php?eID=*", "/index.php?eID=tx_x", False),
    ("/index.php?eID=*", "/index.php?id=3", True),
    ("/*.pdf$", "/a/b.pdf", False),
    ("/*.pdf$", "/a/b.pdf?x=1", True),
    ("/*.pdf$", "/a/b.html", True),
    ("/private/", "/private/x", False),
    ("/private/", "/privat", True),
    ("/a*b*c", "/aXbYc", False),
    ("/a*b*c", "/aXbY", True),
])
def test_wildcard_and_anchor(rule, path, allowed):
    assert rules(f"User-agent: *\nDisallow: {rule}\n").allowed(f"https://www.ige.ch{path}") is allowed


def test_longest_match_wins_and_allow_beats_disallow_on_tie():
    txt = "User-agent: *\nDisallow: /a/\nAllow: /a/b/\n"
    assert not rules(txt).allowed("/a/x")
    assert rules(txt).allowed("/a/b/x")
    tie = "User-agent: *\nAllow: /a\nDisallow: /a\n"
    assert rules(tie).allowed("/a")
    # order does not matter
    tie2 = "User-agent: *\nDisallow: /a\nAllow: /a\n"
    assert rules(tie2).allowed("/a")


def test_empty_disallow_allows_everything():
    assert rules("User-agent: *\nDisallow:\n").allowed("/anything")


def test_specific_group_wins_over_star_and_is_not_merged_with_it():
    txt = "User-agent: *\nDisallow: /\n\nUser-agent: SmeargleBot\nDisallow: /blocked/\n"
    r = rules(txt)
    assert r.allowed("/ok")
    assert not r.allowed("/blocked/x")


def test_star_group_applies_without_specific_group():
    assert not rules("User-agent: other\nDisallow:\n\nUser-agent: *\nDisallow: /x\n").allowed("/x")


def test_groups_with_several_agents_and_split_groups_merge():
    txt = (
        "User-agent: foo\nUser-agent: smeargleBOT\nDisallow: /a\n\n"
        "User-agent: SmeargleBot\nDisallow: /b\n"
    )
    r = rules(txt)
    assert not r.allowed("/a") and not r.allowed("/b") and r.allowed("/c")


def test_comments_case_and_percent_encoding():
    txt = "USER-AGENT: *  # all\nDISALLOW: /x%2Dy # c\n"
    assert not rules(txt).allowed("/x-y")


def test_robots_txt_itself_is_always_allowed():
    assert rules("User-agent: *\nDisallow: /\n").allowed("https://www.ige.ch/robots.txt")


def test_no_rules_allows():
    assert rules("").allowed("/x")


# ---- gate -----------------------------------------------------------------------------------


class Boom(Exception):
    pass


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "t.db")
    yield s
    s.close()


def test_first_sight_stores_digest(store):
    gate = make_gate(store, Boom)
    gate("h", robots.digest_of(b"A"), b"A")
    assert store.get_meta("robots_digest:h") == robots.digest_of(b"A")
    gate("h", robots.digest_of(b"A"), b"A")  # same: fine


def test_change_raises_flags_and_keeps_old_digest(store):
    gate = make_gate(store, Boom)
    gate("h", robots.digest_of(b"A\n"), b"A\n")
    with pytest.raises(Boom, match="ack-robots"):
        gate("h", robots.digest_of(b"A\nB\n"), b"A\nB\n")
    assert store.get_meta("robots_digest:h") == robots.digest_of(b"A\n")
    assert "h" in store.meta_with_prefix("robots_changed:")


def test_acknowledge_stores_new_digest_and_summarises(store):
    gate = make_gate(store, Boom)
    gate("h", robots.digest_of(b"User-agent: *\nDisallow: /a\n"), b"User-agent: *\nDisallow: /a\n")
    new = b"User-agent: *\nDisallow: /a\nDisallow: /*neu*\n"
    with pytest.raises(Boom):
        gate("h", robots.digest_of(new), new)
    lines = acknowledge(store, "h", new)
    assert lines == ["+ Disallow: /*neu*"]
    assert store.meta_with_prefix("robots_changed:") == {}
    gate("h", robots.digest_of(new), new)  # accepted now


def test_diff_summary_is_capped():
    new = ("x\n" * 100).encode()
    out = diff_summary(b"", new)
    assert len(out) == 31 and out[-1].startswith("...")


# ---- R1: product token equality ----------------------------------------------------------


def test_substring_user_agents_do_not_select_our_group():
    for ua in ("bot", "e", "le", "smeargle", "smearglebo"):
        txt = f"User-agent: *\nDisallow: /\n\nUser-agent: {ua}\nAllow: /\n"
        assert not rules(txt).allowed("/x"), ua


def test_product_token_with_version_selects_our_group():
    txt = "User-agent: *\nDisallow: /\n\nUser-agent: SmeargleBot/1.0\nAllow: /\n"
    assert rules(txt).allowed("/x")
    txt2 = "User-agent: *\nAllow: /\n\nUser-agent: smeargleBOT/2\nDisallow: /priv\n"
    assert not rules(txt2).allowed("/priv/a") and rules(txt2).allowed("/ok")


# ---- R2: no ReDoS; minor: %2A / %24 are literals, `$` anchors only at the end --------------


def test_many_stars_finish_fast():
    import time

    txt = "User-agent: *\nDisallow: /" + "*" * 50 + "Q\nDisallow: /a*a*a*a*a*a*a*a*a*a*b\n"
    url = "https://www.ige.ch/" + "a" * 3000
    t = time.perf_counter()
    assert rules(txt).allowed(url)
    assert time.perf_counter() - t < 0.5


def test_pattern_with_stars_still_matches_after_collapse():
    assert not rules("User-agent: *\nDisallow: /a***b\n").allowed("/aXXb")


def test_huge_rule_and_body_are_capped():
    big = "User-agent: *\nDisallow: /" + "x" * 100_000 + "\n"
    assert rules(big).allowed("/y")  # does not blow up


def test_percent_encoded_star_and_dollar_are_literals():
    r = rules("User-agent: *\nDisallow: /a%2Ab\nDisallow: /c%24\n")
    assert not r.allowed("/a*b") and r.allowed("/aZZb")
    assert not r.allowed("/c$") and r.allowed("/c") and r.allowed("/cd")


def test_dollar_only_anchors_at_the_end():
    r = rules("User-agent: *\nDisallow: /a$b\nDisallow: /*.pdf$\n")
    assert not r.allowed("/a$b") and r.allowed("/a")
    assert r.allowed("/x.pdf%0A")  # trailing newline is not "end"
    assert not r.allowed("/x.pdf")
