"""Widerspruchsentscheide (ph.ige.ch): hit list parsing, paginator flow and ingest rules.

All fixtures are synthetic (no real decision, no real party names); see fixtures/README.md.
"""
import re
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from smeargle import ph_search
from smeargle.fetch import FetchError
from smeargle.ingest import RunAborted, ingest_widerspruch
from smeargle.parse_lists import (
    parse_partial_response,
    parse_ph_paging,
    parse_viewstate,
    parse_widerspruch_rows,
)
from smeargle.store import Store
from tests.pdfmaker import make_pdf_pages

FIX = Path(__file__).parent / "fixtures"
PAGE = (FIX / "widerspruch_trefferliste_de.html").read_text(encoding="utf-8")
AJAX = (FIX / "widerspruch_seite2.xml").read_text(encoding="utf-8")
ACTION = "https://ph.ige.ch/ph/index.xhtml"
T = "phtoolForm:tabView:oppositionResults"

TEXT = {
    "de": [
        "Entscheid in der Widerspruchssache",
        "Die Widersprechende beantragt die Abweisung der Eintragung des angefochtenen Zeichens.",
        "Die Gegenpartei bestreitet die Verwechslungsgefahr zwischen den beiden Marken und die",
        "Gleichartigkeit der beanspruchten Waren, weshalb der Widerspruch gutgeheissen wird.",
        "Das Institut hat die Sache geprueft und entscheidet, dass die Marken nicht verwechselbar sind.",
    ],
    "fr": [
        "Decision dans la procedure d'opposition",
        "L'opposante demande le rejet de l'enregistrement de la marque contestee dans cette affaire.",
        "La partie adverse conteste le risque de confusion entre les deux marques et la similarite",
        "des produits revendiques, de sorte que l'opposition est admise par l'Institut federal.",
        "L'Institut a examine la cause et decide que les marques ne sont pas confondables entre elles.",
    ],
    "it": [
        "Decisione nella procedura di opposizione",
        "L'opponente chiede il rigetto della registrazione del marchio contestato in questa causa.",
        "La controparte contesta il rischio di confusione tra i due marchi e la somiglianza dei",
        "prodotti rivendicati, per cui l'opposizione viene accolta dall'Istituto federale.",
        "L'Istituto ha esaminato la causa e decide che i marchi non sono confondibili tra di loro.",
    ],
}


def pdf(lang="de", extra=""):
    return make_pdf_pages([TEXT[lang] + ([extra] if extra else [])])


EMPTY = (FIX / "artificial_empty.pdf").read_bytes()


# -- parsing --------------------------------------------------------------------


def test_parse_rows_from_fixture():
    rows = parse_widerspruch_rows(PAGE, ACTION)
    assert [r.number for r in rows] == ["900105", "900104", "900103", "900102"]
    r = rows[0]
    assert (r.date, r.language) == ("28.07.2026", "de")
    assert r.url.startswith("https://ph.ige.ch/ph/api/data/800105/")
    assert (r.attacker, r.defender) == ("MARKE-ALPHA", "Marke Beta")
    assert r.status_icon == "error" and rows[1].status_icon == "success" and rows[2].status_icon == "unknown"
    assert r.classes == "44 /// 44"
    assert "Wortmarke" in r.themes
    assert (rows[2].attacker, rows[2].defender) == ("", "")  # image marks: no text shown
    assert "Erhöhte" in rows[1].themes


def test_parse_rows_skips_rows_without_decision_link():
    html = (
        '<table><tr data-ri="0"><td>a</td><td>b</td><td></td><td>Entscheid-Nr. '
        '<a href="https://ph.ige.ch/other/x">1</a> (01.01.2020, DE)</td></tr></table>'
    )
    assert parse_widerspruch_rows(html, ACTION) == []
    assert parse_widerspruch_rows("", ACTION) == []
    assert parse_widerspruch_rows("<<<not html", ACTION) == []


def test_parse_paging_viewstate_and_partial_response():
    p = parse_ph_paging(PAGE)
    assert (p.total_hits, p.rows_per_page, p.total_pages) == (6, 4, 2)
    assert parse_viewstate(PAGE) == "1111111111111111111:2222222222222222222"
    assert parse_viewstate(AJAX) == "3333333333333333333:4444444444444444444"
    frags = parse_partial_response(AJAX)
    assert len(frags) == 1  # the ViewState update is not a fragment
    assert [r.number for r in parse_widerspruch_rows(frags[0], ACTION)] == ["900101", "900100"]
    assert parse_ph_paging("") == parse_ph_paging("nothing")


def test_build_search_form_like_a_browser():
    d = ph_search.build_search_form(PAGE, "FRENCH")
    assert d["phtoolForm"] == "phtoolForm"
    assert d["javax.faces.ViewState"] == "1111111111111111111:2222222222222222222"
    assert d[ph_search.LANGUAGE_FIELD] == "FRENCH"
    assert d["phtoolForm:tabView:textOptionOpposition"] == "REPRESENTATION"
    assert d["phtoolForm:tabView:j_idt196:0:oppositionDecisionBox_input"] == "on"
    assert "phtoolForm:tabView:j_idt196:2:oppositionDecisionBox_input" not in d  # unchecked
    assert d["phtoolForm:tabView:oppositionSearch"] == "Suchen"
    assert "phtoolForm:tabView:oppositionReset" not in d
    assert "phtoolForm:tabView:oppositionExport" not in d


def test_build_search_form_without_form_is_an_error():
    with pytest.raises(ph_search.PhSearchError):
        ph_search.build_search_form("<html></html>", "GERMAN")


# -- fake ph.ige.ch ---------------------------------------------------------------


HASH = {"DE": "ab", "FR": "cd", "IT": "ef"}


def row_html(i, num, date, lang):
    return (
        f'<tr data-ri="{i}"><td>M{num}</td><td>N{num}</td><td><img src="/x/error.png.xhtml"/></td>'
        f'<td>Entscheid-Nr.\xa0<a href="https://ph.ige.ch/ph/api/data/{num}/{HASH[lang] * 20}">{num}</a>'
        f"\xa0({date},\xa0{lang})</td></tr>"
    )


def unlinked_row_html(i, num, date, lang):
    return (
        f'<tr data-ri="{i}"><td>M{num}</td><td>N{num}</td><td><img src="/x/unknown.png.xhtml"/></td>'
        f"<td>Entscheid-Nr. {num} ({date}, {lang})</td></tr>"
    )


class FakePh:
    """language code -> list of (number, date); 2 rows per page. Records every request."""

    def __init__(self, hits, pdfs, rows=2):
        self.hits = hits
        self.pdfs = pdfs  # number -> bytes | (status, bytes) | Exception
        self.rows = rows
        self.calls = []  # (kind, detail)
        self.lang = None
        self.fail_list = {}  # language code -> Exception raised on search POST
        self.fail_page = {}  # (language code, page) -> Exception
        self.row_total = {}  # language code -> rowCount reported instead of the real one
        self.same_page_always = False  # paginator ignores the offset (stale view)
        self.drop_paging = False  # page-report text and rowCount missing
        self.unlinked = set()  # decision numbers listed without a document link

    def _rows(self, lang, first):
        items = self.hits.get(lang, [])[first:first + self.rows]
        return "".join(
            (unlinked_row_html if n in self.unlinked else row_html)(first + i, n, d, lang.upper())
            for i, (n, d) in enumerate(items))

    def _page1(self, lang):
        total = len(self.hits.get(lang, []))
        pages = max(1, -(-total // self.rows))
        html = re.sub(r"<tbody[^>]*>.*?</tbody>", lambda m: "<tbody>" + self._rows(lang, 0) + "</tbody>",
                      PAGE, flags=re.S)
        total = self.row_total.get(lang, total)
        html = html.replace("rows:4,rowCount:6", f"rows:{self.rows},rowCount:{total}")
        html = html.replace("Seite 1 von 2", f"Seite 1 von {pages}")
        if self.drop_paging:
            html = re.sub(r"rowCount:\d+,", "", html).replace(f"Seite 1 von {pages}", "")
        return html

    def get(self, url):
        self.calls.append(("get", url))
        if url == ph_search.PH_HOME:
            return httpx.Response(200, text=PAGE)
        n = url.rsplit("/", 2)[-2]
        v = self.pdfs[n]
        if isinstance(v, Exception):
            raise v
        status, content = v if isinstance(v, tuple) else (200, v)
        return httpx.Response(status, content=content)

    def post(self, url, data, headers=None):
        assert url == ACTION
        if headers:
            assert headers["Faces-Request"] == "partial/ajax"
            assert data["javax.faces.partial.ajax"] == "true"
            assert data["javax.faces.behavior.event"] == "page"
            assert data[f"{T}_pagination"] == "true" and data[T] == T
            first = 0 if self.same_page_always else int(data[f"{T}_first"])
            first_req = int(data[f"{T}_first"])
            self.calls.append(("page", first_req))
            exc = self.fail_page.get((self.lang, first_req // self.rows + 1))
            if exc:
                raise exc
            body = (
                '<?xml version="1.0"?><partial-response><changes><update id="' + T + '"><![CDATA['
                + self._rows(self.lang, first) + ']]></update><update id="j_id1:javax.faces.ViewState:0">'
                "<![CDATA[vs-next]]></update></changes></partial-response>"
            )
            return httpx.Response(200, text=body)
        lang = {"GERMAN": "de", "FRENCH": "fr", "ITALIAN": "it"}[data[ph_search.LANGUAGE_FIELD]]
        self.calls.append(("search", lang))
        assert data["phtoolForm:tabView:oppositionSearch"]
        exc = self.fail_list.get(lang)
        if exc:
            raise exc
        self.lang = lang
        return httpx.Response(200, text=self._page1(lang))

    def pdf_numbers(self):
        return [u.rsplit("/", 2)[-2] for k, u in self.calls if k == "get" and "/api/data/" in u]


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()


# -- paginator flow ----------------------------------------------------------------


def test_iter_hit_pages_uses_paginator_offsets_and_viewstate():
    fake = FakePh({"de": [(str(900000 + i), "01.0%d.2026" % (1 + i % 9)) for i in range(5)]}, {})
    seen_vs = []
    orig = fake.post

    def spy(url, data, headers=None):
        seen_vs.append(data["javax.faces.ViewState"])
        return orig(url, data, headers)

    fake.post = spy
    pages = list(ph_search.iter_hit_pages(fake, "GERMAN"))
    assert [p.number for p in pages] == [1, 2, 3]
    assert [len(p.entries) for p in pages] == [2, 2, 1]
    assert [c for c in fake.calls if c[0] == "page"] == [("page", 2), ("page", 4)]
    assert seen_vs[0] == "1111111111111111111:2222222222222222222"  # search: from the start page
    assert seen_vs[1] == "1111111111111111111:2222222222222222222"  # page 2: from the search response
    assert seen_vs[2] == "vs-next"  # page 3: from the previous partial response


def test_iter_hit_pages_empty_result_is_not_an_error():
    fake = FakePh({}, {})
    empty = re.sub(r"<tbody[^>]*>.*?</tbody>", "<tbody></tbody>", PAGE, flags=re.S).replace(
        "rows:4,rowCount:6", "rows:20,rowCount:0")
    fake.post = lambda url, data, headers=None: httpx.Response(200, text=empty)
    assert list(ph_search.iter_hit_pages(fake, "ITALIAN")) == []


def test_iter_hit_pages_layout_change_is_an_error():
    fake = FakePh({}, {})
    fake.post = lambda url, data, headers=None: httpx.Response(200, text="<html>other</html>")
    with pytest.raises(ph_search.PhSearchError):
        list(ph_search.iter_hit_pages(fake, "GERMAN"))


def test_mismatch_error_names_the_missing_row_index():
    fake = FakePh({"de": [(str(900000 + i), "01.01.2026") for i in range(5)]}, {})
    fake.row_total["de"] = 6  # the site reports one more hit than it delivers
    with pytest.raises(ph_search.PhSearchError) as ei:
        list(ph_search.iter_hit_pages(fake, "GERMAN"))
    assert "read 5 rows but the hit list reports 6 hits; missing row indices [5]" in str(ei.value)


def test_mismatch_detail_cases():
    d = ph_search._mismatch_detail
    assert d([0, 1, 3, 4], 5) == "; missing row indices [2]"
    assert d([0, 1, 1, 2], 4) == "; missing row indices [3], 1 duplicate rows"
    assert d([0, None, 2], 4).startswith("; some rows without index")
    assert d(list(range(0, 60, 2)), 60).count(",") <= 11  # bounded list
    assert "(+" in d(list(range(0, 60, 2)), 60)


# -- ingest ------------------------------------------------------------------------


def make(hits, pdfs=None, rows=2):
    nums = {n for items in hits.values() for n, _ in items}
    base = {n: pdf() for n in nums}
    base.update(pdfs or {})
    return FakePh(hits, base, rows=rows)


def test_first_run_is_baseline_and_stores_documents(store):
    fake = make({"de": [("900002", "02.02.2026"), ("900001", "01.02.2026")],
                 "fr": [("900003", "03.02.2026")]},
                {"900003": pdf("fr")})
    rep = ingest_widerspruch(fake, store)
    assert (rep.new, rep.changed, rep.unchanged, rep.errors) == (3, 0, 0, [])
    assert store.has_baseline("decision:Widerspruch")
    assert store.get_meta("backfill:decision:Widerspruch") is None
    d = store.get_document("widerspruch-900002")
    assert (d.kind, d.type, d.language, d.status) == ("decision", "Widerspruch", "de", "ok")
    assert d.rechtskraft == "unbekannt"
    assert d.source_url.startswith("https://ph.ige.ch/ph/api/data/900002/")
    assert d.title == "Widerspruchsentscheid 900002 (02.02.2026): M900002 / N900002"
    assert store.get_document("widerspruch-900003").language == "fr"
    assert "Verwechslungsgefahr" in store.get_raw_text("widerspruch-900002")
    assert store.last_run("decision:Widerspruch") is not None
    # all three language filters were searched
    assert [c[1] for c in fake.calls if c[0] == "search"] == ["de", "fr", "it"]


def test_language_falls_back_to_row_language_when_text_is_not_detectable(store):
    fake = make({"it": [("900010", "01.03.2026")]}, {"900010": make_pdf_pages([["Kurz"]])})
    ingest_widerspruch(fake, store)
    assert store.get_document("widerspruch-900010").language == "it"


def test_detected_text_language_wins_over_filter(store):
    fake = make({"de": [("900011", "01.03.2026")]}, {"900011": pdf("fr")})
    ingest_widerspruch(fake, store)
    assert store.get_document("widerspruch-900011").language == "fr"


def test_second_run_fetches_nothing_and_is_unchanged(store):
    fake = make({"de": [("900002", "02.02.2026"), ("900001", "01.02.2026")]})
    ingest_widerspruch(fake, store)
    fake.calls.clear()
    rep = ingest_widerspruch(fake, store)
    assert (rep.new, rep.changed, rep.unchanged) == (0, 0, 2)
    assert fake.pdf_numbers() == []


def test_new_decision_after_baseline_is_news(store):
    from smeargle import queries

    fake = make({"de": [("900001", "01.02.2026")]})
    ingest_widerspruch(fake, store)
    assert queries.list_updates(store)["updates"] == []
    fake.calls.clear()
    fake.hits["de"].insert(0, ("900002", "05.02.2026"))
    fake.pdfs["900002"] = pdf()
    rep = ingest_widerspruch(fake, store)
    assert (rep.new, rep.unchanged) == (1, 1)
    assert fake.pdf_numbers() == ["900002"]
    assert [u["id"] for u in queries.list_updates(store)["updates"]] == ["widerspruch-900002"]


def test_changed_date_refetches_and_creates_new_version(store):
    fake = make({"de": [("900001", "01.02.2026")]})
    ingest_widerspruch(fake, store)
    fake.hits["de"] = [("900001", "09.02.2026")]
    fake.pdfs["900001"] = pdf("de", "Berichtigung: das Dispositiv wurde ergaenzt.")
    rep = ingest_widerspruch(fake, store)
    assert (rep.changed, rep.new) == (1, 0)
    assert store.count_versions("widerspruch-900001") == 1
    assert store.get_document("widerspruch-900001").date == "2026-02-09"


def test_max_new_caps_first_run_and_next_runs_resume(store):
    hits = {"de": [(str(900000 + i), "0%d.02.2026" % (1 + i)) for i in range(5)]}
    fake = make(hits)
    rep = ingest_widerspruch(fake, store, max_new=2)
    assert rep.new == 2 and len(fake.pdf_numbers()) == 2
    assert store.has_baseline("decision:Widerspruch")
    assert store.get_meta("backfill:decision:Widerspruch") == "1"
    fake.calls.clear()
    rep = ingest_widerspruch(fake, store, max_new=2)
    assert rep.new == 2 and len(set(fake.pdf_numbers())) == 2  # next two, not the stored ones
    assert store.get_meta("backfill:decision:Widerspruch") == "1"
    rep = ingest_widerspruch(fake, store, max_new=2)
    assert rep.new == 1
    assert store.get_meta("backfill:decision:Widerspruch") is None
    assert sorted(d for d in [f"widerspruch-{900000 + i}" for i in range(5)]
                  if store.get_document(d)) == [f"widerspruch-{900000 + i}" for i in range(5)]
    # backfill closed: a later new decision is news again and not capped away
    fake.hits["de"].append(("900099", "20.02.2026"))
    fake.pdfs["900099"] = pdf()
    assert ingest_widerspruch(fake, store, max_new=2).new == 1


def test_backfilled_documents_are_not_news(store):
    fake = make({"de": [("900001", "01.02.2026"), ("900002", "02.02.2026")]})
    ingest_widerspruch(fake, store, max_new=1)
    ingest_widerspruch(fake, store, max_new=1)
    assert store.get_meta("backfill:decision:Widerspruch") is None
    from smeargle import queries
    assert queries.list_updates(store)["updates"] == []


def test_no_text_pdf_is_stored_and_counted(store):
    fake = make({"de": [("900001", "01.02.2026")]}, {"900001": EMPTY})
    rep = ingest_widerspruch(fake, store)
    assert (rep.new, rep.no_text) == (1, 1)
    assert store.get_document("widerspruch-900001").status == "no_text"


def test_no_text_does_not_overwrite_existing_ok_document(store):
    fake = make({"de": [("900001", "01.02.2026")]})
    ingest_widerspruch(fake, store)
    fake.hits["de"] = [("900001", "09.02.2026")]
    fake.pdfs["900001"] = EMPTY
    rep = ingest_widerspruch(fake, store)
    assert any("no text" in e for e in rep.errors)
    assert store.get_document("widerspruch-900001").status == "ok"


def test_pdf_error_is_isolated(store):
    fake = make({"de": [("900001", "01.02.2026"), ("900002", "02.02.2026")]},
                {"900001": FetchError("boom")})
    rep = ingest_widerspruch(fake, store)
    assert rep.new == 1 and len(rep.errors) == 1
    assert store.get_document("widerspruch-900001") is None
    # failed document is retried next run
    fake.pdfs["900001"] = pdf()
    assert ingest_widerspruch(fake, store).new == 1


def test_http_error_on_pdf_is_reported(store):
    fake = make({"de": [("900001", "01.02.2026")]}, {"900001": (500, b"")})
    rep = ingest_widerspruch(fake, store)
    assert rep.new == 0 and "HTTP 500" in rep.errors[0]


def test_one_language_failing_keeps_the_others_and_keeps_backfill_open(store):
    fake = make({"de": [("900001", "01.02.2026")], "fr": [("900002", "02.02.2026")]})
    fake.fail_list["fr"] = FetchError("down")
    rep = ingest_widerspruch(fake, store)
    assert rep.new == 1 and any("fr" in e for e in rep.errors)
    # baseline exists (docs stored) but the backfill stays open until every language was read
    assert store.get_meta("backfill:decision:Widerspruch") == "1"
    fake.fail_list.clear()
    rep = ingest_widerspruch(fake, store)
    assert rep.new == 1 and rep.errors == []
    assert store.get_meta("backfill:decision:Widerspruch") is None


def test_failing_page_in_the_middle_keeps_pages_read_so_far(store):
    fake = make({"de": [(str(900000 + i), "01.02.2026") for i in range(6)]})
    fake.fail_page[("de", 3)] = FetchError("timeout")
    rep = ingest_widerspruch(fake, store)
    assert rep.new == 4 and any("page 3" in e for e in rep.errors)


def test_total_outage_has_only_errors_and_no_run_record(store):
    fake = make({})
    for lang in ("de", "fr", "it"):
        fake.fail_list[lang] = FetchError("down")
    rep = ingest_widerspruch(fake, store)
    assert (rep.new, rep.changed, rep.unchanged) == (0, 0, 0) and len(rep.errors) == 3
    assert store.last_run("decision:Widerspruch") is None
    assert not store.has_baseline("decision:Widerspruch")


def test_run_aborted_propagates_from_list_and_from_pdf(store):
    fake = make({"de": [("900001", "01.02.2026")]})
    fake.fail_list["de"] = RunAborted("robots")
    with pytest.raises(RunAborted):
        ingest_widerspruch(fake, store)
    fake = make({"de": [("900001", "01.02.2026")]}, {"900001": RunAborted("robots")})
    with pytest.raises(RunAborted):
        ingest_widerspruch(fake, store)
    assert not store.has_baseline("decision:Widerspruch")


def test_run_aborted_in_paginator_propagates(store):
    fake = make({"de": [(str(900000 + i), "01.02.2026") for i in range(4)]})
    fake.fail_page[("de", 2)] = RunAborted("robots")
    with pytest.raises(RunAborted):
        ingest_widerspruch(fake, store)


def test_duplicate_number_with_two_dates_becomes_version(store):
    fake = make({"de": [("900001", "09.02.2026"), ("900001", "01.02.2026")]})
    rep = ingest_widerspruch(fake, store)
    assert rep.new == 1
    d = store.get_document("widerspruch-900001")
    assert d.date == "2026-02-09" and store.count_versions("widerspruch-900001") == 1
    again = ingest_widerspruch(fake, store)
    assert (again.new, again.changed, again.unchanged) == (0, 0, 1)


# -- review fixes ----------------------------------------------------------------


class GuardedPh:
    """FakePh behind the crawler's robots guard; everything outside ph.ige.ch is a 404."""

    def __init__(self, ph):
        self.ph = ph
        self.started = False

    def start(self):
        self.started = True

    def get(self, url):
        if "ph.ige.ch" in url:
            return self.ph.get(url)
        return httpx.Response(404, content=b"")

    def post(self, url, data, headers=None):
        return self.ph.post(url, data, headers=headers)


def test_guard_forwards_paginator_headers_all_pages_stored_through_run_once(tmp_path, store):
    from smeargle import crawler
    from smeargle.config import Settings

    hits = {"de": [(str(900000 + i), "01.02.2026") for i in range(5)],
            "fr": [(str(900100 + i), "02.02.2026") for i in range(3)]}
    fake = make(hits)
    st = Settings(data_dir=tmp_path, crawler_contact="x@example.invalid", key_file=tmp_path / "k")
    rep = crawler.run_once(st, store, GuardedPh(fake), widerspruch=ingest_widerspruch)
    assert [e for e in rep.errors if "hit list" in e] == []
    assert rep.new == 8
    for n in [*(900000 + i for i in range(5)), *(900100 + i for i in range(3))]:
        assert store.get_document(f"widerspruch-{n}") is not None
    assert store.has_baseline("decision:Widerspruch")
    assert store.get_meta("backfill:decision:Widerspruch") is None  # complete => closed
    assert store.errors_last_run("decision:Widerspruch") == 0


def test_rows_fewer_than_total_hits_is_a_failure_for_that_language(store):
    fake = make({"de": [(str(900000 + i), "01.02.2026") for i in range(4)]})
    fake.row_total["de"] = 7
    rep = ingest_widerspruch(fake, store)
    assert any("hit list de" in e and "7" in e for e in rep.errors)
    assert rep.new == 4
    assert store.get_meta("backfill:decision:Widerspruch") == "1"


def test_missing_paging_info_with_more_hits_than_rows_is_a_failure(store):
    fake = make({"de": [(str(900000 + i), "01.02.2026") for i in range(5)]})
    fake.drop_paging = True
    rep = ingest_widerspruch(fake, store)
    assert any("hit list de" in e for e in rep.errors)
    assert store.get_meta("backfill:decision:Widerspruch") == "1"


def test_paginator_ignoring_the_offset_is_a_failure(store):
    fake = make({"de": [(str(900000 + i), "01.02.2026") for i in range(6)]})
    fake.same_page_always = True
    rep = ingest_widerspruch(fake, store)
    assert any("hit list de" in e and "page 2" in e for e in rep.errors)
    assert rep.new == 2
    assert store.get_meta("backfill:decision:Widerspruch") == "1"


def test_failing_language_is_named_in_the_errors(store):
    fake = make({"de": [("900001", "01.02.2026")]})
    fake.fail_list["it"] = FetchError("down")
    rep = ingest_widerspruch(fake, store)
    assert any(e.startswith("hit list it:") for e in rep.errors)


def test_cross_language_duplicate_prefers_de_regardless_of_order(store):
    fake = make({"fr": [("900001", "01.02.2026")], "de": [("900001", "01.02.2026")]})
    rep = ingest_widerspruch(fake, store)
    assert rep.new == 1
    assert "/900001/" + "ab" * 20 in store.get_document("widerspruch-900001").source_url


def test_failed_winning_language_does_not_refetch_or_version(store):
    fake = make({"de": [("900001", "01.02.2026")], "fr": [("900001", "01.02.2026")]})
    ingest_widerspruch(fake, store)
    fake.calls.clear()
    fake.fail_list["de"] = FetchError("down")  # now only the FR row (other URL) is seen
    rep = ingest_widerspruch(fake, store)
    assert fake.pdf_numbers() == []
    assert store.count_versions("widerspruch-900001") == 0
    assert rep.changed == 0 and rep.new == 0
    assert "ab" * 20 in store.get_document("widerspruch-900001").source_url


def test_failed_other_language_does_not_refetch_or_version(store):
    fake = make({"de": [("900001", "01.02.2026")], "fr": [("900001", "01.02.2026")]})
    ingest_widerspruch(fake, store)
    fake.calls.clear()
    fake.fail_list["fr"] = FetchError("down")
    rep = ingest_widerspruch(fake, store)
    assert fake.pdf_numbers() == [] and rep.changed == 0
    assert store.count_versions("widerspruch-900001") == 0


# -- minor row-count mismatch -----------------------------------------------------


def _big(n, total):
    hits = {"de": [(str(900000 + i), "01.01.2026") for i in range(n)]}
    fake = make(hits, rows=50)
    fake.row_total["de"] = total
    return fake


def test_minor_mismatch_is_flagged_minor():
    with pytest.raises(ph_search.PhListMismatch) as ei:
        list(ph_search.iter_hit_pages(_big(2000, 2001), "GERMAN"))  # 1 of 2001, limit 2
    assert ei.value.minor is True
    with pytest.raises(ph_search.PhListMismatch) as ei:
        list(ph_search.iter_hit_pages(_big(2000, 2003), "GERMAN"))  # 3 of 2003, limit 2
    assert ei.value.minor is False


def test_small_lists_get_no_tolerance():
    fake = FakePh({"de": [(str(900000 + i), "01.01.2026") for i in range(5)]}, {})
    fake.row_total["de"] = 6
    with pytest.raises(ph_search.PhListMismatch) as ei:
        list(ph_search.iter_hit_pages(fake, "GERMAN"))
    assert ei.value.minor is False  # int(6 * 0.001) == 0


def test_ingest_minor_mismatch_is_documents_only_and_keeps_the_rows(store):
    rep = ingest_widerspruch(_big(2000, 2001), store)
    assert rep.new == 2000 and rep.documents_only is True
    assert len(rep.errors) == 1 and "reports 2001 hits" in rep.errors[0]


def test_ingest_major_mismatch_stays_incomplete(store):
    rep = ingest_widerspruch(_big(2000, 2010), store)
    assert rep.documents_only is False and "reports 2010 hits" in rep.errors[0]


# -- hits listed without a document link --------------------------------------------


def test_parse_unlinked_rows():
    from smeargle.parse_lists import parse_unlinked_rows
    html = (unlinked_row_html(93, "104429", "12.02.2026", "DE") + row_html(94, "104430", "12.02.2026", "DE"))
    assert parse_unlinked_rows("<table>" + html + "</table>") == [(93, "104429")]
    assert parse_unlinked_rows("") == [] and parse_unlinked_rows("<<<x") == []


def _hits(n):
    return {"de": [(str(900000 + i), "01.01.2026") for i in range(n)]}


def test_one_unlinked_hit_is_accounted_for_not_an_error(store):
    fake = make(_hits(2000), rows=50)
    fake.unlinked = {"900093"}
    pages = list(ph_search.iter_hit_pages(fake, "GERMAN"))  # no mismatch error
    assert sum(len(p.entries) for p in pages) == 1999
    assert [n for p in pages for _, n in p.unlinked] == ["900093"]
    rep = ingest_widerspruch(fake, store)
    assert rep.new == 1999 and rep.errors == [] and rep.documents_only is True


def test_too_many_unlinked_hits_stay_a_mismatch():
    fake = make(_hits(2000), rows=50)
    fake.unlinked = {"900001", "900002", "900003"}  # 3 > int(2000 * 0.001)
    with pytest.raises(ph_search.PhListMismatch) as ei:
        list(ph_search.iter_hit_pages(fake, "GERMAN"))
    assert ei.value.minor is False


def test_page_of_only_unlinked_rows_is_still_a_layout_error():
    fake = make(_hits(40), rows=20)
    fake.unlinked = {str(900000 + i) for i in range(20, 40)}  # all of page 2
    with pytest.raises(ph_search.PhSearchError, match="no hit rows"):
        list(ph_search.iter_hit_pages(fake, "GERMAN"))
