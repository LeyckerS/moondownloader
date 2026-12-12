"""datanodes' current step 2, offline: which control gets pressed, what the
download2 answer says, and whether its file URL is recognised.

The markup fixtures are the step-2 panel as Chrome rendered it (outerHTML of
`.dl-slot`) in its three phases -- the quick check, "press Free download" and
the countdown -- with the file code, the Turnstile token and its sitekey
replaced by synthetic values and the SVG bodies dropped. The download2 answer
with a URL has the shape the live server sent, with a synthetic token and
name; `reload` and `error` are the other two answers the page's own script
handles.
"""
from __future__ import annotations

import json
import pathlib
from html.parser import HTMLParser
from urllib.parse import urlparse

import moon_extract

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "datanodes"


def _first_line(text: str) -> str:
    return " ".join(text.strip().split("\n")[0].split()).lower()


def _navigates(attrs: dict) -> bool:
    href = (attrs.get("href") or "").strip().lower()
    return bool(href) and not href.startswith("#") and not href.startswith("javascript:")


class _Controls(HTMLParser):
    """The controls DN_STEP2_JS reports, read from saved markup.

    Same rules as the browser side: buttons, links and submit inputs that are
    not disabled, in document order; the first line of the label, lowercased;
    `navigates` for a link with a real href. innerText puts each <small>
    subtitle on a line of its own -- the site styles them display:block -- so
    a <small> starts a new line here too.
    """

    def __init__(self) -> None:
        super().__init__()
        self.open: list[tuple[str, dict, list[str], int]] = []
        self.found: list[dict | None] = []

    def _in_link(self) -> bool:
        return any(tag == "a" and _navigates(attrs) for tag, attrs, _, _ in self.open)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input":
            if (attrs.get("type") or "").lower() == "submit" and "disabled" not in attrs:
                self.found.append({"label": _first_line(attrs.get("value") or ""),
                                   "navigates": self._in_link()})
            return
        if tag in ("button", "a"):
            self.found.append(None)
            self.open.append((tag, attrs, [], len(self.found) - 1))
        elif tag in ("small", "br", "p", "div"):
            for _, _, parts, _ in self.open:
                parts.append("\n")

    def handle_data(self, data):
        for _, _, parts, _ in self.open:
            parts.append(data)

    def handle_endtag(self, tag):
        if not self.open or self.open[-1][0] != tag:
            return
        _, attrs, parts, slot = self.open.pop()
        label = _first_line("".join(parts))
        if label and "disabled" not in attrs:
            self.found[slot] = {"label": label,
                                "navigates": _navigates(attrs) or self._in_link()}


def controls(name: str) -> list[dict]:
    reader = _Controls()
    reader.feed((FIXTURES / name).read_text(encoding="utf-8"))
    reader.close()
    return [c for c in reader.found if c]


def answers() -> dict:
    return json.loads((FIXTURES / "download2_answers.json").read_text(encoding="utf-8"))


# --- which control gets pressed ----------------------------------------------

def test_the_reader_sees_what_the_browser_reported():
    # DN_STEP2_JS on the live page, press phase, restricted to the panel.
    assert controls("step2_press.html") == [
        {"label": "free download", "navigates": False},
        {"label": "download now", "navigates": True},
        {"label": "torrent downloads come with premium", "navigates": True},
    ]


def test_free_download_is_pressed_once_the_check_has_passed():
    assert moon_extract.dn_pick_trigger(controls("step2_press.html")) == "free download"


def test_nothing_is_pressed_while_the_check_runs():
    # Before Turnstile clears there is no free button at all, only the
    # Premium lane, and its link reads "Download now".
    check = controls("step2_check.html")
    assert {"label": "download now", "navigates": True} in check
    assert moon_extract.dn_pick_trigger(check) is None


def test_the_premium_link_is_not_pressed_during_the_countdown():
    # Where the old finder went wrong: "Free download" has turned into
    # "Starting in 5 s", and the one label left that reads like a download is
    # the Premium pitch. Pressing it sent the tab to /premium.
    wait = controls("step2_wait.html")
    assert wait[0] == {"label": "starting in 5 s", "navigates": False}
    assert {"label": "download now", "navigates": True} in wait
    assert moon_extract.dn_pick_trigger(wait) is None


def test_start_download_is_pressed_when_the_page_does_not_start_by_itself():
    # With auto-start off, the same button reads "Start download" once the
    # countdown is over and needs a second press.
    ready = [{"label": "start download", "navigates": False},
             {"label": "download now", "navigates": True}]
    assert moon_extract.dn_pick_trigger(ready) == "start download"


def test_premium_and_torrent_buttons_are_skipped_even_without_a_link():
    assert moon_extract.dn_pick_trigger([
        {"label": "premium download now", "navigates": False},
        {"label": "free download as torrent", "navigates": False},
    ]) is None


def test_overlong_labels_are_not_triggers():
    assert moon_extract.dn_pick_trigger(
        [{"label": "free download " + "x" * 60, "navigates": False}]) is None


# --- the download2 answer -----------------------------------------------------

def test_the_url_is_decoded_the_way_the_page_decodes_it():
    url, problem = moon_extract.dn_read_download2(answers()["url"])
    assert problem is None
    parsed = urlparse(url)
    assert (parsed.scheme, parsed.hostname, parsed.port) == ("https", "node7.datanodes.to", 8443)
    assert parsed.path.startswith("/d/")
    assert parsed.path.endswith("/example.part01.rar")


def test_reload_and_error_answers_name_no_file():
    assert moon_extract.dn_read_download2(answers()["reload"]) == (None, "reload")
    error = answers()["error"]
    assert moon_extract.dn_read_download2(error) == (None, error["error"])


def test_reload_wins_over_a_url_as_it_does_on_the_page():
    assert moon_extract.dn_read_download2(dict(answers()["url"], reload=True)) == (None, "reload")


def test_answers_without_a_usable_url_are_problems_not_urls():
    for payload in (None, "", [], {}, {"url": ""}, {"status": "ok"},
                    {"url": "javascript%3Aalert(1)"},
                    {"url": "%2Fd%2Frelative%2Fexample.part01.rar"}):
        url, problem = moon_extract.dn_read_download2(payload)
        assert url is None and problem, payload


# --- the handoff URL ------------------------------------------------------------

def test_the_file_hosts_seen_live_count_as_file_urls():
    # Where the page sends the tab once download2 has answered. The route
    # handler sees that navigation first and has to recognise it.
    decoded, _ = moon_extract.dn_read_download2(answers()["url"])
    for url in (decoded,
                "https://tunnel3.dlproxy.example/d/0123456789abcdef0123456789abcdef/example.part01.rar"):
        assert moon_extract.dn_is_file_url(url, "datanodes.to", None, frozenset()), url


def test_the_step2_page_itself_is_not_a_file_url():
    for url in ("https://datanodes.to/download",
                "https://datanodes.to/premium?plan=365&from=dlpremium-wait&file=abc123def456"):
        assert not moon_extract.dn_is_file_url(url, "datanodes.to", None, frozenset()), url
