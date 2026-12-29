# Changelog

All notable changes to Moon Downloader will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

> **Versioning.** The public releases are **V1** (tag `v14.1`), **V2** (tag `v2.0`),
> **V3** (tag `v3.0`) and the **V4** line (`v4.0` onward). V2 is where the numbering reset: the 14.x and 15.0 entries below keep
> the numbers they shipped with, and `v14.1` keeps its tag so its download link never
> breaks. V3 is a major because the interface was rebuilt, not because the engine changed —
> extraction, downloading and the CLI are the same code they were in 2.1.

## [Unreleased]

### Added

- `start.sh`, a Linux launcher that sets up Python and the dependencies with uv.

### Fixed

- The GUI window finds Chrome and Edge under their Linux package names.

## [4.6] — 2026-12-12

A fix release. Completed counted the downloads Stop interrupted, and Stop threw
away up to 16 MiB of each one; 4.6 counts only the files that finished, and writes
what has arrived so the next run resumes after it. Stop no longer waits out a
download whose server went quiet, and a Chrome crash ends the extractions on it at
once, where 4.5 polled the dead page for up to 7 minutes; the link's own retry
runs it again on a fresh Chrome. The rest is the Start/Stop button, live while the
run stopped, a Chrome left running behind the fallback to Chromium, and captcha
hints the GUI never showed.

### Fixed
- **Completed counted the downloads Stop interrupted.** Stop marks a download in
  flight "stopped" and keeps its `.tmp` for the next run, but the engine also counted
  it as done: with 33 downloads in flight and none finished, the GUI read "Completed
  33/76" next to "0 ok", and its "files remaining" fell by the same 33. Completed now
  counts the files that finished, saved or failed, and a download Stop interrupted
  stays among the files remaining. On a real datanodes download stopped at 4.3 MB of
  13 MB, the GUI reads Completed 0/1, 1 file remaining. `tests/test_stop_accounting.py`.
- **The Start/Stop button stayed live while the run was stopping.** A click on
  "Closing…", or Ctrl+Enter, fell through to start(): the GUI showed an "already
  running" toast and went to idle until the next snapshot. The button is disabled
  while the run stops, a click that still gets through returns before start(), and a
  snapshot the engine answered before it saw Stop no longer turns "Closing…" back
  into "Stop". A stop request that fails puts the button back to Stop, with the
  error. `tests/test_gui_stop_button.py`.
- **After a Chrome crash, every extraction sat out its whole budget.** A crash, or
  Chrome closed by hand mid-run, closes every page, and `_dn_eval()` read a closed page
  as one not ready yet: the step-1 gate, Turnstile and step-2 loops polled it until
  their budgets ran out, up to 7 minutes, before the link's retry. Playwright reports
  the page gone within 0.06 s of chrome.exe dying ("has been closed"), and a crashed
  tab fails every call with "Target crashed"; either now ends the extraction at once,
  with "Chrome closed or crashed under the extraction" in the log, and the link's own
  retry runs it again on a fresh Chrome. That retry has to find the fresh Chrome:
  BrowserGate hands every extractor the handle it got first, and
  `ensure_live_browser()` respawned Chrome only for the current one, so an extractor
  that retried while another was respawning Chrome got the dead handle back and
  failed again, and a second crash in one run was never respawned. The fuckingfast
  browser step did not respawn Chrome at all. On a real datanodes link, with Chrome
  killed during the Turnstile step, 4.5 noticed after 44 s and the fix within 1.8 s,
  and the retry finished the download on a new Chrome. `tests/test_chrome_crash.py`.
- **Stop waited out a download whose server had gone quiet.** The kill event Stop
  sets was read only as a chunk arrived, so a download connected to a server that
  sent nothing held Stop for aiohttp's read timeout, 90 s (120 s through a proxy),
  and the timeout then sent a fresh request without looking at the event. Stop now
  closes the response under a read that waits for data, cancels a request still
  waiting for its headers, cuts the pause before a retry short, and sends no request
  after it. Against a local server that goes quiet, mid-file or before its headers,
  4.5 sent a second request 90.8 s after Stop in both cases, and the one that never
  answered still held the download 100 s after Stop; the fix ends both within one
  clock tick, with no second request. `tests/test_stop_download.py`.
- **Stop threw away up to 16 MiB of each download it interrupted.** A download
  reaches the disk in 16 MiB batches (`WRITE_BUF`), and the kill raised before writing
  the batch in hand, so a file under 16 MiB restarted from zero: a real 13 MB
  download stopped mid-transfer on 4.5 left an empty `.tmp`. What has arrived is
  written first now, on Stop and on a stall kill alike. On a real 13,025,749-byte
  datanodes upload stopped after 4,275,665 bytes, the `.tmp` held all 4,275,665, the
  next run fetched the other 8,750,084, and the file's SHA-256 matched.
  `tests/test_stop_download.py`.
- **A Chrome that open_browser() gave up on was left running.** When the Chrome it
  started never answered on its debugging port, or the CDP attach failed,
  `open_browser()` fell back to Playwright's Chromium and left that Chrome running. The
  run's teardown closes only the Chromium it was handed, so the spawned Chrome
  outlived the run and kept the dedicated profile locked. It is closed before the
  fallback now. `tests/test_chrome_fallback.py`.
- **The GUI never showed what the captcha step asked of the person.** With Chrome
  hidden, a Turnstile that will not clear itself ends with a hint to switch on Show
  Chrome and run the link again; with Chrome shown, the extractor asks for a tick.
  Both went to the console only, which the GUI does not show, so a GUI user saw the
  link fail with nothing to say why. Both reach the LOG panel now, and the CLI prints
  them as before. `tests/test_captcha_notices.py`.

## [4.5] — 2026-12-12

A feature release. Chrome put its window on the desktop for every datanodes run;
4.5 parks it off-screen, where its pages run as they do on screen, and a Show
Chrome switch puts it back to watch a host's pages or tick a captcha by hand. Stop,
pressed while datanodes links were extracting, could stay on "Closing…" for good;
it now cancels every extraction and ends the run within a second. The rest is a
unit fix: the GUI's Downloaded card and run summary counted GiB under a "GB"
label. One entry came from an outside contributor.

### Added
- **Chrome works off-screen now, and a Show Chrome switch puts it back on screen.**
  A datanodes run, or a fuckingfast link `/go` refuses, put Chrome's window on the
  desktop for the whole run. It cannot go headless, because Turnstile gives a headless
  Chrome no token, so by default it is now an ordinary window parked outside every
  monitor (`--window-position=-32000,-32000`), and its pages run as they do on screen:
  measured on Chrome 159 the page reports `visible` throughout, with animation frames
  at 60 per second and timers at full rate. **Show Chrome** in the datanodes panel,
  saved in `settings.json`, or `MOON_SHOW_CHROME=1` for the CLI, launches it on screen
  as before, to watch a host's pages when a site change breaks the flow. Two of
  Chrome's own bubbles still landed on a monitor with the window hidden, so a hidden
  launch also passes `--hide-crash-restore-bubble` and turns translation offers off in
  the dedicated profile. Nobody can tick a captcha in a hidden window, so a Turnstile
  that will not clear itself is no longer waited on for a person: the extractor stops
  after its 45 s of automatic clicks and prints how to show Chrome. Verified on the
  13 MB datanodes test file from the CLI and from the GUI, in both modes, with every
  Chrome window checked every 50 ms: hidden, none reached a monitor; shown, the window
  opened as before; every download matched the original's size and SHA-256.
  `tests/test_show_chrome.py` covers the flags, the setting's path from the GUI and
  from the environment, and the captcha hand-over.

### Fixed
- **Stop could stay on "Closing…" for good while datanodes links were extracting.**
  With more extractors than datanodes pages (32 on 8, say), the extractors without a
  page wait for one in `acquire_lane()`. Stop closed Chrome under them, and
  `shutdown_chrome()` swapped the page pool for `None`: the extractions holding a page
  handed their permits to `None` (`'NoneType' object has no attribute 'put_nowait'`
  in the log), and the ones waiting stayed on the old pool forever, their rows reading
  "extracting". The run never ended, and Start answered "already running" until the app
  was closed. Even with no extractor waiting, Stop sat out every open page, because a
  page Stop has closed reads as one that is not ready yet to the step-1, Turnstile and
  step-2 loops, which poll on until their budgets (30 s to 7 minutes) run out, and then
  it counted those links as failed. Stop now cancels every extraction, on a page or
  waiting for one, and the wait before a retry. A permit goes back to the pool it came
  from, a download still queued behind the stream limit no longer starts after Stop,
  and a Chrome launch Stop cuts short is closed too. An interrupted link reads
  "stopped", is not counted as failed or written to `failed_links.txt`, and is
  extracted again by the next run; an interrupted download still resumes from its
  `.tmp`. On a 40-link datanodes run with 32 extractors, 48 streams and 8 pages, the
  run was still stopping a minute after Stop; it now ends within 0.2 s, with every
  Chrome process closed. `tests/test_stop_extraction.py` covers each case with Chrome
  stubbed.
- **The GUI's Downloaded card and run summary counted GiB under a "GB" label.**
  Both divided `bytes_total` by `2 ** 30`, while the GUI's phase line and the CLI's
  progress line and closing summary divide by 1e9, so the card and the summary read
  6.9% below the phase line and the CLI for the same bytes. All three GUI readouts
  divide by 1e9 now. `tests/test_gui_gb_units.py` reads `web/app.js` and fails if a
  `bytes_total` conversion divides by `2 ** 30` again. This closes #173. Thanks to
  [@jay23606](https://github.com/jay23606) (#173, #216).

## [4.4] — 2026-12-12

A fix release. A bare `datanodes.to/{code}` link saved its file under the code,
with no name and no extension; 4.4 reads the name from the download page and keeps
it across restarts with a small record in the download folder. The rest is
accounting — an ETA that stopped at two hours and stayed blank until a file had
finished, a resumed download that read 100% from its first chunk, a GB counter that
stalled on long runs, a headline speed in MiB/s, and a failed re-extraction that
left both front-ends waiting forever — plus a square behind the progress rings,
tests for `Engine.snapshot()` and read-only CI tokens. Five entries came from
outside contributors.

### Added
- **Unit tests for `Engine.snapshot()`**, the contract both front-ends poll
  several times a second and every display bug so far went through untested.
  Eleven tests in `tests/test_snapshot.py`, beside #180's three outcome-count
  tests, pin the stage machine (idle, extracting, downloading, done, and a clock
  that stops when the run does), the log cursor that hands each line out exactly
  once, a speed of zero and no ETA, rather than a division by zero, before the
  first byte, and `start()` clearing the previous run's totals. Nothing sleeps and
  no run is driven: the counters are set directly and the run is stubbed, so the
  file takes well under a second.
  Thanks to [@harsh-thakkar7](https://github.com/harsh-thakkar7) (#57, #203).

### Fixed
- **A resumed download could read 100% while it was still downloading.**
  `download_file()` sized every answer as Content-Length plus the resume offset.
  A resumed HTTP 206 carries only what is left after the offset, so from a server
  that sent no Content-Length the offset alone became the file's size: the row
  read 100% from the first chunk on, stall detection took the file for nearly done,
  a full disk asked for 1 byte, and the finished file was reported at the offset's
  size. The total now comes from `Content-Range` (`bytes 400-999/1000`), then from
  Content-Length plus the offset, and is otherwise unknown until the transfer ends.
  `tests/test_resume_206_size.py` resumes a file under each combination of headers
  and reads its size and its GUI row at every chunk.
- **The ETA read "2h 00m" for anything past two hours, and nothing until a first
  file had finished.** `snapshot()` multiplied the files left by the bytes
  downloaded per finished file, divided by the 3-second live speed, and clamped
  the result to 7200 s, which the GUI showed as if it were an estimate. It now
  adds up what each file in flight still has to fetch, plus the average known
  size for every file no worker has picked up yet, and divides by its own rate,
  averaged over 10 seconds so it does not jump with the live speed. Files that
  have ended no longer count. With no estimate, nothing moving or two hours and
  more, `eta_s` is `None` and the GUI shows "—".
  Thanks to [@8nt0n](https://github.com/8nt0n) (#85, #166, landed as #214).
- **The GB counter stopped growing on long runs.** `bytes_total`, the GB figure on
  the GUI's Downloaded card and summary and in the CLI's progress line and final
  `Done in ... | X GB @ Y MB/s`, was summed off the samples the live speed is read
  from, and those keep only the newest 200,000 chunks. Measured on a 13 MB
  datanodes download at 11 MB/s, a chunk averages 65 kB, so the counter stalled
  near 13 GB and from then on followed the size of recent chunks, down as well as
  up; the CLI's closing average rate went with it. The samples now keep a running
  total of every byte appended, which `bytes_total` reads, and stay bounded as
  before. `tests/test_bytes_total.py` pushes past the cap.
- **A square appeared behind the progress rings during a run.** The ring's glow is
  a `drop-shadow` on its `<svg>`, and an inline SVG clips to its own box, so the
  glow stopped dead at the box's edges and read as a square patch behind the
  download and ok rings. Containment was ruled out: with `content-visibility`
  off the square stayed. `.ring` now lets the SVG overflow,
  which removes the square in every state and keeps the glow. Measured on the
  edge of the ring's box, the luminance step went from 18 to at most 3. Thanks to
  [@kmassoud05](https://github.com/kmassoud05), who traced it to the glow filter
  (#64, #186, landed as #212).
- **A link whose re-extraction failed after a stall kill was never counted**, so
  both front-ends waited forever. A stall kill re-queues the link for extraction;
  when that failed, the engine's failure branch skipped re-extractions, and the CLI
  could not tell one apart at all because it never recorded the kill on the link.
  A failed re-extraction now counts once as a failure in both, and is still never
  retried. `tests/test_stall_reextraction.py` drives both front-ends through it,
  bounded so that a regression fails instead of hanging the job. Thanks to
  [@ashishbot120](https://github.com/ashishbot120) (#178, #184, landed as #211).
- **The aggregate speed was in MiB/s while the per-file rates beside it were in
  MB/s.** `snapshot()` divided the trailing 3-second byte window by 1,048,576,
  but both front-ends label it MB/s and the per-file rates divide by 1e6 since
  #194, so the headline speed read 4.9% below the files it summarised. It divides
  by 1e6 now, and so does the ETA that reads it back. A test walks the engine's
  syntax tree, so a MiB divisor cannot creep back. With #194 this closes #84.
  Thanks to [@shaktimaan00](https://github.com/shaktimaan00) (#84, #206).
- **A datanodes link without a file name saved the file under its code.** Both
  front-ends name a file from its link when they queue it, and a link can be the bare
  `datanodes.to/{code}`, so the file was saved under that code, with no name and no
  extension. The file URL no longer carries the name either: datanodes now hands the
  file over at a token URL. The page does carry it. Extraction reads the name from the
  step-1 form's `fname`, or from the step-2 heading, and a link with only its code
  takes it, kept unique like any other name. The page also holds a bare `fname` input
  outside every form that reads "Download", so only the form's own field counts. A
  link with the name in it keeps its name. Two such links can share a name, and the
  one that finishes extracting first gets the plain one, while a download resumes its
  `.tmp` by path alone. So the download folder records the name each code-only link
  got, in `.moondownloader-names.json`: a restart gives every link its name again,
  re-extraction after a stall kill included, and never hands it another link's
  partial or finished file. A new name also passes over every file already in the
  folder, and a download 4.3 saved under its code keeps the code. Measured on the live
  site: the 13 MB test file now lands under its real name, at the same size and
  SHA-256 as before. `tests/test_datanodes_file_names.py` covers the link shapes, the
  name on both steps, both front-ends and a restart that flips the extraction order.

### Security
- **The CI workflows ask for a read-only token.** `lint.yml`, `web-syntax-check.yml`
  and `docs-cli-check.yml` declared no `permissions`, so each of their seven jobs
  got the repository's default `GITHUB_TOKEN` scopes, which can include write
  access. Each workflow now declares `contents: read`, which is all its jobs use:
  they check the code out and run checks on it, and the Chromium cache and the
  screenshot upload authenticate with the runner's own token, not this one. This
  closes the seven `actions/missing-workflow-permissions` alerts from CodeQL, and
  `tests/test_workflow_permissions.py` fails any workflow that declares no
  read-only default.

## [4.3] — 2026-12-09

A repair release. datanodes.to redesigned its download page, and on 4.2 every
datanodes link fails after the 7-minute step-2 budget; 4.3 extracts from the new
page and keeps the tab on the site. The rest is accounting and CI — a COMPLETED
card that looked finished when most files had failed, a stall-killed link counted
twice as extracted, environment variables that could stop the program at import, a
live speed in MiB/s beside an average in MB/s, and a CI job that renders the GUI —
plus three Dependabot pins. Every entry except the datanodes fix and the pins came
from an outside contributor.

### Added
- **CI renders the GUI on every change under `web/`.** `node --check web/app.js`
  proves the file parses and nothing more: a page can parse and still throw while
  the mock engine fills, grow wider than the viewport or never draw its rows. A
  `render-gui` job now runs `render_gui.py` in headless Chromium and uploads the
  screenshots whether it passes or fails, since a failing run is the one worth
  looking at. It also watches `render_gui.py`, `requirements.txt` and
  `constraints.txt`, because a Playwright bump changes what the render produces.
  `render_gui.py` now names the viewport that broke, keeps a `*_broken.png` and
  carries on to the next size instead of stopping on a raw `TimeoutError`, and
  `tests/test_web_gui_workflow.py` guards the wiring.
  Thanks to [@harsh-thakkar7](https://github.com/harsh-thakkar7) (#179, #195).

### Changed
- **`constraints.txt` pins moved** to `curl_cffi==0.16.3`, `greenlet==3.5.6` and
  `playwright==1.63.0` (Dependabot, #187, #188, #209). The ranges in
  `requirements.txt` are unchanged. Playwright 1.63 uses its own Chromium build, so
  if datanodes may need the fallback browser (no Chrome or Edge installed), run
  `playwright install chromium` again after reinstalling with the constraints file.

### Fixed
- **datanodes.to links download again after the site's redesign.** Step 2 is now a
  two-lane panel: "Free download" beside a Premium lane whose link reads "Download now".
  The step-2 finder pressed "Free download", and once that button turned into a countdown
  the only label left that read like a download was the Premium link, so it pressed that
  too. The tab left for `/premium` and every datanodes link failed after the 7-minute
  step-2 budget. A control that navigates (a link with a real `href`) or is labelled
  Premium or torrent is never pressed now, and only the first line of a label counts,
  since the buttons carry a subtitle. The file URL now comes back as JSON from the page's
  own `download2` POST, after which the page navigates to it: the extractor takes the URL
  from that answer, whatever the file host's URL looks like, and an answer without a URL
  ends the attempt at once. Measured on the live site: extraction in about
  15 s, and a 13,025,749-byte test file downloaded through `moon_cli.py` matching the
  size the page advertises.
- **datanodes extraction keeps the tab on datanodes.** Folded in from #196: a top-level
  navigation anywhere but datanodes or a Cloudflare challenge is blocked, so an ad cannot
  take the tab and the step-2 token with it. The navigation is aborted rather than failed
  (#196 used `blockedbyclient`): any other error makes Chrome commit its error page over
  step 2, which loses the page just as the ad would have. The page's own handoff to the
  file host is blocked as well (its URL is in the `download2` answer), so Chrome never
  downloads a copy of the file next to the engine's. That is also why #196's
  `MOON_DN_BLOCK_SPAM_NAV=0` opt-out is not kept: switching the block off would hand the
  file to Chrome.
- **A run where most files failed looked finished.** The COMPLETED card counts every
  file the engine is done with, failures included, so a run where 46 of 58 files
  failed read `58 / 58` over a full green bar while the pipeline said "finished". The
  number still counts progress, but once anything has failed the COMPLETED number and
  its bar, the DOWNLOAD bar and the top progress bar turn the failure colour, and the
  finished pipeline reads `completed with failures · 12 ok · 46 failed`. A run with no
  failures looks exactly as before. `tests/test_snapshot.py` pins the counts the GUI
  reads for all-success, mixed and all-failed runs. Thanks to
  [@AfsarArif](https://github.com/AfsarArif) (#117, #180).
- **A stall-killed link was counted twice as extracted.** A stall kill re-queues the
  same link for extraction, and the worker counted `_url_done` once per queue entry,
  so after any stall kill the GUI's extraction counter read `2 / 1` for the rest of
  the run. The CLI never had the bug: it counts by record, through `mark_extraction`.
  A re-extraction pass no longer counts again.
  `tests/test_extract_done_accounting.py` drives a real stall against a loopback host
  that trickles its body: `extract_done` came out 2 for one link, and is now 1. Found
  while reproducing #178. Thanks to
  [@harsh-thakkar7](https://github.com/harsh-thakkar7) (#205).
- **An empty or malformed environment variable killed the program at import.**
  `docs/CONFIGURATION.md` calls every variable optional, but `MOON_CDP_PORT`,
  `MOON_DN_LANES` and `MOON_DN_CAPTCHA_WAIT` were parsed at module level with a bare
  `int()` or `float()`. A value that would not cast raised `ValueError` before
  argument parsing, so even `--help` died, and the empty string is such a value: it is
  what an empty CI variable, a blank line in a sourced `.env` and PowerShell's
  `$env:X = ""` all hand over. Each now falls back to its documented default and is
  clamped into its valid range, and `configure()` parses its arguments the same way.
  `MOON_DEBUG=0` also switched tracing on, because any non-empty value counted; `0`,
  `no`, `off` and `false` now switch it off, in `moon_extract.py` and
  `moon_bridge.py` alike. `tests/test_env_config.py` sets each variable in a real
  subprocess. Thanks to [@harsh-thakkar7](https://github.com/harsh-thakkar7) (#193).
- **A downloading file's speed was in MiB/s and its final average in MB/s.** Both are
  labelled MB/s, but the live rate divided by 1,048,576 while the average, the reports
  and `STALL_MIN_MBS` use 1,000,000, so a steady transfer's row read 3.8 MB/s and
  jumped to 4.0 MB/s as it finished. The live rate now divides by 1,000,000 too; no
  stall decision or ETA reads it. `tests/test_speed_units.py` drives `download_file`
  with a scripted clock, and walks the AST so every `*_mbs` value stays divided by
  `1e6`. This is the per-file half of #84. Thanks to
  [@harsh-thakkar7](https://github.com/harsh-thakkar7) (#84, #194).

## [4.2] — 2026-09-09

A maintenance release. The change you will see most is in the CLI: its progress
line now comes from the same snapshot the GUI reads, with an explicit
extracting/downloading phase. The rest is accounting, one GUI note and CI — a
write buffer counted twice, a slider that promised concurrency datanodes never
gets, a syntax check for `web/`, two configuration files CI did not watch — plus
the last four places that still said 14.x or 4.0. Every entry except the version
strings and the Dependabot pins came from an outside contributor.

### Added
- **A CI syntax gate for `web/`** — a pull request touching only `web/` ran no
  checks at all, so a missing brace in `app.js` would have merged green. A
  one-job workflow now runs `node --check web/app.js` behind a `web/**` paths
  filter and watches its own file; its first run, on the pull request that
  added it, was the live proof the trigger fires. The heavier `render_gui.py`
  screenshot check is tracked separately (#179). Thanks to
  [@tunglambk](https://github.com/tunglambk) (#174, #176).
- **A regression test for the `download_file` stub**, which fails when the engine
  reaches the real downloader instead of the fixture — the gap #162 closed had no
  test behind it. `run_engine` also gained a `mode` parameter: the no-Chrome suite
  had only ever exercised link extraction, which is why the missing stub went
  unseen. Thanks to [@harshvardhan60792](https://github.com/harshvardhan60792) (#160, #170).

### Changed
- **`moon_cli.py` drives its progress line from `Engine.snapshot()`** — the same
  contract the GUI reads — instead of keeping a second copy of the byte-rate
  arithmetic, the counters and the lock that guarded them. The line now names
  its phase, `extracting done/total` while provider pages are being resolved and
  `downloading done/total` while files transfer, and a snapshot identical to the
  last one is not printed again, so a slow extraction no longer fills the
  terminal with repeated zero-speed lines. Extraction progress is keyed by record
  inside the engine, so a stall-killed URL that is re-extracted cannot advance
  the count a second time, and the final summary and the 4.1 exit codes read the
  engine's own `ok` and `fail` counts. Documented in `docs/CLI.md` ("Progress
  output") and covered by `tests/test_cli_progress.py`. Thanks to
  [@breezeFur](https://github.com/breezeFur) (#97, #154).
- **`constraints.txt` pins moved** to `curl_cffi==0.16.2`, `cffi==2.1.1` and
  `greenlet==3.5.5` (Dependabot, #181–#183). The ranges in `requirements.txt` are
  unchanged.

### Removed
- **`Engine._LOG_MAX_LINES`** — defined once and read nowhere. Another constant
  left over from when `moon_engine.py` was generated from a tkinter GUI; the log
  ring is bounded by `collections.deque(maxlen=6000)` instead. Thanks to
  [@mazi-eth](https://github.com/mazi-eth) (#80, #167).

### Fixed
- **A completed file's final write buffer was counted twice in `bytes_acc`.**
  Every chunk is appended as it arrives, and the tail flush then re-appended
  the joined leftover buffer — so any transfer below the 16 MiB write buffer
  counted exactly double in `bytes_total`, the Downloaded card, the CLI totals
  and the ETA's average-file term. Measured before fixing: a 5 MiB transfer
  recorded 10 MiB. The duplicate append (there since 14.0 — #150 only rewrote
  the line) is gone, and nine regression tests pin every byte to exactly one
  entry — with a negative control showing 6 of them fail on the unfixed code. Thanks
  to [@snowyukitty](https://github.com/snowyukitty) (#172, #175).
- **The `E501` comment in `ruff.toml` claimed line length was "handled above
  via line-length".** It is not handled anywhere: with `E501` switched off the
  `line-length` value is a setting nothing reads, and CI runs `ruff check`
  only — `ruff format` appears in no workflow. The comment now says so.
  Verified with the CI's own `ruff==0.16.1` pin: a 206-character line passes
  the repo config untouched. Thanks to
  [@FlaggedATX](https://github.com/FlaggedATX) (#79, #171).
- **The `Extractors` slider implied a concurrency datanodes never gets.** It sits
  under "COMMON — BOTH METHODS", but datanodes pages are capped by the `Pages`
  setting (1–8), so setting 32 extractors bought nothing there — measured on the
  run that opened the issue, fuckingfast kept ~40 of 48 download slots busy while
  datanodes kept ~4. The control now carries a live note reading the effective
  limit, `min(Extractors, Pages)`, updating from either slider and relabelled on
  a language switch. The cap itself is deliberately unchanged: several identities
  from one IP read as a bot farm to Turnstile. Thanks to
  [@yhuikzdtguioaert](https://github.com/yhuikzdtguioaert) (#83, #169).
- **`docs-cli-check.yml` did not watch its own file on pull requests**, only on
  push, so an edit to that workflow arrived with an empty check list. With #165
  this completes the set: every configuration file that controls CI now triggers
  the job it configures. Thanks to [@StefStrg](https://github.com/StefStrg) (#93, #168).
- **The two files that control what CI checks were the two files CI did not
  watch.** `ruff.toml` and `pytest.ini` matched no workflow's `paths` filter, so
  a pull request touching only one of them ran no jobs at all — a rule could
  have been added to ruff's ignore list, or the warning filter broadened to hide
  every deprecation, and the checks would have stayed green and silent. Both are
  now in the filter. Verified on `main` with a commit touching `ruff.toml` alone:
  `Lint` fires, `Docs CLI Check` correctly does not. Thanks to
  [@nightcityblade](https://github.com/nightcityblade) (#164, #165).
- **Four places still said 14.x or 4.0.** `SECURITY.md` listed the 14.x line as
  the supported one, a numbering the project left behind at V2; `web/index.html`
  and the `app.js` fallback and demo mode showed v4.0; the bug-report form
  suggested `v14.1` as an example. They now say 4.x and v4.2, matching `VERSION`
  in `moon_download.py`.

## [4.1] — 2026-08-12

A maintenance release, and the first one written entirely by other people: every
entry below came from an outside contributor. Two are bugs you can hit in normal
use — a full disk, and the Stop button — and the rest make the project harder to
break by accident.

### Added
- **`moon_cli.py` reports the run's outcome in its exit code.** It previously
  exited 0 whenever the run completed, whether one file failed or all of them
  did, and 0 on Ctrl-C, so a script had no way to tell success from total
  failure. The codes are `0` every file succeeded, `1` some failed (also a run
  stopped by a full disk, and an interrupt), `3` every URL failed, and `2` a
  pre-flight problem that stopped the run from starting. Documented in
  `docs/CLI.md` and covered by `tests/test_cli_exit_codes.py`.
  Thanks to [@AdvaitVarhade](https://github.com/AdvaitVarhade) (#32, #153).

### Changed
- **The two pre-flight errors in `moon_cli.py` moved from exit code 1 to 2** — a
  missing `--urls` file, and a file containing no URLs. This matches argparse,
  which already exits 2 on a usage error. Scripts testing for a non-zero status
  are unaffected; one testing for `1` specifically needs updating (#153).
- **`pytest.ini`**, the project's first pytest configuration, carrying one
  narrowly-matched `filterwarnings` entry for the `aiohttp.BasicAuth`
  deprecation. The call itself has to stay — `proxy_auth` accepts nothing else,
  and moving the credentials into a header breaks HTTPS proxies, which aiohttp
  authenticates on the `CONNECT` request rather than inside the tunnel. The
  filter matches that one message rather than the category, so an unrelated
  deprecation is still reported. Thanks to
  [@Divesh-Kshirsagar](https://github.com/Divesh-Kshirsagar) (#151, #161).

### Fixed
- **A full destination disk no longer burns bandwidth it cannot write.** `ENOSPC`
  was caught by the same catch-all that handles ordinary transfer errors, so the
  queue kept going and the retry machinery kept re-fetching data that could never
  land — measured on the run that opened the issue: 46 files, each downloading
  for ~236s before failing, ~12 GB pulled and discarded, with nothing on screen
  saying why. The first `ENOSPC` is now detected by `errno` and published as a
  run-level fatal state; queue intake and retries stop, active transfers unwind
  at their next write boundary, and the live log names the folder and the
  shortfall. Interrupted files keep their `.tmp` and stay resumable, and only the
  URL that triggered it is recorded as failed — files stopped as a consequence
  are reported `aborted` rather than each being blamed individually. Writes loop
  over a `memoryview`, because a short write on a nearly-full disk returns a
  count instead of raising and would otherwise truncate the file silently.
  Thanks to [@shard872](https://github.com/shard872) (#116, #150).
- **Stop now interrupts downloads already in flight.** `Engine.stop()` set the
  stop flag and closed Chrome, but a transfer that had already started ran to
  completion — on a large file the button appeared to do nothing for minutes.
  The engine keeps a registry of the kill event belonging to each active
  download and signals them with `loop.call_soon_threadsafe(kill_evt.set)`,
  which is what setting an `asyncio.Event` from the calling thread requires;
  entries are discarded in a `finally:` so the set cannot grow over a long run.
  A stop is reported as `stopped` rather than as a stall kill, so the retry path
  no longer re-queues the file and undoes it. The partial `.tmp` is kept and
  stays resumable, and `failed_links.txt` is not written for a run you ended
  yourself. Thanks to [@Allen58562](https://github.com/Allen58562) (#65, #149).
- **`ruff` ran five times per pull request**, once inside each Python version of
  the byte-compile matrix, checking identical work every time — a linter's result
  does not vary with the interpreter it is installed under, and `ruff.toml` sets
  `target-version = "py310"` regardless. It is now a standalone job that runs
  once. The `ruff==0.16.1` pin is unchanged, which is the point: an unpinned
  linter turns unrelated pull requests red the day upstream adds a rule.
  Thanks to [@nightcityblade](https://github.com/nightcityblade) (#81, #158).
- **A test assertion that could not fail.** `assert result["ok"] == len(urls)`
  was shared by four tests in `tests/test_no_chrome.py`. Through the two `run_cli`
  callers `ok` was fabricated — the stubs write no files, so the helper
  substituted `len(urls)` and the assertion compared a number with itself.
  Through the two `run_engine` callers it is real, taken from the engine's own
  counter. It is now asserted inline in the engine tests only. Thanks to
  [@XEDAB](https://github.com/XEDAB) (#155, #157).
- **The test suite could have made real network requests.** `tests/conftest.py`
  stubbed `download_file` on `moon_cli` only — that line sat outside the loop
  that patches both front-ends, so `moon_engine` kept the real function. Nothing
  failed, because the engine tests run in link-extraction mode and never
  download, so the suite's no-network promise was holding by accident. The stub
  is now inside the loop. Thanks to [@XEDAB](https://github.com/XEDAB) (#160, #162).

### Removed
- **The `THEME` colour palette at the top of `moon_engine.py`** — fifteen
  constants with no references anywhere. `moon_engine.py` was once *generated*
  from a tkinter GUI (`moon_tk.py` via `build_engine.py`, both deleted in
  `5f172d3`), and the palette was that GUI's, compiled into the output; deleting
  the generator never touched what it had produced. The live interface takes its
  colours from CSS custom properties in `web/styles.css`, which shares not one
  hex value with the block. Thanks to
  [@AashishGupta2007](https://github.com/AashishGupta2007) (#145, #159).

## [4.0] — 2026-08-05

Both providers changed the way they hand out links and every download stopped.
This release is the repair. The GUI is unchanged since 3.0.

### Fixed
- **datanodes.to removed step 1.** The share URL used to return a form whose
  submit carried `name="method_free" value="Free Download >>"`; the page now
  answers with step 2 directly, tokens already minted, and says so on screen
  ("STEP 2 OF 2"). The extractor waited 22s for `#downloadReveal` and
  `#method_free`, timed out and gave up before ever reaching the trigger chain
  that was already working — the failing runs are 22.5s per link against a 22.0s
  budget. It now waits for whichever shape the server sends and branches on the
  page rather than on an assumption; the old two-step path is still taken when
  the old markup arrives. Skipping the obsolete POST also matters on its own: a
  second `POST /download` re-runs SecSave and invalidates the token step 2 is
  holding, so the run was destroying its own session.
- **The wait now covers the operator's reaction time.** On the new shape the
  controls only appear once Cloudflare has been answered, and 22s is not a human
  budget. It is `max(step-1 budget, manual captcha budget)` — the GUI's Captcha
  slider, 30-600s.
- **fuckingfast.co put Turnstile in front of `POST /f/<id>/go`.** The endpoint
  answers `403 captcha verification failed` without a `cf-turnstile-response`
  token, which no TLS fingerprint can mint. Ruled out first: it is not the TLS
  impersonation (the page itself returns 200) and not a missing session (same
  cookies, and an empty token field, both still 403). There is no official
  alternative — no API, no docs, no premium tier, no registration, and the
  bundle exposes only upload endpoints. Links that are refused now fall through
  to the browser the app already opens for datanodes. **A batch fuckingfast
  still serves over plain HTTPS never opens a window**, so the rule that
  `tests/test_no_chrome.py` exists to protect still holds.
- **The Turnstile auto-click had no target on fuckingfast.** The widget locator
  looked for `.cf-turnstile` as a class and for an iframe whose `src` contains
  `challenges.cloudflare`; fuckingfast uses it as an **id** and its challenge
  iframe carries no `src` at all, so both lookups missed and the box was never
  clicked — visible on screen, sitting there untouched. It now also matches
  `#cf-turnstile` and `[data-sitekey]`.
- **The fuckingfast page usually has nothing to solve.** Its trigger is
  `click[!!window.turnstileToken || !!window.dlCleared]` — note the OR — so
  waiting for a token waits for something that often never comes. The flow now
  clicks rather than waits, closes the ad tab the first click opens, and presses
  again, which is what a person does. Measured: the flag never arms and the
  click submits anyway.
- **Per-link browser contexts are gone from that path.** The first version gave
  each link its own `browser.new_context()` — the v14.6 mistake already recorded
  above `acquire_lane`, where several identities from one IP read as a bot farm
  and Turnstile answers with a hard failure. It goes through the same pooled
  context datanodes uses: one profile, one cookie jar, one `cf_clearance`.
- **Popup and route handlers are page-scoped.** Registering them on the shared
  context added one more of each per link; after the first extraction the next
  one stalled. Bound to the page, they die with it. This is what took the
  sequence from 1/3 to 3/3.

### Verified
- datanodes: 5/5 through the CLI end to end, and 2/2 extraction
- fuckingfast: 3/3 consecutive, 6.8-9.7s per link, auto-solve only
  (`MOON_DN_CAPTCHA_WAIT=0`, so no manual tick was possible)
- both providers together: 4/4
- `pytest tests/ -q`: 24 passed

## [3.0] — 2026-08-02

### Added
- **`constraints.txt`**, the tested dependency set including transitives, for a reproducible
  install: `pip install -r requirements.txt -c constraints.txt`. `docs/QUICKSTART.md`
  documents both modes (#136, @PomPomSaturin)
- **A `dependency-contract` CI job** that fails when any runtime requirement lacks an upper
  bound, and installs both the constrained and unconstrained sets under `pip check`. The
  bounds were added once in #12 and silently lost in an unrelated engine rewrite; this is what
  stops that happening again (#136, @PomPomSaturin)
- CI now runs on Python **3.13 and 3.14** as well as 3.10-3.12. The project advertises 3.10+
  and two of the versions covered by that promise had never been exercised — including the
  one development happens on. All five pass (#129, @Vam-si-krish)
- **A cold open.** The mark draws itself on as a vector, the wordmark resolves out of a
  blur, a raking beam crosses the field, and the card cascade is *held* — not merely
  delayed — until it hands over. Under two seconds, ended instantly by any key or click,
  and removed from the DOM when it finishes.
- **The mark is an SVG and it moves.** Crescent and orbit are separate shapes, so the ring
  tilts continuously: the minor radius is what animates, which reads as a rotation in
  depth. The same drawing now serves the topbar, the cold open and the empty state, and
  the PNG survives only as the favicon.
- **A hero band replaces the four stat cards.** The rate is a 49px figure with the plot
  spanning the card underneath; completed, downloaded and ETA are reference and sit small.
- **The settings column is one surface.** Five floating cards became four sections of a
  single panel divided by a hairline, with Start built into the same object.
- **Transfer rows carry their provider**, read off the source URL, and their weight follows
  their state: what is moving gets room and a brighter name, what has finished tightens
  and recedes.
- **Filter box and state chips over the transfer list.** Presentation only — rows are
  hidden, and no count the engine owns is recomputed.
- **Drag and drop** of links or a `.txt` anywhere on the window, appended rather than
  replacing what is already there.
- **Keyboard shortcuts** — `Ctrl+Enter`, `Ctrl+O`, `/`, `?`, `Esc` — with a shortcut panel.
- **Copy the source link per row**, and an end-of-run summary that reads the last snapshot
  and can copy every failed link.
- **Idle motion.** The blooms drift, a glint travels the topbar hairline, the wordmark
  catches a sheen and Start shows one while it waits. All slow, and none of them claiming
  that anything is happening.

### Changed
- **One higher-contrast palette.** The dimmest text tier moves from `#55677f` to `#97a9c1`
  and the background photograph is pushed back — a real legibility gain in a bright room.
- **The speed plot.** The head dot leaves the SVG: the plot is drawn with
  `preserveAspectRatio="none"`, which was rendering a `<circle>` as a flat ellipse. The
  area wash comes down, and a recessive hairline marks the window mean, since a plot
  scaled to its own peak cannot otherwise tell steady from spiky. It is drawn only when
  there is signal to average.
- **View Transitions** on the Transfers/Log swap, behind a capability check.
- **Scroll-driven edge fades** on the scrollers, applied to the edge that actually has
  content past it; when a list does not overflow there is no mask at all.
- **The `prefers-reduced-motion` block is gone, deliberately.** Windows reports "reduce"
  whenever its own animation setting is off, and every version of honouring that here
  removed the thing the release is for — first the whole design, then the cold open, then
  the logo orbit and the wordmark sheen. The GUI now animates for everyone. Nothing
  flashes and every loop is slow, but this is a stated choice rather than an oversight,
  and a motion preference is the obvious thing to add if anyone asks for one.
- `VERSION` was still `v2.0` after the 2.1 release, so the app under-reported itself for a
  whole version. It now tracks the tag again, at `v3.0`.

### Fixed
- **The live speed read about nine times the real rate.** It divided the bytes in a 3-second
  window by the age of the *oldest retained sample*, which on bursty delivery collapses to a
  fraction of a second and publishes the burst's peak. Measured: 38 MB/s on screen against a
  median 4.2 MB/s in the same run's own report. It now divides by the observation window —
  `min(3.0, time since start)` — in all three places that carried the expression, including
  `moon_cli.py`, which keeps its own copy (#142, @XEDAB)
- **The proxy chip said "no proxy" until a run started**, even with a valid `proxies.txt`
  present — wrong information rather than missing information, on the one control whose
  failure is silent. Three states are now distinguished: no file, a file yielding nothing
  usable, and N loaded. The per-line parser was extracted so the pre-run count and
  `ProxyPool.load()` cannot disagree (#132, @8nt0n)
- **A failing browser worker aborted its siblings without saying which one failed.** Both
  gathers now collect exceptions and report each with its worker id, matching the straggler
  gathers that already did (#143, @PomPomSaturin)
- **Runtime dependencies have upper bounds again** — `aiohttp>=3.9,<4`, `playwright>=1.40,<2`,
  `curl_cffi>=0.7,<1`, with the lower bounds left where they were. Dependabot is set to
  `increase-if-necessary` so it stops proposing floor-only raises, which forbid old versions
  rather than permitting new ones (#136, @PomPomSaturin)
- **Every `except Exception:` in the extraction and engine layers now names what it catches or
  says why it cannot.** The last slice narrows the datanodes page flow to `PlaywrightError`
  and the CDP probe to `(URLError, OSError, JSONDecodeError, KeyError)`, completing the
  30-handler cleanup begun in #54 across four slices and three contributors
  (#130, @AdvaitVarhade)
- **Nothing said that proxies cover downloads only.** `_PROXY_POOL.next()` is consulted in one
  place — `download_file` — so the download session is proxied and nothing else is: the
  datanodes Chrome that answers the Turnstile challenge and the fuckingfast `curl_cffi`
  session both connect directly, from the user's own address, on every run. `README.md`,
  `docs/CLI.md`, `docs/CONFIGURATION.md` and `docs/FAQ.md` now state the scope, and name the
  symptom it produces: pages opening normally while every download fails is an unusable proxy
  list, not a broken extractor (#128, @basisworks)
- **Closing the app mid-run left Chrome alive.** Teardown only happened when a run ended
  normally: `Engine.stop()` set a flag and returned, the worker ran on a daemon thread, and
  the interpreter tore it down before `BrowserGate.aclose()` could execute — so the browser
  survived, still holding its profile lock. `stop()` now closes the gate from the caller's
  thread and waits briefly for the worker, and the gate refuses to reopen once closed, so a
  late worker cannot launch a second Chrome on the way out (#122, @Guflly)
- **The preview mock no longer ships identifiable sample content.** Its filenames named a
  specific title and a repack site, its link list carried them in readable URLs, and its
  destination path was a real one — and every screenshot in the README is rendered from
  that mock, so all of it was on display on the project front page. The sample data is now
  neutral (`sample-archive.partNN.rar`, opaque link ids, `D:\downloads`) and the
  screenshots have been regenerated from it.
- The mock reported `v2.0 - preview`, so the screenshots taken for the V3 release announced
  the previous version.

## [2.1] — 2026-08-01

### Added
- **CI runs on Python 3.10, 3.11 and 3.12, and lints with `ruff`.** The matrix uses
  `fail-fast: false` so one version failing still reports the others. `ruff.toml` selects
  `E`/`F`/`W`/`I` and parks the rules that fire on the codebase as it stands, each with its
  count and the reason — the goal is a baseline that catches regressions, not a reformat
  (#69, @Moferanoluwa)
- **Documentation-only pull requests are checked against the real CLI parser.** A new
  `Docs CLI Check` workflow triggers on `**.md` and runs `tests/test_docs_cli_flags.py`,
  which reads the true flag set from `moon_cli.py --help` at test time and fails on any
  `moon_cli.py` invocation in a tracked Markdown file that uses a flag the parser does not
  accept. Reading `--help` rather than hardcoding means adding a flag never requires
  touching the test (#70, @Moferanoluwa)
- `CONTRIBUTING.md` states what counts as a contribution here, what gets labelled `invalid`
  or `spam`, and that the bar does not move during Hacktoberfest (#72)
- `docs/CLI.md` — a reference for `moon_cli.py`: every flag, its default, and what it
  actually controls (#37, @kushin25)
- `moon_cli.py --version`, and the version is now recorded in both report flavours: the
  CLI log header and JSON report gained it, the engine JSON report gained it for parity.
  One `VERSION` constant, imported everywhere (#61, @Moferanoluwa)
- `docs/CLI.md` documented the pre-#48 `--proxies` behaviour — that a missing proxy file is
  silent — which is the opposite of what the code does now. The row and a new prose block
  distinguish the four real cases, including that the zero-yield warning fires for the
  implicit default too (#63, @Moferanoluwa)
- **The verification suite is a pytest suite.** The no-Chrome regression moved from a
  standalone script into `tests/test_no_chrome.py` with a shared `tests/conftest.py`, and CI
  runs `pytest tests/ -q` (#38, @pollychen-lab)

### Changed
- **The download engine exists once.** `download_file`, `Telemetry` and `ProxyPool` moved
  into `moon_download.py`; `moon_engine.py` and `moon_cli.py` now import them instead of each
  carrying their own copy (#41, @pollychen-lab). A fix in the download path is a one-file
  change from here on, and the two copies can no longer drift apart

### Fixed
- **Two links resolving to the same filename shared one `.tmp` and corrupted each other.** The
  destination was derived from the filename alone, so two transfers opened the same partial
  file and raced to rename it — visible on Windows as `WinError 32`, silent on POSIX, where
  `os.replace` does not refuse and the interleaved survivor was reported `ok`. Names are now
  reserved case-insensitively when each record is registered, before either transfer is
  scheduled, and the rename is reported in both front-ends (#119, @felix-windsor)
- **Mid-transfer failures never reached the screen.** A dead proxy, a dropped connection or a
  refused resume wrote a note that only appeared in `moontech_*.log` after the run, so a run
  sat at `0 KB/s` with no explanation. `download_file` now takes an optional `on_event`
  callback; the engine passes its log, the CLI prints, and the report keeps everything it had.
  Also fixes an `UnboundLocalError` when a connection failed before the first byte arrived
  (#120, @XEDAB)
- The eight `except Exception:` handlers in the Chrome-lifecycle slice of `moon_extract.py`
  are narrowed or explained; the CDP attach now catches `PlaywrightError` and the Chrome
  process teardown `(subprocess.TimeoutExpired, OSError)` (#118, @AashishGupta2007)
- **Datanodes extraction hung on every link and failed silently.** The host now serves step 2
  as a chain — *Free Download / Standard Speed* reveals *Start Download / Your file is ready*,
  and only the second starts the transfer — while the trigger handler latched after one click.
  The page was never unreadable: `DN_STEP2_JS` matched the new button on every poll and the
  latch discarded it, so each link burned the full 420s budget and returned nothing. The
  handler now tracks which labels it has clicked instead of whether it has clicked, so each
  new trigger in the chain gets exactly one press, capped by `DN_STEP2_MAX_CLICKS` (#111)
- **An unsupported host was retried like a network failure.** A link from any host the
  program does not handle matched neither dispatcher branch, so nothing ran, nothing was
  logged, and the URL went back on the queue to be tried again with backoff — burning two
  extra attempts and a worker slot on something that could never succeed, then reporting it
  as an ordinary failure. It now fails on the first dispatch with a message naming the host
  and the supported ones, and `moontech_*.log` records it distinctly from an extraction
  failure. The host names now live once in `moon_extract.py` instead of four times
  (#108, @Vam-si-krish)
- The headless CLI example in `README.md` documented `python moon_cli.py <url> ... -o <folder>`:
  positional URLs the parser never accepted, and a `-o` short flag that does not exist. It now
  reads `--urls` / `--output`, which are the real flags and both required (#53, @tomatotomata)
- **The documentation guard could not see the line it was written to catch.** `FLAG_RE` in
  `tests/test_docs_cli_flags.py` matched only `--long` flags, so the bogus `-o` above passed
  every check. It now validates single-dash flags against the parser as well (#104, @kocaemre)
- **A partial download was discarded in silence.** When a server answers `200` instead of
  `206` it is refusing the resume request, and the code correctly restarts from zero — but
  said nothing, so a multi-gigabyte transfer appeared to begin again for no reason. The
  restart is now recorded on the file's record and appears in `moontech_*.log`, with a
  regression test that fakes the `200` response without touching the network
  (#98, @XEDAB)
- **The CI byte-compile list was hand-maintained and had drifted.** The job named
  "Byte-compile every module" compiled an explicit list that stopped at
  `tests/test_no_chrome.py`, so `moon_download.py` — the shared download engine both
  front-ends import — was never compiled, along with two newer test files. It now derives
  the list from `git ls-files '*.py'`, which cannot drift and pulls in nothing untracked.
  The workflow also watches its own file now, so a change to it is actually checked
  (#77, @darlenepolek)
- The eight `except Exception:` handlers in the first slice of `moon_extract.py` are
  narrowed or documented: the `curl_cffi` import guard catches `ImportError`, the
  Playwright probes catch `PlaywrightError`, and the ones that must stay broad say why.
  The deferred playwright import is preserved, so a fuckingfast-only batch still never
  imports it (#82, @AdvaitVarhade)
- **The elapsed-time clock kept counting after a run finished.** `snapshot()` computed
  `elapsed_s` from `now - t0` unconditionally, so the GUI carried on ticking once the last
  file had landed. The engine now records `_t_end` in `_on_done()` — the single exit point
  for both a normal finish and a crash — resets it in `start()`, and freezes `elapsed_s` at
  `t_end - t0` once a run has ended (#73, @RubenSanosh)
- `docs/ARCHITECTURE.md` still said `moon_engine.py` and `moon_cli.py` each carry their own
  copy of the download engine. #41 made that untrue; the file table and the closing summary
  now describe `moon_download.py` (#68, @Moferanoluwa)
- The three `except Exception:` handlers in `moon_engine.py` now say why they are there. The
  report-save handler is narrowed to `except (OSError, TypeError)` — a write failure or a
  non-serializable field — instead of swallowing everything after a run that succeeded
  (#71, @Moferanoluwa)
- `AUTHORS.md` linked to a contributor profile that no longer exists, and cited an issue
  number in a column that otherwise lists merged pull requests. The contribution stays
  credited; only the dead link and the reference were corrected (#67)
- The documented verification commands pointed at `python test_no_chrome.py`, which stopped
  existing when the tests moved. They now point at `pytest tests/` (#43, NanoRisk6)
- `native_dialog` swallowed every exception, including a broken `_DIALOG_SRC`. It now catches
  only `subprocess.TimeoutExpired` and `OSError`, so a real failure surfaces instead of
  returning an empty path. Four other deliberate swallows in `moon_bridge.py`, `moon_cli.py`
  and `moon_download.py` now say why they are there (#54, @AdvaitVarhade)
- **`--proxies` failed silently.** A misspelled path, or a file in a format the parser did not
  recognise, loaded zero proxies and printed nothing — so a run started specifically to avoid
  direct connections made them anyway, with no indication. `ProxyPool.load()` now returns
  `(loaded, skipped)` and warns when an explicitly passed file is missing, when a file parses
  to zero proxies, and how many lines it skipped. The implicit `proxies.txt` stays quiet when
  absent, which is the normal no-proxy state (#48, @AdvaitVarhade)

## [2.0] — V2

The GUI moved off tkinter. Both extraction methods were rebuilt in the 14.2–14.8 line
and no longer share a mechanism, so the interface stopped pretending they do.

### Added
- **New GUI on Edge WebView2** (`web/index.html`, `web/styles.css`, `web/app.js`) — Chromium
  rendering: real anti-aliasing, real alpha, gradients, blur, GPU transitions
- `moon_bridge.py` — loopback HTTP host with a per-run token; launches Edge/Chrome with `--app`
  (a window with no tabs and no address bar), OS file dialogs, atomic `settings.json`
- `moon_engine.py` — the download engine with no GUI attached: `start()` / `stop()` /
  `snapshot(cursor)` / `scan_tmp()`, all JSON-able
- `build_engine.py` — generator that produces `moon_engine.py` from a pristine `moon_tk.py`,
  so there is one source of truth for the engine
- **Live transfer rows** — progress ring, state, percentage and instantaneous speed per file,
  fed by live `FileRecord`s (`done_bytes` / `live_mbs`, published ~4 Hz on their own window,
  kept separate from the stall detector's 60 s history)
- **English / Italian** switch, English by default; the engine ships numbers and a stage name,
  the page writes the sentence
- Fluid type scale (`clamp()`): the interface scales with the window instead of staying at an
  8 px ink height on a 2560×1440 screen
- `test_no_chrome.py`, `integration_http.py`, `integration_web.py`, `render_gui.py` — the verification suite.
  `test_no_chrome.py` stubs Chrome and the network at the `moon_extract` boundary, so it needs no
  browser, no display and no Playwright install, and covers the engine, the CLI and (statically)
  `moon_tk.py`
- `moon_extract.BrowserGate` — the deferred launch: `get()` opens Playwright and Chrome on first
  demand, collapses concurrent first calls onto one instance, and tears both down in order
- Byte-based ETA, host split of the pasted links, per-host colouring in the link editor,
  `proxies.txt` count and `.tmp` resume count in the status bar

### Changed
- **Chrome is opened lazily** — on the first datanodes link, never before. The decision lives in
  `moon_extract.BrowserGate` and is shared by the WebView engine, the Tk GUI and the CLI
- `Captcha` default 240 s → **30 s**, `Pages` default 3 → **8**
- Settings and pasted links persist across restarts in `settings.json`
- Every value the GUI sends is coerced and clamped in `Engine.apply_cfg()` before it reaches
  a semaphore
- `moon_tk.py` (the tkinter GUI) still runs unchanged from `start_tk.bat`; the only edit it took is
  the lazy launch, so the two GUIs and the CLI cannot drift apart on it
- `moon_cli.py --browsers` is documented as what it always was: parallel extraction workers, not
  one browser each
- CI byte-compiles every module, runs `test_no_chrome.py`, and regenerates `moon_engine.py` from
  `moon_tk.py` to prove the two have not drifted
- **Files renamed** so every name is English and says what it is:
  `avvia.bat` → `start.bat`, `avvia_tk.bat` → `start_tk.bat`, `gen_1.py` → `moon_tk.py`,
  `gen_cli.py` → `moon_cli.py`, `apply_web_v16.py` → `build_engine.py`
- **The repository is English throughout** — launcher output, engine warnings, Tk labels, OS dialog
  titles, module docstrings and test assertions. The GUI's runtime EN/IT switch is unaffected
- Documentation restructured: the two Italian guides became
  [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md),
  [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md) and
  [`docs/ENGINEERING_NOTES.md`](docs/ENGINEERING_NOTES.md), and the README carries a documentation
  index

### Fixed
- **fuckingfast batches launched Chrome.** Every front-end called `open_browser()` once per worker
  at the top of the run, before reading a single URL, so a pure-HTTP batch paid ~1.5 s of Playwright
  driver boot and put a Chrome window on screen — visible, because Turnstile issues no token to a
  headless build, so datanodes forces `headless=False` and every launch is therefore seen
- On the fallback path (no real Chrome found) each worker got its **own** Playwright Chromium while
  the extraction layer only ever used one shared context — N browsers, one of them used
- Transfer count showed the row cap (40) instead of the transfers in flight — a 124-file
  session reported "40 active"
- The Log tab rendered the transfer list on top of the log: `.files { display: grid }` outranks
  the user-agent `[hidden]` rule
- Progress rings always rendered empty: a CSS declaration beats an SVG presentation attribute,
  so `setAttribute("stroke-dasharray")` lost to the stylesheet
- Loopback API replied 403 without draining the request body, so the next keep-alive request on
  that connection was parsed as garbage and answered 501

### Removed
- **The tkinter GUI** (`moon_tk.py`, `start_tk.bat`) and **`build_engine.py`**, the generator
  that produced `moon_engine.py` from it. Keeping it meant maintaining a second interface for
  the same engine — and, worse, it made the legacy GUI the source of truth for the modern
  engine. `moon_engine.py` is now a normal module. `pillow` drops out of the requirements
  with it
- `apply_patch.py` — the v14.1 → v14.8 migration patcher. Against the current tree it
  half-applies instead of failing: in testing it silently reverted `moon_cli.py`'s imports
  to the pre-`BrowserGate` API
- `prep_assets.py` — one-shot asset builder whose inputs (the raw renders) were never in
  the repo; the assets it produced are committed
- Three orphan v14 screenshots in the repo root that nothing linked

## [15.0]

### Added
- `moon_ui.py` — the tkinter layer rebuilt from scratch: canvas-drawn cards, sliders, progress
  lanes, sparkline, status pill and per-file rows
- `apply_ui_v15.py` — exact-string patch that swaps the GUI layer and leaves the async engine
  byte-identical
- Generated brand assets (`assets/mark.png`, `assets/backdrop.png`) with `prep_assets.py`

### Known limits (the reason V2 exists)
- Tk's canvas has no anti-aliasing and no alpha channel: arcs, rounded corners and glows
  render as steps and bands
- Absolute type and geometry: on a large monitor the interface stays small and the layout
  does not redistribute

## [14.8]

### Changed
- **GUI settings split per method.** One "Browsers" slider described an architecture that no
  longer existed: fuckingfast opens no browser at all, datanodes is Chrome + Turnstile.
  Three panels instead: common, datanodes, fuckingfast
- datanodes knobs (`Pages`, captcha wait, Chrome path, API key) moved from environment
  variables to the GUI and are pushed into the extraction layer on every run through
  `moon_extract.configure()` — no more `setx` and restart

## [14.7]

### Changed
- Back to **one shared Chrome window**. Separate windows meant separate identities, and
  Cloudflare re-challenged each of them; one window and one profile means one `cf_clearance`

## [14.6]

### Fixed
- **The shared browser died after ~80 sequential extractions** and every later extraction
  stayed broken for the rest of the session, because nothing checked whether it was still
  alive. `open_browser()` now verifies `is_connected()` on every call and respawns the
  instance transparently
- Too many heavy tabs on one window slowed everything down: tabs are pooled per lane instead
  of opened per extraction

## [14.4]

### Added
- **fuckingfast.co over curl_cffi** — Chrome TLS fingerprint plus the `hx-redirect` header,
  ~0.25 s per link, no browser and no captcha. Without it Cloudflare answers 403 on every link
- **datanodes.to on real Chrome** driven over CDP with a persistent profile, instead of the
  Playwright Chromium: the profile is the point, because the Turnstile clearance survives
- Optional datanodes **premium API key** — a single JSON GET, no browser, no captcha
- `moon_extract.py` — the extraction layer split out of `gen_1.py`, shared by the GUI and the CLI

### Changed
- `curl_cffi` is now a hard requirement for fuckingfast.co

## [14.1] — V1

### Added
- Stall detection with automatic lane kills for genuinely slow downloads
- Per-URL retry with exponential backoff
- Live telemetry with `.log` and `.json` output
- CLI variant (`gen_cli.py`) for headless / multi-IP deployment
- Ad overlay bypass and popup dismissal on datanodes.to

### Changed
- Default browser worker count tuned to 16 for typical 40+ file sessions
- Improved dead-link detection so failures fail fast instead of timing out
- Resource blocking widened to cover more analytics/ad domains

### Fixed
- Resume interrupted downloads via `.tmp` files instead of restarting
- Range-header edge case when server returns 200 instead of 206

## [14.0]

### Added
- Initial public release
- datanodes.to and fuckingfast.co provider support
- Tkinter GUI with dual progress bars and color-coded log
