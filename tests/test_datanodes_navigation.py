"""Top-level navigations during datanodes extraction.

The tab may only be on datanodes itself or on a Cloudflare challenge. Any
other top-level navigation is an ad taking the tab over, or the page's own
handoff to the file host once download2 has answered. The route handler
captures a file URL before it asks this question, so both are blocked and
Chrome never fetches the file itself.
"""
from __future__ import annotations

import moon_extract


LANDING_HOST = "datanodes.to"


def blocks(url: str, *, is_navigation: bool = True, is_main_frame: bool = True) -> bool:
    return moon_extract.dn_should_block_external_navigation(
        url,
        LANDING_HOST,
        is_navigation=is_navigation,
        is_main_frame=is_main_frame,
    )


def test_blocks_unrecognized_top_level_external_navigation():
    assert blocks("https://ads.example/landing")


def test_allows_datanodes_and_cloudflare_navigations():
    assert not blocks("https://datanodes.to/download/step-2")
    assert not blocks("https://www.datanodes.to/download/step-2")
    assert not blocks("https://challenges.cloudflare.com/cdn-cgi/challenge")
    assert not blocks("https://abc.challenges.cloudflare.com/cdn-cgi/challenge")


def test_blocks_the_handoff_to_the_file_host():
    # Captured by the route handler first; loading it here would have Chrome
    # download the whole file next to the engine's copy.
    file_url = "https://node7.datanodes.to:8443/d/123456789/pack.part01.rar"

    assert blocks(file_url)


def test_leaves_subresources_and_child_frame_navigations_alone():
    external = "https://ads.example/landing"

    assert not blocks(external, is_navigation=False)
    assert not blocks(external, is_main_frame=False)


def test_relative_or_hostless_urls_are_not_blocked():
    assert not blocks("about:blank")
    assert not blocks("data:text/html,placeholder")


def test_userinfo_does_not_pass_for_the_landing_host():
    assert blocks("https://datanodes.to@ads.example/landing")
