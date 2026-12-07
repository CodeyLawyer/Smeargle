from pathlib import Path

import httpx
import pytest

from smeargle.fetch import RobotsDisallowed
from smeargle.ingest import ingest_loeschung
from smeargle.store import Store

FIX = Path(__file__).parent / "fixtures"
BASE = "https://www.ige.ch"
LIST_URL = BASE + "/de/loeschungen"
DIR = BASE + "/fileadmin/x/loeschungsverfahren/"


def link(name, label, extra=""):
    return f'<a href="/fileadmin/x/loeschungsverfahren/{name}.pdf">{label}</a>{extra}'


class FakeClient:
    def __init__(self, pages):
        self.pages = pages  # url -> (status, bytes) | Exception
        self.calls = []

    def get(self, url):
        self.calls.append(url)
        v = self.pages[url]
        if isinstance(v, Exception):
            return_exc = v
            raise return_exc
        status, content = v
        return httpx.Response(status, content=content)

    def pdf_calls(self):
        return [c for c in self.calls if c.endswith(".pdf")]


def html(*links):
    return "<html><body>" + "<p>".join(links) + "</body></html>"


def make(links, pdfs):
    pages = {LIST_URL: (200, html(*links).encode())}
    pages.update(pdfs)
    return FakeClient(pages)


DE = (FIX / "entscheid_de.pdf").read_bytes()
FR = (FIX / "entscheid_fr.pdf").read_bytes()
IT = (FIX / "entscheid_it.pdf").read_bytes()
EMPTY = (FIX / "artificial_empty.pdf").read_bytes()


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()


def two_docs():
    links = [
        link("Entscheid_Nr._200001_01.02.2026_Deutsch", "Entscheid Nr. 200001 01.02.2026 Deutsch"),
        link("Decision_n__200002_02.02.2026_Francais", "Décision n° 200002 02.02.2026 Français"),
    ]
    pdfs = {DIR + "Entscheid_Nr._200001_01.02.2026_Deutsch.pdf": (200, DE),
            DIR + "Decision_n__200002_02.02.2026_Francais.pdf": (200, FR)}
    return links, pdfs


def test_first_run_creates_documents_and_baseline(store):
    links, pdfs = two_docs()
    rep = ingest_loeschung(make(links, pdfs), store, list_url=LIST_URL)
    assert (rep.new, rep.changed, rep.unchanged, rep.no_text, rep.errors) == (2, 0, 0, 0, [])
    d = store.get_document("loeschung-200001")
    assert d.kind == "decision" and d.type == "Löschung" and d.date == "2026-02-01"
    assert d.source_url == DIR + "Entscheid_Nr._200001_01.02.2026_Deutsch.pdf"
    assert store.search("Sachverhalt")
    assert store.updates_since("2000-01-01") == []  # first run is not news


def test_new_doc_after_baseline_is_news(store):
    links, pdfs = two_docs()
    ingest_loeschung(make(links[:1], pdfs), store, list_url=LIST_URL)
    ingest_loeschung(make(links, pdfs), store, list_url=LIST_URL)
    assert [d.id for d in store.updates_since("2000-01-01")] == ["loeschung-200002"]


def test_capped_first_run_baseline_and_later_news(store):
    links, pdfs = two_docs()
    rep = ingest_loeschung(make(links, pdfs), store, list_url=LIST_URL, max_new=1)
    assert rep.new == 1
    ingest_loeschung(make(links, pdfs), store, list_url=LIST_URL)
    assert store.get_document("loeschung-200002") is not None
    assert store.updates_since("2000-01-01") == []  # backfill completed, still not news


def test_second_run_fetches_no_pdfs(store):
    links, pdfs = two_docs()
    ingest_loeschung(make(links, pdfs), store, list_url=LIST_URL)
    c = make(links, pdfs)
    rep = ingest_loeschung(c, store, list_url=LIST_URL)
    assert (rep.new, rep.changed, rep.unchanged) == (0, 0, 2)
    assert c.pdf_calls() == []


def test_status_change_marks_changed(store):
    links, pdfs = two_docs()
    ingest_loeschung(make(links, pdfs), store, list_url=LIST_URL)
    links2 = [links[0].replace("</a>", "</a> noch nicht rechtskräftig"), links[1]]
    c = make(links2, pdfs)
    rep = ingest_loeschung(c, store, list_url=LIST_URL)
    assert (rep.new, rep.changed, rep.unchanged) == (0, 1, 1)
    assert len(c.pdf_calls()) == 1
    assert store.get_document("loeschung-200001").rechtskraft == "nicht_rechtskraeftig"


def test_scanned_pdf_recorded_no_text_not_indexed(store):
    links = [link("Entscheid_Nr._200003_01.02.2026_Deutsch", "Entscheid Nr. 200003 01.02.2026 Deutsch")]
    pdfs = {DIR + "Entscheid_Nr._200003_01.02.2026_Deutsch.pdf": (200, EMPTY)}
    rep = ingest_loeschung(make(links, pdfs), store, list_url=LIST_URL)
    assert (rep.new, rep.no_text) == (1, 1)
    d = store.get_document("loeschung-200003")
    assert d.status == "no_text" and d.language == "unknown"
    assert store.count_sections("loeschung-200003") == 0


def test_one_failing_pdf_does_not_abort_run(store):
    links, pdfs = two_docs()
    bad = link("Entscheid_Nr._200004_03.02.2026_Deutsch", "Entscheid Nr. 200004 03.02.2026 Deutsch")
    bad2 = link("Entscheid_Nr._200005_04.02.2026_Deutsch", "Entscheid Nr. 200005 04.02.2026 Deutsch")
    bad3 = link("Entscheid_Nr._200006_05.02.2026_Deutsch", "Entscheid Nr. 200006 05.02.2026 Deutsch")
    pdfs[DIR + "Entscheid_Nr._200004_03.02.2026_Deutsch.pdf"] = (404, b"")
    pdfs[DIR + "Entscheid_Nr._200005_04.02.2026_Deutsch.pdf"] = RobotsDisallowed("x")
    pdfs[DIR + "Entscheid_Nr._200006_05.02.2026_Deutsch.pdf"] = RuntimeError("boom")
    rep = ingest_loeschung(make([bad, bad2, bad3, *links], pdfs), store, list_url=LIST_URL)
    assert rep.new == 2 and len(rep.errors) == 3
    assert store.get_document("loeschung-200004") is None


def test_language_from_text_overrides_folder(store):
    # German PDF listed with a French label
    links = [link("Decision_n__200007_01.02.2026_Francais", "Décision n° 200007 01.02.2026 Français")]
    pdfs = {DIR + "Decision_n__200007_01.02.2026_Francais.pdf": (200, DE)}
    ingest_loeschung(make(links, pdfs), store, list_url=LIST_URL)
    assert store.get_document("loeschung-200007").language == "de"


@pytest.mark.parametrize("pdf,lang,label", [(FR, "fr", "Deutsch"), (IT, "it", "Deutsch"), (DE, "de", "Italiano")])
def test_language_fr_it_from_text(store, pdf, lang, label):
    links = [link("Entscheid_Nr._200010_01.02.2026_" + label, f"Entscheid Nr. 200010 01.02.2026 {label}")]
    pdfs = {DIR + f"Entscheid_Nr._200010_01.02.2026_{label}.pdf": (200, pdf)}
    ingest_loeschung(make(links, pdfs), store, list_url=LIST_URL)
    assert store.get_document("loeschung-200010").language == lang


def test_multi_number_pdf_fetched_once(store):
    links = [link("Entscheid_Nr._200008_200009_01.02.2026_Deutsch", "Entscheid Nr. 200008 200009 01.02.2026")]
    pdfs = {DIR + "Entscheid_Nr._200008_200009_01.02.2026_Deutsch.pdf": (200, DE)}
    c = make(links, pdfs)
    rep = ingest_loeschung(c, store, list_url=LIST_URL)
    assert rep.new == 2 and len(c.pdf_calls()) == 1
    assert store.get_raw_text("loeschung-200008") == store.get_raw_text("loeschung-200009")


def test_list_failure_reports_error(store):
    c = FakeClient({LIST_URL: (503, b"")})
    rep = ingest_loeschung(c, store, list_url=LIST_URL)
    assert rep.errors and rep.new == 0
    assert store.updates_since("2000-01-01") == []


NAME = "Entscheid_Nr._{n}_{d}_Deutsch"


def one(n, d, extra=""):
    name = NAME.format(n=n, d=d)
    return link(name, f"Entscheid Nr. {n} {d} Deutsch", extra), DIR + name + ".pdf"


def test_date_change_marks_changed(store):
    l1, u1 = one("200020", "01.02.2026")
    ingest_loeschung(make([l1], {u1: (200, DE)}), store, list_url=LIST_URL)
    l2, u2 = one("200020", "05.03.2026")
    c = make([l2], {u2: (200, FR)})
    rep = ingest_loeschung(c, store, list_url=LIST_URL)
    assert rep.changed == 1 and len(c.pdf_calls()) == 1
    assert store.get_document("loeschung-200020").date == "2026-03-05"


def test_url_change_marks_changed(store):
    l1, u1 = one("200021", "01.02.2026")
    ingest_loeschung(make([l1], {u1: (200, DE)}), store, list_url=LIST_URL)
    name = "Entscheid_Nr._200021_01.02.2026_Neu"
    l2 = link(name, "Entscheid Nr. 200021 01.02.2026 Deutsch")
    rep = ingest_loeschung(make([l2], {DIR + name + ".pdf": (200, DE)}), store, list_url=LIST_URL)
    assert rep.changed == 1


def test_hidden_stays_hidden_after_reingest(store):
    l1, u1 = one("200022", "01.02.2026")
    ingest_loeschung(make([l1], {u1: (200, DE)}), store, list_url=LIST_URL)
    store.set_hidden("loeschung-200022", True)
    c = make([l1], {u1: (200, DE)})
    rep = ingest_loeschung(c, store, list_url=LIST_URL)
    assert rep.unchanged == 1 and c.pdf_calls() == []
    l2, u2 = one("200022", "09.03.2026")
    ingest_loeschung(make([l2], {u2: (200, FR)}), store, list_url=LIST_URL)
    assert store.get_document("loeschung-200022") is None
    assert store.get_document("loeschung-200022", include_hidden=True).date == "2026-03-09"


def test_duplicate_number_older_kept_as_version(store):
    old, uo = one("200023", "01.02.2026")
    new, un = one("200023", "05.03.2026")
    # newest listed first on purpose
    c = make([new, old], {uo: (200, DE), un: (200, FR)})
    rep = ingest_loeschung(c, store, list_url=LIST_URL)
    assert (rep.new, rep.changed) == (1, 0)
    assert len(c.pdf_calls()) == 2
    d = store.get_document("loeschung-200023")
    assert d.date == "2026-03-05" and d.source_url == un and d.language == "fr"
    assert store.count_versions("loeschung-200023") == 1
    # second run: nothing fetched, older entry does not regress the document
    c2 = make([new, old], {uo: (200, DE), un: (200, FR)})
    rep2 = ingest_loeschung(c2, store, list_url=LIST_URL)
    assert c2.pdf_calls() == [] and rep2.unchanged == 1 and rep2.changed == 0
    assert store.get_document("loeschung-200023").date == "2026-03-05"


def test_empty_run_sets_no_baseline(store):
    rep = ingest_loeschung(make([], {}), store, list_url=LIST_URL)
    assert rep.new == 0 and not store.has_baseline("decision:Löschung")
    bad, ub = one("200024", "01.02.2026")
    ingest_loeschung(make([bad], {ub: (404, b"")}), store, list_url=LIST_URL)
    assert not store.has_baseline("decision:Löschung")


def test_backfill_sequence(store):
    src = "decision:Löschung"
    links, pdfs = two_docs()
    l3, u3 = one("200030", "03.02.2026")
    pdfs[u3] = (200, DE)
    links.append(l3)
    ingest_loeschung(make(links, pdfs), store, list_url=LIST_URL, max_new=1)
    assert store.has_baseline(src) and store.get_meta("backfill:" + src) is not None
    ingest_loeschung(make(links, pdfs), store, list_url=LIST_URL, max_new=1)
    assert store.get_meta("backfill:" + src) is not None
    rep = ingest_loeschung(make(links, pdfs), store, list_url=LIST_URL, max_new=1)
    assert rep.new == 1 and store.get_meta("backfill:" + src) is None  # nothing skipped any more
    rep = ingest_loeschung(make(links, pdfs), store, list_url=LIST_URL, max_new=1)
    assert rep.unchanged == 3
    assert store.updates_since("2000-01-01") == []  # backfill is not news
    l4, u4 = one("200031", "04.02.2026")
    ingest_loeschung(make(links + [l4], {**pdfs, u4: (200, DE)}), store, list_url=LIST_URL)
    assert [d.id for d in store.updates_since("2000-01-01")] == ["loeschung-200031"]


def test_permanent_error_does_not_keep_backfill_open(store):
    src = "decision:Löschung"
    links, pdfs = two_docs()
    l3, u3 = one("200032", "03.02.2026")
    links.append(l3)
    pdfs[u3] = (500, b"")
    rep = ingest_loeschung(make(links, pdfs), store, list_url=LIST_URL)
    assert rep.errors and store.has_baseline(src)
    assert store.get_meta("backfill:" + src) is None


def test_same_date_duplicates_last_in_list_wins_and_is_stable(store):
    n, d = "200050", "01.02.2026"
    de_l, de_u = one(n, d)
    fr_name = "Decision_n__200050_01.02.2026_Francais"
    fr_l = link(fr_name, f"Décision n° {n} {d} Français")
    fr_u = DIR + fr_name + ".pdf"
    pdfs = {de_u: (200, DE), fr_u: (200, FR)}
    c1 = make([de_l, fr_l], pdfs)
    r1 = ingest_loeschung(c1, store, list_url=LIST_URL)
    assert (r1.new, r1.changed) == (1, 0) and c1.pdf_calls() == [fr_u]
    assert store.get_document("loeschung-200050").source_url == fr_u
    for _ in range(2):
        c = make([de_l, fr_l], pdfs)
        r = ingest_loeschung(c, store, list_url=LIST_URL)
        assert c.pdf_calls() == [] and r.changed == 0 and r.unchanged == 1
        assert store.count_versions("loeschung-200050") == 0


def test_title_mark_line_must_be_short_label_line():
    from smeargle.ingest import make_title
    nl = chr(10)
    body = "Marke " + "x" * 120 + nl + "IR-Marke Nr. 1 - Foo" + nl
    assert make_title("1", "01.02.2026", body).endswith(": IR-Marke Nr. 1 - Foo")
    long_only = "IR-Marke " + "x" * 120 + nl
    assert make_title("1", "01.02.2026", long_only) == "Löschungsentscheid 1 (01.02.2026)"
    assert make_title("1", None, "Die Marke ist bekannt." + nl) == "Löschungsentscheid 1"


def test_garbage_response_keeps_old_text(store):
    l1, u1 = one("200040", "01.02.2026")
    ingest_loeschung(make([l1], {u1: (200, DE)}), store, list_url=LIST_URL)
    l2 = l1.replace("</a>", "</a> noch nicht rechtskräftig")
    rep = ingest_loeschung(make([l2], {u1: (200, b"<html>error</html>")}), store, list_url=LIST_URL)
    assert rep.errors and rep.changed == 0 and rep.no_text == 0
    d = store.get_document("loeschung-200040")
    assert d.status == "ok" and d.rechtskraft is None
    assert store.count_sections("loeschung-200040") > 0


def test_title_short_and_informative(store):
    l1, u1 = one("100041", "01.02.2026")
    ingest_loeschung(make([l1], {u1: (200, DE)}), store, list_url=LIST_URL)
    t = store.get_document("loeschung-100041").title
    assert "100041" in t and len(t) <= 150 and "Jaguar" in t
    l2, u2 = one("200041", "01.02.2026")
    ingest_loeschung(make([l2], {u2: (200, EMPTY)}), store, list_url=LIST_URL)
    assert store.get_document("loeschung-200041").title == "Löschungsentscheid 200041 (01.02.2026)"


def test_last_run_recorded_after_run_not_after_list_failure(store):
    links, pdfs = two_docs()
    c = make(links, pdfs)
    assert store.get_meta("last_run:decision:Löschung") is None
    c.pages[LIST_URL] = (500, b"")
    ingest_loeschung(c, store, list_url=LIST_URL)
    assert store.get_meta("last_run:decision:Löschung") is None
    c.pages[LIST_URL] = (200, html(*links).encode())
    ingest_loeschung(c, store, list_url=LIST_URL)
    first = store.get_meta("last_run:decision:Löschung")
    assert first and first.endswith("Z")
    ingest_loeschung(c, store, list_url=LIST_URL)
    assert store.get_meta("last_run:decision:Löschung") >= first


def test_new_duplicate_pair_after_baseline_is_new_not_changed(store):
    import time
    from smeargle import queries
    l0, u0 = one("200030", "01.02.2026")
    ingest_loeschung(make([l0], {u0: (200, DE)}), store, list_url=LIST_URL)
    assert store.has_baseline("decision:Löschung")
    time.sleep(0.01)
    old, uo = one("200023", "01.02.2026")
    new, un = one("200023", "05.03.2026")
    ingest_loeschung(make([l0, new, old], {u0: (200, DE), uo: (200, DE), un: (200, FR)}),
                     store, list_url=LIST_URL)
    assert store.count_versions("loeschung-200023") == 1
    ups = {u["id"]: u["change"] for u in queries.list_updates(store)["updates"]}
    assert ups == {"loeschung-200023": "new"}


def test_empty_parsed_list_is_an_error_without_baseline(store):
    c = make([], {})
    rep = ingest_loeschung(c, store, list_url=LIST_URL)
    assert rep.errors and "0 entries" in rep.errors[0]
    assert store.errors_last_run("decision:Löschung") == 1
    assert not store.has_baseline("decision:Löschung")
    assert store.get_meta("crawler:source_finished:decision:Löschung") is None
    l1, u1 = one("200031", "01.02.2026")
    c = make([l1], {u1: (500, b"")})
    rep = ingest_loeschung(c, store, list_url=LIST_URL)
    assert len(rep.errors) == 1
    assert store.get_meta("errors_last_run:decision:Löschung") == "1"
    c = make([l1], {u1: (200, DE)})
    ingest_loeschung(c, store, list_url=LIST_URL)
    assert store.get_meta("errors_last_run:decision:Löschung") == "0"
