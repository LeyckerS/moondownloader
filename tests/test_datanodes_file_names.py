"""Test: a datanodes link that carries only its code saves the file under its real name.

Both front-ends name a file from its link when they queue it: the #fragment, else
the last path segment. A share link is `datanodes.to/{code}/{filename}`, but the
bare `datanodes.to/{code}` is a valid link too, and its file was saved under the
code, with no name and no extension. The file URL that extraction resolves does
not help any more: the file now comes from a token URL with no name in it. The
page does say. The step-1 form posts the name as `fname` beside
`op=download1`, and the step-2 heading carries it in its title. The page also
holds a bare `fname` input outside every form that reads "Download", which is
why only a form's own field is read.

`extract_datanodes()` now returns that name. A link with only its code takes
it, kept unique like any other name, and a link with a name in it keeps its
name. download_file() resumes a `.tmp` and skips a finished file by its path
alone, so the folder records the name a code-only link got: the link gets it on
every run, re-extraction after a stall kill included, and no other link takes it
or any file the folder already holds.
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
from urllib.parse import unquote

import pytest

import moon_cli
import moon_engine
import moon_extract
from moon_download import NAMES_FILE, FileRecord, Telemetry, adopt_extracted_name

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "datanodes"

CODE_ONLY = "https://datanodes.to/abcd1234efgh"
NAMED = "https://datanodes.to/bcde2345fghi/given.part02.rar"
TRAILING_SLASH = "https://datanodes.to/cdef3456ghij/"
NAMELESS = "https://datanodes.to/defg4567hijk"


# --- which links carry the name -------------------------------------------


@pytest.mark.parametrize("url, names_file", [
    (CODE_ONLY, False),
    (TRAILING_SLASH, False),
    (NAMED, True),
    ("https://datanodes.to/abcd1234efgh/README", True),
    ("https://datanodes.to/abcd1234efgh#example.part01.rar", True),
])
def test_only_a_bare_code_counts_as_a_link_without_a_name(url, names_file):
    assert moon_extract.dn_link_names_file(url) is names_file


# --- what the page calls the file -----------------------------------------
# Facts in the shape DN_NAME_JS reports them: every form's op and fname, and the
# title of the step-2 heading. The bare "Download" input is outside every form,
# so the script never reports it; a form without op=download1 is the closest a
# page can come to it here.

STEP1 = {"forms": [["", "Download"], ["download1", "example.part01.rar"]],
         "heading": "example.part01.rar"}
STEP2 = {"forms": [], "heading": "example.part01.rar"}


def test_step_one_names_the_file_by_its_download_form():
    assert moon_extract.dn_pick_name(STEP1) == "example.part01.rar"


def test_a_form_that_is_not_the_download_form_is_ignored():
    assert moon_extract.dn_pick_name({"forms": [["", "Download"]], "heading": ""}) is None
    assert moon_extract.dn_pick_name(
        {"forms": [["search", "Download"]], "heading": "example.part01.rar"}
    ) == "example.part01.rar"


def test_step_two_names_the_file_by_its_heading():
    assert moon_extract.dn_pick_name(STEP2) == "example.part01.rar"
    assert moon_extract.dn_pick_name(
        {"forms": [["download1", "   "]], "heading": " example.part01.rar "}
    ) == "example.part01.rar"


@pytest.mark.parametrize("facts", [
    None, [], "example.part01.rar", {}, {"forms": [["download1"]], "heading": ""},
    {"forms": None, "heading": None},
])
def test_no_name_on_the_page_is_none(facts):
    assert moon_extract.dn_pick_name(facts) is None


# --- a file URL that ends in the name -------------------------------------


def test_a_token_url_names_nothing():
    assert moon_extract.dn_name_from_url(
        "https://tunnel1.dlproxy.uk/download/Zm9vYmFyLWJhei1xdXV4LTAxMjM0NTY3ODk") is None
    assert moon_extract.dn_name_from_url(
        "https://files.example/download/eyJhbGciOi.eyJzdWIi.SflKxw") is None


def test_a_url_that_ends_in_the_file_name_names_it():
    answer = json.loads((FIXTURES / "download2_answers.json").read_text(encoding="utf-8"))
    assert moon_extract.dn_name_from_url(unquote(answer["url"]["url"])) == "example.part01.rar"
    assert moon_extract.dn_name_from_url(
        "https://s3.datanodes.to/d/0123abcd/My%20Example.zip") == "My Example.zip"


@pytest.mark.parametrize("url", [None, "", "https://datanodes.to/", "https://s3.datanodes.to/d/"])
def test_a_url_without_a_last_segment_names_nothing(url):
    assert moon_extract.dn_name_from_url(url) is None


# --- renaming a queued file -------------------------------------------------


def test_adopt_releases_the_code_and_keeps_names_unique():
    telem = Telemetry({"total_links": 3})
    first = telem.reg(CODE_ONLY, "abcd1234efgh")
    second = telem.reg(TRAILING_SLASH, "cdef3456ghij")

    assert telem.adopt(first, "abcd1234efgh", "example.part01.rar") == "example.part01.rar"
    assert first.filename == "example.part01.rar"
    assert telem.adopt(second, "cdef3456ghij", "Example.part01.rar") == "Example.part01 (2).rar"
    assert second.notes == [
        'filename collision: "Example.part01.rar" renamed to "Example.part01 (2).rar"'
    ]
    # The code is free again, and a link keeps the name it got.
    assert telem.reg("https://datanodes.to/abcd1234efgh/", "abcd1234efgh").filename == "abcd1234efgh"
    assert telem.adopt(first, "abcd1234efgh", "renamed.part01.rar") == "example.part01.rar"


def test_only_a_code_only_link_takes_the_extracted_name():
    telem = Telemetry({"total_links": 3})
    code_only = telem.reg(CODE_ONLY, "abcd1234efgh")
    named = telem.reg(NAMED, "given.part02.rar")
    nameless = telem.reg(NAMELESS, "defg4567hijk")

    assert adopt_extracted_name(telem, code_only, CODE_ONLY, 'bad:"name".rar') == "bad__name_.rar"
    assert adopt_extracted_name(telem, named, NAMED, "other.part02.rar") == "given.part02.rar"
    assert adopt_extracted_name(telem, nameless, NAMELESS, None) == "defg4567hijk"


# --- the folder keeps the names ----------------------------------------------
# Files a link might be confused with: one queued under a name in its link, and
# whatever an earlier run left in the folder.

OTHER_NAMED = "https://datanodes.to/ghij7890klmn/archive.rar"


def _recorded(folder):
    return json.loads((folder / NAMES_FILE).read_text(encoding="utf-8"))


def test_the_name_is_recorded_in_the_folder_before_the_download(tmp_path):
    telem = Telemetry({}, folder=str(tmp_path))
    rec = telem.reg(CODE_ONLY, "abcd1234efgh")

    assert adopt_extracted_name(telem, rec, CODE_ONLY, "archive.rar") == "archive.rar"
    assert _recorded(tmp_path) == {"abcd1234efgh": "archive.rar"}


def test_a_link_gets_its_recorded_name_and_no_other_link_takes_it(tmp_path):
    (tmp_path / NAMES_FILE).write_text(json.dumps({"abcd1234efgh": "archive.rar"}), encoding="utf-8")
    (tmp_path / "archive.rar.tmp").write_bytes(b"partial")
    telem = Telemetry({}, folder=str(tmp_path))
    named = telem.reg(OTHER_NAMED, "archive.rar")
    other = telem.reg(NAMELESS, "defg4567hijk")
    rec = telem.reg(CODE_ONLY, "abcd1234efgh")

    assert named.filename == "archive (2).rar"
    assert adopt_extracted_name(telem, other, NAMELESS, "archive.rar") == "archive (3).rar"
    assert adopt_extracted_name(telem, rec, CODE_ONLY, "renamed.rar") == "archive.rar"
    assert _recorded(tmp_path) == {"abcd1234efgh": "archive.rar", "defg4567hijk": "archive (3).rar"}


def test_a_named_link_to_the_same_file_may_use_its_recorded_name(tmp_path):
    (tmp_path / NAMES_FILE).write_text(json.dumps({"abcd1234efgh": "archive.rar"}), encoding="utf-8")
    (tmp_path / "archive.rar").write_bytes(b"the file, saved from its bare link")
    telem = Telemetry({}, folder=str(tmp_path))

    assert telem.reg("https://datanodes.to/abcd1234efgh/archive.rar", "archive.rar").filename == "archive.rar"


def test_a_file_already_in_the_folder_is_never_taken_over(tmp_path):
    (tmp_path / "archive.rar").write_bytes(b"another link's file")
    (tmp_path / "archive (2).rar.tmp").write_bytes(b"another link's partial")
    telem = Telemetry({}, folder=str(tmp_path))
    rec = telem.reg(CODE_ONLY, "abcd1234efgh")

    assert adopt_extracted_name(telem, rec, CODE_ONLY, "archive.rar") == "archive (3).rar"


def test_a_download_saved_under_its_code_keeps_it(tmp_path):
    (tmp_path / "abcd1234efgh.tmp").write_bytes(b"partial, named as 4.3 named it")
    telem = Telemetry({}, folder=str(tmp_path))
    rec = telem.reg(CODE_ONLY, "abcd1234efgh")

    assert adopt_extracted_name(telem, rec, CODE_ONLY, "archive.rar") == "abcd1234efgh"
    assert not (tmp_path / NAMES_FILE).exists()


def test_a_name_whose_file_is_gone_is_free_again(tmp_path):
    (tmp_path / NAMES_FILE).write_text(json.dumps({"abcd1234efgh": "archive.rar"}), encoding="utf-8")
    telem = Telemetry({}, folder=str(tmp_path))

    assert telem.reg(OTHER_NAMED, "archive.rar").filename == "archive.rar"
    # Forgotten on disk at once, so the file the named link saves there is not
    # taken for the old link's on a later run.
    assert _recorded(tmp_path) == {}
    (tmp_path / "archive.rar").write_bytes(b"the named link's file")
    later = Telemetry({}, folder=str(tmp_path))
    rec = later.reg(CODE_ONLY, "abcd1234efgh")
    assert adopt_extracted_name(later, rec, CODE_ONLY, "archive.rar") == "archive (2).rar"


def test_a_name_the_folder_cannot_record_is_not_given(tmp_path):
    (tmp_path / NAMES_FILE).mkdir()
    telem = Telemetry({}, folder=str(tmp_path))
    rec = telem.reg(CODE_ONLY, "abcd1234efgh")

    assert adopt_extracted_name(telem, rec, CODE_ONLY, "archive.rar") == "abcd1234efgh"
    # The file still holds its code in this run.
    assert telem.reg(NAMED, "abcd1234efgh").filename == "abcd1234efgh (2)"


# --- both front-ends ----------------------------------------------------------

NAMES = {
    CODE_ONLY: "example.part01.rar",
    NAMED: "other.part02.rar",
    TRAILING_SLASH: "example.part01.rar",
    NAMELESS: None,
}
EXPECTED = {
    CODE_ONLY: "example.part01.rar",
    NAMED: "given.part02.rar",
    TRAILING_SLASH: "example.part01 (2).rar",
    NAMELESS: "defg4567hijk",
}


def _stubs(monkeypatch, tmp_path, host, names, results=None):
    """Extraction answers with a token URL and `names`; downloads record where they write.

    The run's reports go to tmp_path instead of the checkout.
    """
    saved: list[tuple[str, str]] = []
    results = list(results or [])

    async def fake_extract(browser, url):
        await asyncio.sleep(0)
        name = names[url]
        return f"https://tunnel1.dlproxy.uk/download/{abs(hash(url))}", "", (
            name.pop(0) if isinstance(name, list) else name)

    async def fake_download(proxy_url, cookies, dest, rec, *a, **kw):
        await asyncio.sleep(0.01)
        saved.append((rec.url, os.path.basename(dest)))
        return results.pop(0) if results else (True, "ok", 0)

    monkeypatch.setattr(host, "extract_datanodes", fake_extract)
    monkeypatch.setattr(host, "download_file", fake_download)
    monkeypatch.setattr(host, "__file__", str(tmp_path / pathlib.Path(host.__file__).name))
    monkeypatch.chdir(tmp_path)
    return saved


def _run_cli(urls, tmp_path):
    return asyncio.run(asyncio.wait_for(
        moon_cli.run(urls, str(tmp_path / "out"), 1, 4, 0, "proxies.txt", True), timeout=20))


def _run_engine(urls, tmp_path):
    engine = moon_engine.Engine()
    assert engine.start({"links": urls, "mode": "download", "out_folder": str(tmp_path / "out"),
                         "workers": 2, "dl_streams": 4, "retries": 0})["ok"]
    try:
        engine._thread.join(timeout=20)
        assert not engine._thread.is_alive()
    finally:
        engine.stop()
    return engine


def test_cli_saves_a_code_only_link_under_its_real_name(browser_calls, monkeypatch, tmp_path):
    saved = _stubs(monkeypatch, tmp_path, moon_cli, NAMES)
    urls = list(NAMES)

    assert _run_cli(urls, tmp_path) == (4, 0, False)
    assert dict(saved) == EXPECTED


def test_engine_saves_a_code_only_link_under_its_real_name(browser_calls, monkeypatch, tmp_path):
    saved = _stubs(monkeypatch, tmp_path, moon_engine, NAMES)
    urls = list(NAMES)

    engine = _run_engine(urls, tmp_path)
    assert engine.snapshot()["metrics"]["ok"] == 4
    # Two extractors run at once here, so either code-only link may take the
    # plain name; the other one gets the "(2)".
    got = dict(saved)
    assert got[NAMED] == EXPECTED[NAMED]
    assert got[NAMELESS] == EXPECTED[NAMELESS]
    assert sorted([got[CODE_ONLY], got[TRAILING_SLASH]]) == [
        "example.part01 (2).rar", "example.part01.rar"]
    assert {rec.filename for rec in engine._tracked.values()} == set(got.values())


@pytest.mark.parametrize("run", [_run_cli, _run_engine], ids=["cli", "engine"])
def test_a_re_extracted_file_keeps_the_name_its_tmp_has(browser_calls, monkeypatch, tmp_path, run):
    host = moon_cli if run is _run_cli else moon_engine
    saved = _stubs(monkeypatch, tmp_path, host,
                   {CODE_ONLY: ["first.part01.rar", "second.part01.rar"]},
                   results=[(False, "stall_killed", 4096), (True, "ok", 0)])

    run([CODE_ONLY], tmp_path)
    assert saved == [(CODE_ONLY, "first.part01.rar"), (CODE_ONLY, "first.part01.rar")]


# --- the same name on every run ---------------------------------------------
# Two code-only links whose files have the same name. The one that finishes
# extracting first gets the plain name, and download_file() resumes a .tmp by
# its path alone. A restart that flips the order must not swap the names, or each
# link appends its bytes to the other's partial file.

SAME_NAME = {
    "https://datanodes.to/efgh5678ijkl": "archive.rar",
    "https://datanodes.to/fghi6789jklm": "archive.rar",
}


def _resuming_stubs(monkeypatch, tmp_path, host):
    """Extraction names both SAME_NAME links alike; a download resumes dest's .tmp by path.

    The link listed first in state["order"] finishes extracting first. A download
    appends its own link to the .tmp, the way download_file() appends a resumed
    206, then stops as an interrupted run does, or saves the file once
    state["finish"] is set.
    """
    state = {"order": list(SAME_NAME), "finish": False}

    async def fake_extract(browser, url):
        await asyncio.sleep(0.2 * state["order"].index(url))
        return f"https://tunnel1.dlproxy.uk/download/{abs(hash(url))}", "", SAME_NAME[url]

    async def fake_download(proxy_url, cookies, dest, rec, *a, **kw):
        await asyncio.sleep(0)
        with open(dest + ".tmp", "ab") as f:
            f.write(rec.url.encode() + b"\n")
        if not state["finish"]:
            return False, "HTTP 503", 0
        os.replace(dest + ".tmp", dest)
        return True, "ok", 0

    monkeypatch.setattr(host, "extract_datanodes", fake_extract)
    monkeypatch.setattr(host, "download_file", fake_download)
    monkeypatch.setattr(host, "__file__", str(tmp_path / pathlib.Path(host.__file__).name))
    monkeypatch.chdir(tmp_path)
    return state


@pytest.mark.parametrize("run", [_run_cli, _run_engine], ids=["cli", "engine"])
def test_a_restart_that_flips_the_extraction_order_keeps_every_name(
        browser_calls, monkeypatch, tmp_path, run):
    host = moon_cli if run is _run_cli else moon_engine
    state = _resuming_stubs(monkeypatch, tmp_path, host)
    first, second = SAME_NAME

    run([first, second], tmp_path)
    state["order"], state["finish"] = [second, first], True
    run([second, first], tmp_path)

    saved = {p.name: p.read_text(encoding="utf-8") for p in (tmp_path / "out").glob("*.rar*")}
    assert saved == {
        "archive.rar": f"{first}\n{first}\n",
        "archive (2).rar": f"{second}\n{second}\n",
    }
