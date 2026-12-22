'''
tests/test_browser.py
Author: maymeridian
Description: Drive the real page in headless Edge or Chrome, with the microphone fed from a WAV.
             - Skipped when Playwright isn't installed (`pip install -e ".[e2e]"`) or neither
               browser is on the machine.
             - The server runs in a thread on a free port, on a fresh data folder per test.
'''

import socket
import threading
import time

import httpx
import numpy as np
import pytest
import soundfile as sf
import uvicorn
from synth import ARCTIC, SR, TWO_PEOPLE, compilation, voice

from echo_voice.server import create_app

sync_api = pytest.importorskip("playwright.sync_api")


@pytest.fixture
def server(tmp_path):
    """The app on a free local port, run by uvicorn in a thread; yields its address."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(
        uvicorn.Config(
            create_app(tmp_path / "data"),
            host="127.0.0.1",
            port=port,
            log_level="warning",
        )
    )
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    while not srv.started:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    thread.join(timeout=5)


def open_page(tmp_path, samples):
    """A page in headless Edge or Chrome whose microphone plays `samples` in a loop."""
    # 1. The microphone: a file the browser plays as one.
    mic = tmp_path / "mic.wav"
    sf.write(mic, samples, SR, subtype="PCM_16")
    args = [
        "--use-fake-ui-for-media-stream",
        "--use-fake-device-for-media-stream",
        f"--use-file-for-fake-audio-capture={mic}",
    ]
    with sync_api.sync_playwright() as p:
        # 2. Edge, or Chrome if Edge is not installed.
        browser = None
        for channel in ("msedge", "chrome"):
            try:
                browser = p.chromium.launch(channel=channel, headless=True, args=args)
                break
            except Exception:  # noqa: BLE001, S112 (whichever of the two browsers is installed)
                continue
        if browser is None:
            pytest.skip("neither Edge nor Chrome is installed")
        # 3. A page that records every error. A browser dialog counts as one: Echo asks its
        # questions on the page (answer), because they would name 127.0.0.1 in the app.
        context = browser.new_context(permissions=["microphone"])
        page = context.new_page()
        page.errors = []
        page.on("pageerror", lambda exc: page.errors.append(str(exc)))
        page.on("console", lambda msg: msg.type == "error" and page.errors.append(msg.text))
        page.on("response", lambda r: r.status >= 400 and page.errors.append(f"{r.status} {r.url}"))

        def refuse(dialog):
            """Record a browser dialog as an error, and close it."""
            page.errors.append(f"browser dialog: {dialog.message}")
            dialog.dismiss()

        page.on("dialog", refuse)
        # 4. Every time the page asks the browser for a microphone, and which one it asked
        # for.
        page.add_init_script(
            "window.micAsks = [];"
            " const real = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);"
            "navigator.mediaDevices.getUserMedia = (c) => {"
            " window.micAsks.push(c.audio.deviceId?.exact ?? null); return real(c); };"
        )
        yield page
        browser.close()


@pytest.fixture
def page(tmp_path):
    """A page whose microphone plays the synthetic voice at 140 Hz."""
    yield from open_page(tmp_path, voice(f0=140))


@pytest.fixture
def silent_page(tmp_path):
    """A page whose microphone hears nothing."""
    yield from open_page(tmp_path, np.zeros(SR, dtype=np.float32))


def record(
    page,
    button: str,
    seconds: float = 2.5,
    check_live: bool = False,
    fresh: bool = False,
) -> None:
    """Record for `seconds` with `button`, clicking it to start and again to stop.

    `check_live` checks the live pitch while recording; `fresh` restarts the microphone first."""
    if fresh and page.is_visible("#mic-off"):
        # The microphone stays open between takes, and the fake one keeps looping its file.
        # Turning it off first starts the file again, so two takes hear the same thing.
        # The browser needs a moment to let go of the device, or it carries on where it was.
        page.click("#mic-off")
        page.wait_for_timeout(1500)
    page.click(button)
    page.wait_for_function("document.querySelector('#status').textContent.startsWith('Recording')")
    page.wait_for_timeout(seconds * 1000)
    if check_live:  # the fake mic plays a 140 Hz voice; the target sits at 120 Hz
        text = page.text_content("#live-text")
        assert "You: 1" in text and "target about 12" in text and "go lower" in text, text
    page.click(button)


def answer(page, yes: bool = True, text: str | None = None) -> None:
    """Answer the question over the page: go ahead, with `text` typed in its box, or cancel."""
    page.wait_for_selector("#ask[open]")
    if text is not None:
        page.fill("#ask-input", text)
    page.click("#ask-yes" if yes else "#ask-no")
    page.wait_for_selector("#ask:not([open])", state="attached")


def hold(page, url: str) -> list:
    """Hold the page's next requests to `url`; each is in the list returned, to be let go
    with continue_()."""
    held = []
    page.route(url, lambda route: held.append(route))
    return held


def wait_until(page, done, seconds: float = 20) -> None:
    """Wait until `done()` is true, letting the page carry on meanwhile."""
    deadline = time.time() + seconds
    while not done():
        assert time.time() < deadline
        page.wait_for_timeout(50)


def make_voice(page, server, name: str) -> None:
    """From a fresh start: the first-voice form, then the voice's page."""
    page.goto(server)
    page.wait_for_selector("#empty:not([hidden])")
    page.fill("#first-voice-name", name)
    page.click("#first-voice-form button[type=submit]")
    page.wait_for_selector("#voice:not([hidden])")
    assert page.text_content("#voice-name") == name


def a_line(server, tmp_path, name: str = "Mic") -> None:
    """A voice called `name` with the synthetic voice as its one line, added through the API."""
    made = httpx.post(f"{server}/api/voices", json={"name": name}).json()
    clip = tmp_path / "target.wav"
    sf.write(clip, voice(), SR, subtype="PCM_16")
    httpx.post(
        f"{server}/api/targets",
        params={"name": "clip", "voice": made["id"]},
        content=clip.read_bytes(),
        timeout=120,
    )


def two_lines(server, tmp_path) -> list[dict]:
    """A voice "Two" with two lines of the synthetic voice, at 120 and 240 Hz."""
    made = httpx.post(f"{server}/api/voices", json={"name": "Two"}).json()
    lines = []
    for f0 in (120, 240):
        clip = tmp_path / f"line{f0}.wav"
        sf.write(clip, voice(f0=f0), SR, subtype="PCM_16")
        params = {"name": f"line at {f0}", "voice": made["id"]}
        body = clip.read_bytes()
        answer = httpx.post(f"{server}/api/targets", params=params, content=body, timeout=120)
        lines.append(answer.json())
    return lines


def a_real_line(server) -> dict:
    """A voice "Real" with bdl's a0001 as its one line, added through the API; the line."""
    made = httpx.post(f"{server}/api/voices", json={"name": "Real"}).json()
    clip = ARCTIC / "bdl_arctic_a0001.wav"
    return httpx.post(
        f"{server}/api/targets",
        params={"name": "clip", "voice": made["id"]},
        content=clip.read_bytes(),
        timeout=180,
    ).json()


def open_the_line(page, server) -> None:
    """From the home page: the first voice, then its first line to practise."""
    page.goto(server)
    page.click("#voices .voice-btn")
    page.wait_for_selector("#voice:not([hidden])")
    page.click("#voice-lines .vline .practise")
    page.wait_for_selector("#practice:not([hidden])")


def warm_up(page) -> None:
    """Warm up until the live pitch shows, then stop."""
    page.click("#warmup")
    page.wait_for_function("document.querySelector('#status').textContent.startsWith('Warming up')")
    page.wait_for_function(
        "document.querySelector('#live-text').textContent.startsWith('You:')",
        timeout=10000,
    )
    page.click("#warmup")
    page.wait_for_function(
        "document.querySelector('#status').textContent.startsWith('Warm-up done')"
    )


# --- A VOICE AND ITS LINES ---


def test_make_a_voice_add_a_clip_and_practise_it(server, page, tmp_path):
    """A first voice gets a clip as its line, takes on it are scored, and the line is edited."""
    clip = tmp_path / "target.wav"
    sf.write(clip, voice(), SR, subtype="PCM_16")

    # 1. Make a voice: it has no score, and needs three lines for one.
    make_voice(page, server, "Synthetic")
    assert page.text_content("#voices .voice-btn .name") == "Synthetic"
    assert "No voice score yet" in page.text_content("#score-card")
    assert page.is_disabled("#run-check")  # it needs three lines
    assert "Add 3 more lines" in page.text_content("#score-card")

    # 2. Add the clip as its first line.
    page.set_input_files("#new-file", str(clip))
    page.wait_for_selector("#trim:not([hidden])")
    page.click("#trim-use")
    page.wait_for_selector("#practice:not([hidden])", timeout=60000)
    assert page.text_content("#crumb") == "‹ Synthetic"
    assert not page.is_visible("#line-form") and not page.is_visible("#result")

    # 3. Record a take: the score, its parts, and one thing to work on.
    record(page, "#record", check_live=True)
    page.wait_for_selector("#result:not([hidden])", timeout=20000)
    assert not page.is_visible("#live")
    first = int(page.text_content("#overall"))
    assert 0 <= first <= 100
    assert page.locator("#components li").count() == 7  # six parts of the score, and gender read
    assert "Gender read" in page.text_content("#components li.extra")
    assert "baseline" in page.text_content("#score-note")
    # The coach names one thing to work on; it's highlighted among the parts.
    assert page.text_content("#coach-focus").startswith("Work on ")
    assert page.locator("#components li.focus").count() == 1

    # 4. Pick the focus by hand: the next take reports on it.
    page.click("#focus-chips button:has-text('Melody')")
    assert page.text_content("#coach-focus") == "Work on melody (your pick)"
    record(page, "#record")
    page.wait_for_selector("#history:not([hidden])", timeout=20000)
    assert page.locator("#takes button").count() == 2
    assert "worked on melody" in page.text_content("#coach-progress")
    # Each part shows its change since the last take.
    assert page.locator("#components .delta").first.text_content() != ""
    page.click("#focus-chips button:has-text('Auto')")

    # 5. Reloading brings the same line and its latest take back.
    page.reload()
    page.wait_for_selector("#result:not([hidden])")
    assert page.locator("#takes button").count() == 2

    # 6. Correct the words by hand; they survive a reload.
    edited = "document.querySelector('#target-line').textContent.includes('a made up line')"
    page.click("#edit-line")
    page.fill("#line-input", "a made up line")
    page.click("#line-form button[type=submit]")
    page.wait_for_function(edited)
    page.reload()
    page.wait_for_function(edited)

    # 7. Back on the voice's page, the line is listed with its scores, and can be deleted.
    page.click("#crumb")
    page.wait_for_selector("#voice:not([hidden])")
    assert "a made up line" in page.text_content("#voice-lines .vline")
    assert "2 takes" in page.text_content("#voice-lines .vline small")
    page.click("#voice-lines .vline .practise")
    page.wait_for_selector("#practice:not([hidden])")
    page.click("#delete-target")
    answer(page, yes=False)  # changed my mind: it is still there
    assert page.is_visible("#practice")
    page.click("#delete-target")
    answer(page)
    page.wait_for_selector("#voice:not([hidden])")
    assert "No lines yet" in page.text_content("#voice-lines")
    assert page.errors == []


def test_a_long_clip_is_trimmed_to_the_line(server, page, tmp_path):
    """A clip over the length limit is trimmed by hand to the part that is the line."""
    # 1. About 45 s: over the limit, but under a minute.
    clip = tmp_path / "long.wav"
    sf.write(clip, np.tile(voice(), 25), SR, subtype="PCM_16")
    make_voice(page, server, "Long clip")
    page.set_input_files("#new-file", str(clip))
    page.wait_for_selector("#trim:not([hidden])")
    assert page.eval_on_selector("#trim-end", "e => Number(e.value)") == 30  # starts at the limit

    # 2. 40 s is too long; 2 s to 8 s will do.
    page.eval_on_selector(
        "#trim-end",
        "e => { e.value = 40; e.dispatchEvent(new Event('input')); }",
    )
    assert page.is_disabled("#trim-use")
    page.eval_on_selector(
        "#trim-start",
        "e => { e.value = 2; e.dispatchEvent(new Event('input')); }",
    )
    page.eval_on_selector("#trim-end", "e => { e.value = 8; e.dispatchEvent(new Event('input')); }")
    assert "6.0 s selected" in page.text_content("#trim-len")

    # 3. The line is what was chosen.
    page.click("#trim-use")
    page.wait_for_selector("#practice:not([hidden])", timeout=60000)
    duration = page.evaluate("fetch('/api/targets').then(r => r.json()).then(t => t[0].duration)")
    assert 4 < duration <= 6.05  # trimmed of silence at the edges too
    assert page.errors == []


def test_record_a_clip_from_the_microphone(server, page):
    """A clip recorded from the microphone goes through the trimmer to become the line."""
    make_voice(page, server, "From mic")
    record(page, "#new-record")
    page.wait_for_selector("#trim:not([hidden])", timeout=20000)
    page.click("#trim-use")
    page.wait_for_selector("#practice:not([hidden])", timeout=60000)
    assert page.text_content("#crumb") == "‹ From mic"
    assert page.errors == []


def test_a_long_recording_becomes_lines_to_add_to_the_voice(server, page, tmp_path):
    """A long recording becomes lines: once it is chosen whose voice it is, the best are added
    by themselves, and practised."""
    # 1. A recording of about 72 s: over a minute, so it is split into lines.
    path = tmp_path / "Voice lines.wav"
    sf.write(path, compilation(tail=50.0), SR, subtype="PCM_16")
    make_voice(page, server, "Brad")
    page.set_input_files("#new-file", str(path))
    page.wait_for_selector("#recordings .recording")
    assert "Voice lines" in page.text_content("#recordings")

    # 2. bdl's four lines and slt's one: whose voice is it? His best lines are then added by
    #    themselves, enough for a voice check, and the page turns to them.
    page.wait_for_selector("#choose-card:not([hidden])", timeout=180000)
    assert "Several people speak" in page.text_content("#status")
    page.locator("#choose-list .person").first.locator(".btn").click()
    page.wait_for_function(
        "document.querySelector('#status').textContent.startsWith('Done')",
        timeout=120000,
    )
    assert page.is_visible("#voice-lines")
    assert page.locator("#voice-lines .vline").count() == 4
    found = page.evaluate("fetch('/api/sources').then(r => r.json()).then(s => s[0].count)")
    assert found == 5
    assert f"{found} lines found · 4 added" in page.text_content("#recordings")
    assert page.locator("#voice-lines .vline input:checked").count() == 4
    assert page.is_enabled("#run-check")
    assert "Every clear line" in page.text_content("#suggestions")  # slt's isn't his
    assert page.is_hidden("#autopick")

    # 3. The recording's own list of lines, searched and played.
    page.click("#voice-tabs [data-tab=add]")
    page.click("#recordings .btn")
    page.wait_for_selector("#source:not([hidden]) #lines .line-item")
    assert page.text_content("#source-crumb") == "‹ Brad"
    assert f"{found} lines in 1:12" in page.text_content("#source-status")
    # Never slt's line.
    assert 1 <= page.locator("#suggested .line-item").count() <= 4
    # Only the voice's own lines, until everyone's are asked for.
    page.uncheck("#only-good")
    assert page.locator("#lines .line-item").count() == found - 1
    page.select_option("#line-who", "all")
    assert page.locator("#lines .line-item").count() == found
    assert page.text_content("#lines .line-item:last-child .speaker-tag") == "person 2"
    page.fill("#line-search", "danger trail")
    assert page.locator("#lines .line-item").count() == 3  # bdl reads a0001 twice, slt once
    page.fill("#line-search", "")
    page.click("#lines .line-item:first-child .play")
    page.wait_for_function(
        "document.querySelector('#lines .play').textContent === '▶'",
        timeout=10000,
    )

    # 4. A line not added yet opens in the trimmer; one added already opens to practise.
    assert page.text_content("#lines .line-item:last-child .practise") == "Add"  # slt's, not added
    page.click("#lines .line-item:last-child .practise")
    page.wait_for_selector("#trim:not([hidden])")
    start = page.eval_on_selector("#trim-start", "e => Number(e.value)")
    assert start == 1.5  # the line, with context either side to move its ends into
    page.click("#trim-cancel")
    page.wait_for_selector("#source:not([hidden])")  # back to the list
    page.check("#only-good")
    assert page.text_content("#lines .line-item:first-child .practise") == "Open"  # added already
    page.click("#lines .line-item:first-child .practise")
    page.wait_for_selector("#practice:not([hidden])", timeout=60000)
    assert page.text_content("#crumb") == "‹ Brad"
    assert "danger trail" in page.text_content("#target-line").lower()

    # 5. Before the first take, a checklist: listen, find the note, record.
    assert page.locator("#checklist li").count() == 3
    assert page.get_attribute("#checklist li:nth-child(1)", "class") == "now"
    for _ in range(2):
        page.click("#checklist li:nth-child(1) [data-action=listen]")
        page.wait_for_selector("#play-target.on")
        page.click("#play-target")  # stop it
    page.wait_for_selector("#checklist li:nth-child(1).done")
    assert page.get_attribute("#checklist li:nth-child(2)", "class") == "now"
    page.click("#checklist li:nth-child(2) [data-action=note]")
    page.wait_for_selector("#checklist li:nth-child(3).now")

    # 6. Before a take, the words are there to hear; after it, each is coloured.
    page.wait_for_selector("#words:not([hidden]) .word")
    record(page, "#record", fresh=True)
    page.wait_for_selector("#result:not([hidden])", timeout=30000)
    words = page.locator("#words .word")
    # In order, with the words he runs together as one.
    said = " ".join(words.all_text_contents())
    assert said == "Author of the Danger Trail, Philip Steels, etc."
    units = words.count()
    assert 4 <= units < 8
    coloured = page.locator("#words .word.good, #words .word.mid, #words .word.poor")
    assert coloured.count() == units
    words.nth(3).click()
    page.wait_for_selector("#word-note:not([hidden])")
    assert page.text_content("#word-note").startswith("“")
    page.click("#play-both")
    page.wait_for_selector("#play-both.on")
    page.click("#play-both")  # a second click stops it
    page.wait_for_selector("#play-both:not(.on)")

    # 7. Train one part on its own: resonance, word by word.
    page.click("#components li:has-text('Resonance') .train-btn")
    page.wait_for_selector("#train:not([hidden])")
    assert page.text_content("#train-title").startswith("Resonance on")
    assert page.locator("#train-words .word").count() == units
    assert page.locator("#train-tips li").count() >= 3
    page.click("#train-listen")
    page.click("#train-say")
    page.wait_for_timeout(1500)
    page.click("#train-say")
    page.wait_for_selector("#train-attempts li", timeout=20000)
    assert page.text_content("#train-result") != ""
    assert page.locator("#train-map .map-dot").count() == 1  # placed on pitch and resonance at once
    # The attempt is kept: after a reload, the trainer picks up where it was.
    page.reload()
    page.wait_for_selector("#practice:not([hidden]) #result:not([hidden])")
    page.click("#components li:has-text('Resonance') .train-btn")
    page.wait_for_selector("#train-attempts li")
    assert page.is_enabled("#train-mine")  # your last attempt, to hear again
    # Pitch and resonance together: the same attempt, judged on both.
    page.click("#train-modes button[data-part=both]")
    assert page.text_content("#train-title").startswith("Pitch and resonance")
    assert page.locator("#train-attempts li").count() == 1
    assert page.locator("#train-tips li").count() >= 1
    page.click("#train-back")
    page.wait_for_selector("#practice:not([hidden])")
    # The next take is about the weaker of the two.
    pressed = page.locator("#focus-chips button[aria-pressed=true]").text_content()
    assert pressed in ("Pitch", "Resonance")
    page.click("#focus-chips button:has-text('Auto')")

    # 8. After the take: a drill for the focus, and the scale from a stranger to the real person.
    assert page.is_hidden("#checklist") and page.is_visible("#drill")
    assert page.locator("#drill-actions button").count() >= 1
    assert page.is_visible("#ladder-now") and page.is_hidden("#ladder-best")  # no earlier best yet

    # 9. The fake mic says the same thing every time: after four takes the line has
    # stopped improving, and the coach offers a fresh one.
    for n in (2, 3, 4):
        record(page, "#record", fresh=True)
        page.wait_for_function(
            f"document.querySelectorAll('#takes button').length === {n}",
            timeout=30000,
        )
    page.wait_for_selector("#plateau:not([hidden])")
    assert page.is_visible("#ladder-best")
    page.click("#plateau-actions button:has-text('Back to Brad')")

    # 10. The voice's page: its lines, and the habits across its takes.
    page.wait_for_selector("#voice:not([hidden])")
    assert page.locator("#voice-lines .vline").count() == 4
    assert "words a second" in page.text_content("#glance-voice")
    assert page.text_content("#glance-you").startswith("Over your last 4 takes")
    assert f"{found} lines found in it, 4 added" in page.text_content("#suggestions .more")
    assert page.is_hidden("#suggestions")  # on the "Add lines" tab
    page.click("#voice-tabs [data-tab=add]")
    page.click("#suggestions .more-btn")  # picking by hand, from the recording's whole list
    page.wait_for_selector("#source:not([hidden]) #lines .line-item")
    first = page.locator("#lines .line-item").first
    assert first.locator(".practise").text_content() == "Open"
    assert "best" in first.locator(".tag.done").text_content()
    page.click("#delete-source")
    answer(page)
    page.wait_for_selector("#voice:not([hidden])")  # the lines stay with the voice
    assert page.locator("#voice-lines .vline").count() == 4 and page.is_hidden("#recordings-wrap")
    assert page.is_hidden("#suggest-wrap")
    assert page.errors == []


# --- THE VOICE CHECK AND WARMING UP ---


def test_a_voice_check_averages_one_take_on_each_line(server, page):
    """A voice check takes one take on each line, with nothing to lean on, and averages them."""
    # 1. A voice with three real lines, added through the API.
    made = httpx.post(f"{server}/api/voices", json={"name": "Brad"}).json()
    for name in ("bdl_arctic_a0001", "bdl_arctic_a0002", "rms_arctic_a0001"):
        r = httpx.post(
            f"{server}/api/targets",
            params={"name": name, "voice": made["id"]},
            content=(ARCTIC / f"{name}.wav").read_bytes(),
            timeout=120,
        )
        assert r.status_code == 201

    # 2. Run the check: one take on each line.
    page.goto(server)
    page.wait_for_selector("#home:not([hidden])")
    page.click("#voice-cards .btn")
    page.wait_for_selector("#voice:not([hidden])")
    assert page.locator("#voice-lines .vline input:checked").count() == 3
    page.click("#run-check")
    scores = []
    for n in (1, 2, 3):
        page.wait_for_selector("#check-banner:not([hidden])")
        assert page.text_content("#check-step").startswith(f"Line {n} of 3")
        # Nothing to lean on but the line.
        assert page.is_hidden("#coach") and page.is_hidden("#crumb")
        record(page, "#record")
        page.wait_for_selector("#check-next:not([hidden])", timeout=30000)
        assert page.is_disabled("#record")  # one take each
        scores.append(int(page.text_content("#check-step").split(":")[1].split(".")[0]))
        assert page.is_hidden("#result")
        page.dblclick("#check-next") if n == 3 else page.click("#check-next")

    # 3. The result is the average of the three, and becomes the voice's score.
    page.wait_for_selector("#check-result:not([hidden])", timeout=30000)
    assert page.locator(".check-lines li").count() == 3
    # A double click on the last button saved the check once.
    assert len(httpx.get(f"{server}/api/voices/{made['id']}").json()["checks"]) == 1
    average = int(page.text_content("#check-result .score span"))
    assert abs(average - sum(scores) / 3) <= 1  # the scores shown are whole numbers
    assert "average of 3 lines" in page.text_content("#check-result .score small")
    assert "baseline" in page.text_content("#check-result")
    page.click("#check-result .btn:has-text('Back to Brad')")
    page.wait_for_selector("#voice:not([hidden])")
    assert page.text_content("#voices .voice-btn .score") == str(average)
    assert page.is_visible("#score-card .ring")

    # 4. The home page shows it, and where to pick up.
    page.click("#home-link")
    page.wait_for_selector("#continue:not([hidden])")  # where to pick up
    assert f"{average} voice score" in page.text_content("#voice-cards")
    assert page.errors == []


def test_warming_up_shows_live_pitch_and_saves_nothing(server, page, tmp_path):
    """Warming up shows pitch and resonance live and keeps no take; Space then records one."""
    a_line(server, tmp_path, name="Warm")
    open_the_line(page, server)

    # 1. The synthetic voice sits at 120 Hz, right between A♯2 and B2.
    page.wait_for_function("/^(A♯2|B2)$/.test(document.querySelector('#note-name').textContent)")
    page.click("#play-note")

    # 2. Warm up: the live pitch shows.
    page.click("#warmup")
    page.wait_for_function("document.querySelector('#status').textContent.startsWith('Warming up')")
    page.wait_for_function(
        "document.querySelector('#live-text').textContent.startsWith('You:')",
        timeout=10000,
    )
    # Resonance shows live too, read in the browser. The microphone plays the
    # target's own vowels at another pitch, so it settles close to level (within 6%). It plays
    # them over and over, and can be anywhere in the line when the warm-up starts, so the
    # first readings may compare different vowels.
    page.wait_for_function(
        """() => {
          const said = document.querySelector('#live-res-text').textContent;
          const gap = said.match(/^Resonance so far: about (level|\\d+%)/);
          return !document.querySelector('#live-res').hidden && gap
            && (gap[1] === 'level' || parseInt(gap[1], 10) <= 6);
        }""",
        timeout=15000,
    )
    assert page.is_disabled("#record")

    # 3. Stopped, nothing was kept.
    page.click("#warmup")
    page.wait_for_function(
        "document.querySelector('#status').textContent.startsWith('Warm-up done')"
    )
    assert page.is_hidden("#result") and page.is_hidden("#history")
    assert page.evaluate("fetch('/api/targets').then(r => r.json()).then(t => t[0].takes)") == 0

    # 4. Space records a take when nothing else has the keyboard.
    page.evaluate("document.activeElement.blur()")
    page.keyboard.press("Space")
    page.wait_for_function("document.querySelector('#status').textContent.startsWith('Recording')")
    page.wait_for_timeout(2500)
    page.keyboard.press("Space")
    page.wait_for_selector("#result:not([hidden])", timeout=20000)
    assert page.errors == []


# --- A PASTED LINK AND THE PEOPLE IN IT ---


def test_a_pasted_link_with_two_people_asks_whose_voice_to_practise(server, page, tmp_path):
    """A pasted link becomes a voice named after the file. Two people speak in it: the page asks
    which one to practise, and the choice can be changed or the other given a voice too."""
    import functools
    import http.server
    import socketserver

    # 1. A recording of two people, served over HTTP: bdl's four lines and three by slt.
    audio = compilation(clips=TWO_PEOPLE, tail=50.0)
    sf.write(tmp_path / "Brad and Sally.wav", audio, SR, subtype="PCM_16")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp_path))
    handler.log_message = lambda *args: None
    web = socketserver.TCPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    try:
        # 2. The link pasted as the first voice's name: the voice is named after the file.
        link = f"http://127.0.0.1:{web.server_address[1]}/Brad%20and%20Sally.wav"
        page.goto(server)
        page.wait_for_selector("#empty:not([hidden])")
        page.fill("#first-voice-name", link)
        page.click("#first-voice-form button[type=submit]")
        page.wait_for_selector("#voice:not([hidden]) #voice-progress:not([hidden])")
        assert "Getting voice lines" in page.text_content("#voice-progress")
        page.wait_for_selector("#voice-progress[hidden]", state="attached", timeout=180000)
        page.wait_for_function(
            "document.querySelector('#voice-name').textContent === 'Brad and Sally'"
        )
        assert page.get_attribute("#voice-links a", "href") == link  # where it came from
        assert page.is_hidden("#channel-rename")  # a plain file has no channel to offer

        # 3. Two people, told apart: bdl (a man) and slt (a woman). No line is added until it is
        #    known whose voice it is, and each has lines to play to find out.
        page.wait_for_selector("#choose-card:not([hidden])")
        assert page.locator("#voice-lines .vline").count() == 0
        assert "choose whose voice" in page.text_content("#voices")
        people = page.locator("#choose-list .person")
        assert people.count() == 2 and "3 lines" in people.nth(1).text_content()
        people.nth(1).locator(".samples .play").first.click()
        page.wait_for_function(
            "[...document.querySelectorAll('.samples .play')].some(b => b.textContent === '■')"
        )

        # 4. The recording's own list, by person.
        page.click("#recordings .btn")
        page.wait_for_selector("#source:not([hidden]) #lines .line-item")
        page.uncheck("#only-good")
        page.select_option("#line-who", "1")
        assert page.locator("#lines .line-item").count() == 3
        page.click("#source-people button")
        page.wait_for_selector("#choose-card:not([hidden])")

        # 5. Practise slt, under a name of her own: her lines are added.
        page.fill("#choose-name", "Sally")
        people.nth(1).locator("button:has-text('Practise this voice')").click()
        page.wait_for_function(
            "document.querySelector('#status').textContent.startsWith('Done')",
            timeout=60000,
        )
        assert page.text_content("#voice-name") == "Sally" and page.is_hidden("#choose-card")
        assert page.locator("#voice-lines .vline").count() == 3

        # 6. bdl after all: Echo's picks of slt give way to his.
        page.click("#voice-tabs [data-tab=add]")
        people = page.locator("#speakers-card .person")
        assert people.count() == 2 and "This voice" in people.nth(1).text_content()
        assert "2 people" in page.text_content("#recordings")
        people.nth(0).locator("button:has-text('Use this one')").click()
        page.wait_for_function(
            "document.querySelectorAll('#voice-lines .vline').length === 4",
            timeout=60000,
        )
        page.wait_for_function(
            "document.querySelector('#speakers-card .person').textContent.includes('This voice')",
            timeout=60000,
        )

        # 7. slt counted as the same person, and not again.
        people.nth(1).locator("button:has-text('Same person')").click()
        page.wait_for_selector("#speakers-card :text('Also this voice')")
        people.nth(1).locator("button:has-text('Not them')").click()
        page.wait_for_selector("#speakers-card button:has-text('Same person')")

        # 8. And slt as a voice of her own.
        people.nth(1).locator("button:has-text('New voice')").click()
        answer(page)  # with the name it suggests
        page.wait_for_function(
            "document.querySelector('#voice-name').textContent === 'Sally, person 2'",
            timeout=60000,
        )
        page.wait_for_function(
            "document.querySelectorAll('#voice-lines .vline').length === 3",
            timeout=60000,
        )
        assert page.locator("#voices .voice-btn").count() == 2
        assert page.errors == []
    finally:
        web.shutdown()


def test_a_video_that_failed_can_be_tried_again_or_removed(server, page, tmp_path):
    """A link that couldn't be downloaded says so, and offers to try it again or remove it."""
    import functools
    import http.server
    import socketserver

    # 1. A link to a file that isn't there yet.
    folder = tmp_path / "web"
    folder.mkdir()
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(folder))
    handler.log_message = lambda *args: None
    web = socketserver.TCPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    try:
        page.goto(server)
        page.wait_for_selector("#empty:not([hidden])")
        link = f"http://127.0.0.1:{web.server_address[1]}/Late.wav"
        page.fill("#first-voice-name", link)
        page.click("#first-voice-form button[type=submit]")
        page.wait_for_selector("#recordings .rec-actions", timeout=60000)
        row = page.locator("#recordings .recording")
        assert "Couldn't download that" in row.text_content()
        assert link in row.locator(".video-link").text_content()  # it has no title to show
        assert row.locator("button").all_text_contents() == [
            "Try again",
            "Update downloader and try again",
            "Remove",
        ]

        # 2. Once the file is there, trying again works, and names the voice after it.
        bdl = compilation(("bdl_arctic_a0001", "bdl_arctic_a0002"))
        sf.write(folder / "Late.wav", bdl, SR, subtype="PCM_16")
        row.locator("button", has_text="Try again").first.click()
        page.wait_for_function(
            "document.querySelector('#voice-name').textContent === 'Late'", timeout=120000
        )
        page.wait_for_selector("#voice-lines .vline", timeout=120000, state="attached")

        # 3. Another that fails is removed, without a question: there is nothing in it to lose.
        page.click("#voice-tabs [data-tab=add]")
        page.fill("#new-link", link.replace("Late", "Never"))
        page.click("#link-form button")
        page.wait_for_selector("#recordings .rec-actions", timeout=60000)
        page.locator("#recordings .rec-actions button", has_text="Remove").click()
        page.wait_for_function("document.querySelectorAll('#recordings .recording').length === 1")
        assert page.errors == []
    finally:
        web.shutdown()


def test_a_voice_is_renamed_and_deleted_on_the_page(server, page):
    """Renaming and deleting a voice ask on the page itself, and cancelling changes nothing."""
    make_voice(page, server, "Before")
    page.click("#rename-voice")
    answer(page, yes=False)
    assert page.text_content("#voice-name") == "Before"
    page.click("#rename-voice")
    assert page.input_value("#ask-input") == "Before"
    answer(page, text="After")
    page.wait_for_function("document.querySelector('#voice-name').textContent === 'After'")
    # Enter cancels a deletion: Cancel has the keyboard, not Delete.
    page.click("#delete-voice")
    page.wait_for_selector("#ask[open]")
    page.keyboard.press("Enter")
    page.wait_for_selector("#ask:not([open])", state="attached")
    assert page.is_visible("#voice") and page.locator("#voices .voice-btn").count() == 1
    page.click("#delete-voice")
    answer(page)
    page.wait_for_selector("#empty:not([hidden])")
    assert page.errors == []


def test_the_page_is_dark_unless_light_or_the_system_is_chosen(server, page, tmp_path):
    """Dark at first even where the system is light. A choice shows at once, the graph included,
    and is kept."""
    ground = "getComputedStyle(document.body).backgroundColor"
    dark, light = "rgb(20, 20, 19)", "rgb(246, 245, 242)"
    # 1. The first visit, on a system set to light
    page.emulate_media(color_scheme="light")
    a_line(server, tmp_path)
    open_the_line(page, server)
    assert page.evaluate(ground) == dark
    assert page.input_value("#appearance") == "dark"
    graph = "document.querySelector('#guide').toDataURL()"
    drawn = page.evaluate(graph)
    # 2. Light, which stays after a reload
    page.select_option("#appearance", "light")
    assert page.evaluate(ground) == light
    assert page.evaluate(graph) != drawn
    page.reload()
    assert page.evaluate(ground) == light
    assert page.input_value("#appearance") == "light"
    # 3. The system's, which can change while Echo is open
    page.select_option("#appearance", "system")
    assert page.evaluate(ground) == light
    page.emulate_media(color_scheme="dark")
    wait_until(page, lambda: page.evaluate(ground) == dark)
    assert page.errors == []


def test_space_records_after_a_button_was_clicked(server, page, tmp_path):
    """Space starts a take after the target was played with the mouse; a button reached with
    the keyboard still answers to Space itself."""
    a_line(server, tmp_path)
    open_the_line(page, server)
    page.click("#play-target")
    page.keyboard.press("Space")
    page.wait_for_function("document.querySelector('#status').textContent.startsWith('Recording')")
    page.wait_for_timeout(2500)  # long enough to score
    page.keyboard.press("Space")
    page.wait_for_selector("#result:not([hidden])", timeout=30000)
    page.focus("#warmup")
    page.keyboard.press("Space")
    page.wait_for_function("document.querySelector('#status').textContent.startsWith('Warming up')")
    page.click("#warmup")
    assert page.errors == []


# --- WORK UNDER WAY, AND A SERVER THAT FAILS ---


def test_adding_a_line_does_not_interrupt_a_take(server, page, tmp_path):
    """A clip still being cleaned when a take is recorded on another line is added quietly: the
    take goes on and is scored, and the page stays where it is."""
    # 1. Add a clip, held up on its way, and go to another line meanwhile.
    a_line(server, tmp_path)
    page.goto(server)
    page.click("#voices .voice-btn")
    page.wait_for_selector("#voice:not([hidden])")
    held = hold(page, "**/api/targets?*")
    page.set_input_files("#new-file", str(tmp_path / "target.wav"))
    page.wait_for_selector("#trim:not([hidden])")
    page.click("#trim-use")
    wait_until(page, lambda: held)
    page.click("#voices .voice-btn")
    page.click("#voice-lines .vline .practise")
    page.wait_for_selector("#practice:not([hidden])")

    # 2. The clip is added while a take is being recorded.
    page.click("#record")
    page.wait_for_function("document.querySelector('#status').textContent.startsWith('Recording')")
    held[0].continue_()
    wait_until(page, lambda: len(httpx.get(f"{server}/api/targets").json()) == 2)
    page.wait_for_timeout(2500)
    assert page.text_content("#status").startswith("Recording")
    page.click("#record")
    page.wait_for_selector("#result:not([hidden])", timeout=20000)

    # 3. Both lines are on the voice's page.
    page.click("#crumb")
    page.wait_for_selector("#voice:not([hidden])")
    assert page.locator("#voice-lines .vline").count() == 2
    assert page.errors == []


def test_a_take_the_server_fails_on_can_be_sent_again(server, page, tmp_path):
    """A take isn't lost when the server fails: the message offers to send it again."""
    a_line(server, tmp_path)
    open_the_line(page, server)
    page.route("**/takes", lambda route: route.fulfill(status=500, body="broken"))
    record(page, "#record")
    page.wait_for_selector("#status .btn:has-text('Try again')", timeout=20000)
    assert "Something went wrong inside Echo" in page.text_content("#status")
    assert page.is_hidden("#result") and page.is_enabled("#record")
    page.unroute("**/takes")
    page.click("#status .btn")
    page.wait_for_selector("#result:not([hidden])", timeout=20000)
    assert page.text_content("#status") == ""
    assert not [e for e in page.errors if "500" not in e]


def test_a_line_keeps_its_own_guide_when_another_loads_late(server, page, tmp_path):
    """A guide that arrives after another line was opened doesn't replace that line's."""
    first, second = two_lines(server, tmp_path)
    held = hold(page, f"**/api/targets/{first['id']}/profile")
    page.goto(server)
    page.click("#voices .voice-btn")
    page.wait_for_selector("#voice:not([hidden])")
    page.click(".vline .practise >> nth=0")
    wait_until(page, lambda: held)
    page.click("#crumb")
    page.click(".vline .practise >> nth=1")
    page.wait_for_function("/^(A♯3|B3)$/.test(document.querySelector('#note-name').textContent)")
    held[0].continue_()
    page.wait_for_timeout(1000)
    assert page.text_content("#note-name") in ("A♯3", "B3")  # 240 Hz, not the first line's 120
    assert page.errors == []


def test_a_file_is_added_from_the_keyboard_or_by_dropping_it(server, page, tmp_path):
    """The upload button works from the keyboard; a file dropped on a voice's page is added,
    and one dropped elsewhere is explained rather than opened in place of Echo."""
    a_line(server, tmp_path)
    page.goto(server)
    drop = """([bytes, selector]) => {
        const data = new DataTransfer();
        data.items.add(new File([new Uint8Array(bytes)], 'a clip.wav', { type: 'audio/wav' }));
        const event = { dataTransfer: data, bubbles: true, cancelable: true };
        const over = new DragEvent('dragover', event), dropped = new DragEvent('drop', event);
        const target = document.querySelector(selector);
        target.dispatchEvent(over);
        target.dispatchEvent(dropped);
        return [over.defaultPrevented, dropped.defaultPrevented];
    }"""
    clip = [list((tmp_path / "target.wav").read_bytes()), "main"]

    # 1. Dropped on the home page: nothing is opened, and the message says where to drop it.
    page.wait_for_selector("#home:not([hidden])")
    assert page.evaluate(drop, clip) == [True, True]
    assert "Open a voice first" in page.text_content("#status")

    # 2. Dropped on a voice's page.
    page.click("#voices .voice-btn")
    page.wait_for_selector("#voice:not([hidden])")
    assert page.text_content("#status") == ""  # the message stayed behind
    assert page.evaluate(drop, clip) == [True, True]
    page.wait_for_selector("#trim:not([hidden])")
    page.click("#trim-cancel")
    page.wait_for_selector("#voice:not([hidden])")

    # 3. Chosen with the keyboard.
    page.click("[data-tab=add]")
    page.focus("#upload")
    with page.expect_file_chooser() as chooser:
        page.keyboard.press("Enter")
    chooser.value.set_files(str(tmp_path / "target.wav"))
    page.wait_for_selector("#trim:not([hidden])")
    assert page.errors == []


def test_a_recording_being_processed_leaves_the_rest_of_the_page_alone(server, page, tmp_path):
    """While a recording is processed, its progress is followed without disturbing the keyboard
    or a clip playing; when it is done, the page shows it and the keyboard stays put."""
    lines = two_lines(server, tmp_path)
    made = httpx.get(f"{server}/api/voices").json()[0]["id"]
    asked = [0]
    recording = {
        "id": "abc",
        "name": "A video",
        "created": "2026-12-01T10:00:00+00:00",
        "voice_id": made,
        "link": None,
        "speakers": [],
        "chosen": [0],
        "count": 7,
        "error": None,
        "can_retry": False,
    }

    def now() -> dict:
        """The recording as it now is: 1% further each time, and done after `done` asks."""
        if asked[0] >= done:
            return recording | {"status": "ready", "progress": None}
        return recording | {"status": "transcribing", "progress": asked[0] / 100}

    def the_voice(route):
        """The voice's page, with the recording in it."""
        asked[0] += 1
        body = route.fetch().json() | {"recordings": [now()]}
        route.fulfill(json=body)

    # 1. The voice's page with a recording under way; the second line is played.
    done = 10**6
    page.route("**/api/sources", lambda route: route.fulfill(json=[now()]))
    page.route(f"**/api/voices/{made}", the_voice)
    page.goto(server)
    page.click("#voices .voice-btn")
    page.wait_for_selector("#voice:not([hidden])")
    page.focus("#voice-lines .vline .play >> nth=1")
    page.evaluate("HTMLMediaElement.prototype.play = async () => {}")  # a clip that never ends
    page.keyboard.press("Enter")
    focused = "[...document.querySelectorAll('#voice-lines .play')].indexOf(document.activeElement)"
    marks = "[...document.querySelectorAll('#voice-lines .play')].map(b => b.textContent).join('')"
    assert page.evaluate(marks) == "▶■" and page.evaluate(focused) == 1

    # 2. Progress is followed, and nothing else on the page is made anew.
    page.evaluate("document.activeElement.kept = true")
    page.wait_for_function(
        "/finding lines [3-9]%/.test(document.querySelector('#recordings small').textContent)",
        timeout=20000,
    )
    assert page.evaluate("document.activeElement.kept === true")

    # 3. Done: the list is drawn again, with the keyboard and the playing clip where they were.
    done = 0
    page.wait_for_function(
        "document.querySelector('#recordings small').textContent.startsWith('7 lines found')",
        timeout=20000,
    )
    assert page.evaluate(marks) == "▶■" and page.evaluate(focused) == 1
    assert len(lines) == 2 and page.errors == []


# --- THE TRAINER ---


def test_the_trainer_follows_your_voice_live_and_keeps_nothing(server, page):
    """Trying it live follows the microphone on the trainer's map and meter, and keeps nothing."""
    # 1. A real line, and a take on it, to open the trainer from.
    line = a_real_line(server)
    open_the_line(page, server)
    record(page, "#record")
    page.wait_for_selector("#result:not([hidden])", timeout=30000)
    page.click("#components li:has-text('Resonance') .train-btn")
    page.wait_for_selector("#train:not([hidden])")

    # 2. "Try it live": a ring on the map and a mark on the meter follow the
    # microphone's pitch and resonance, read in the browser.
    page.click("#train-try")
    page.wait_for_function(
        "document.querySelector('#train-live').textContent.startsWith('Now:')",
        timeout=15000,
    )
    page.wait_for_function(
        "/brighter|darker|level/.test(document.querySelector('#train-live').textContent)",
        timeout=15000,
    )
    assert page.is_visible("#train-map .map-live") and page.is_visible("#train-meter .mark.now")
    assert page.is_disabled("#train-say") and page.text_content("#train-try-label") == "Stop"
    page.click("#train-try")
    page.wait_for_function(
        "document.querySelector('#train-try-label').textContent === 'Try it live'"
    )

    # 3. Nothing was scored or kept.
    assert page.is_hidden("#train-live") and page.locator("#train-attempts li").count() == 0
    assert httpx.get(f"{server}/api/targets/{line['id']}/drills").json() == []

    # 4. A scored attempt shows the ring while it records, then the server's dot.
    page.click("#train-say")
    page.wait_for_function(
        "document.querySelector('#train-live').textContent.startsWith('Now:')",
        timeout=15000,
    )
    assert page.is_disabled("#train-try")
    page.wait_for_timeout(1500)
    page.click("#train-say")
    page.wait_for_selector("#train-attempts li", timeout=20000)
    assert page.locator("#train-map .map-dot").count() == 1
    assert page.is_hidden("#train-map .map-live")
    assert page.errors == []


# --- THE MICROPHONE ---


def test_the_microphone_is_opened_once_chosen_once_and_remembered(server, page, tmp_path):
    """The microphone is opened once and kept open; one chosen by name is remembered."""
    # 1. Nothing chosen yet: the browser decides which microphone.
    a_line(server, tmp_path)
    open_the_line(page, server)
    assert page.input_value("#mic-select") == "" and page.is_hidden("#mic-off")
    warm_up(page)
    assert page.evaluate("window.micAsks") == [None]
    # It stays on between takes, so a browser that asks each time asks once.
    assert page.is_visible("#mic-off") and page.text_content("#mic-note").startswith("On: ")
    record(page, "#record")
    page.wait_for_selector("#result:not([hidden])", timeout=20000)
    assert page.evaluate("window.micAsks") == [None]

    # 2. The microphones are listed by name now. Choosing one opens it and shows its level.
    names = page.locator("#mic-select option").all_text_contents()
    assert names[0] == "System default" and len(names) >= 2 and all(names)
    page.select_option("#mic-select", index=1)
    chosen = page.input_value("#mic-select")
    page.wait_for_function(
        "document.querySelector('#mic-note').textContent.startsWith('Say something')",
        timeout=10000,
    )
    page.wait_for_function(
        "parseFloat(document.querySelector('#mic-level').style.width) > 0",
        timeout=10000,
    )
    assert page.evaluate("window.micAsks") == [None, chosen]
    assert page.evaluate("localStorage.getItem('echo.mic')") == chosen
    page.click("#mic-test")  # stop the test
    page.wait_for_function("document.querySelector('#mic-test').textContent === 'Test'")
    assert "No sound" not in page.text_content("#mic-note")

    # 3. Next time it is asked for by its id, whatever the browser's own default is.
    page.reload()
    page.wait_for_selector("#practice:not([hidden])")
    assert page.input_value("#mic-select") == chosen
    warm_up(page)
    assert page.evaluate("window.micAsks") == [chosen]

    # 4. "Turn off" lets go of it.
    page.click("#mic-off")
    assert page.is_hidden("#mic-off") and not page.text_content("#mic-note").startswith("On: ")
    assert page.errors == []


def test_a_microphone_that_hears_nothing_is_called_out(server, silent_page, tmp_path):
    """A microphone that hears nothing is called out while warming up, and when tested."""
    # 1. Warming up says no sound is coming in, and to choose the microphone.
    page = silent_page
    a_line(server, tmp_path)
    open_the_line(page, server)
    page.click("#warmup")
    page.wait_for_function(
        "document.querySelector('#status').textContent.includes('No sound is coming from')",
        timeout=10000,
    )
    assert "Choose your microphone" in page.text_content("#status")
    page.click("#warmup")
    page.wait_for_function(
        "document.querySelector('#status').textContent.startsWith('Warm-up done')"
    )

    # 2. The test button says so too, and the box asks for attention.
    page.click("#mic-test")
    page.wait_for_function(
        "document.querySelector('#mic-note').textContent.startsWith('Say something')",
        timeout=10000,
    )
    page.wait_for_timeout(500)
    page.click("#mic-test")
    page.wait_for_function(
        "document.querySelector('#mic-note').textContent.startsWith('No sound came from')"
    )
    assert "attention" in page.get_attribute("#mic-box", "class")
    assert page.errors == []


# --- STOPPING BY ITSELF ---


@pytest.fixture
def pausing_page(tmp_path):
    """Someone who says the line and then says nothing: half a second of quiet, the voice, six
    seconds of quiet."""
    quiet = np.zeros(SR // 2, dtype=np.float32)
    yield from open_page(tmp_path, np.concatenate([quiet, voice(f0=140), np.tile(quiet, 12)]))


def test_a_take_stops_by_itself_when_the_line_has_been_said(server, pausing_page, tmp_path):
    """A take stops by itself soon after the voice does, unless that is switched off."""
    # 1. Stopping by itself is on to begin with, and the page says so.
    page = pausing_page
    a_line(server, tmp_path)
    open_the_line(page, server)
    assert page.is_checked("#auto-stop")
    assert "it stops when you finish" in page.inner_text(".recorder .keys")

    # 2. No second click: the take ends about a second after the voice does, long before the
    # 30 s limit.
    page.click("#record")
    page.wait_for_function("document.querySelector('#status').textContent.startsWith('Recording')")
    assert "It stops when you finish" in page.text_content("#status")
    page.wait_for_selector("#result:not([hidden])", timeout=20000)
    assert page.text_content("#record-label") == "Record a take"
    line = httpx.get(f"{server}/api/targets").json()[0]
    assert line["takes"] == 1

    # 3. Switched off in the sidebar, a take runs until it is stopped by hand. The choice is
    # remembered.
    page.uncheck("#auto-stop")
    assert page.evaluate("localStorage.getItem('echo.autostop')") == "off"
    assert "starts and stops" in page.inner_text(".recorder .keys")
    page.click("#mic-off")  # start the microphone's file again: the voice, then the quiet
    page.wait_for_timeout(1500)
    page.click("#record")
    page.wait_for_function("document.querySelector('#status').textContent.startsWith('Recording')")
    page.wait_for_timeout(6000)  # the voice ended more than three seconds ago
    assert page.text_content("#record-label") == "Stop"
    assert "It stops" not in page.text_content("#status")
    page.click("#record")
    page.wait_for_function(
        "document.querySelector('#record-label').textContent === 'Record a take'"
    )
    for _ in range(100):
        if httpx.get(f"{server}/api/targets").json()[0]["takes"] == 2:
            break
        time.sleep(0.2)
    else:
        raise AssertionError("the take stopped by hand was not scored")
    page.reload()
    page.wait_for_selector("#practice:not([hidden])")
    assert not page.is_checked("#auto-stop")
    assert page.errors == []


def test_a_trainer_attempt_stops_by_itself(server, pausing_page):
    """A trainer attempt stops by itself once the voice has ended, well before its time is up."""
    # 1. A real line, a take that stops by itself, and the trainer.
    page = pausing_page
    line = a_real_line(server)
    open_the_line(page, server)
    page.click("#record")
    page.wait_for_selector("#result:not([hidden])", timeout=30000)
    page.click("#components li:has-text('Resonance') .train-btn")
    page.wait_for_selector("#train:not([hidden])")

    # 2. Start the microphone's file again, and say the word.
    page.click("#mic-off")
    page.wait_for_timeout(1500)
    page.click("#train-say")
    page.wait_for_function("document.querySelector('#train-say-label').textContent === 'Stop'")
    # The voice lasts 1.8 s. The attempt ends well before the 6 s it is allowed.
    page.wait_for_function(
        "document.querySelector('#train-say-label').textContent === 'Say it'",
        timeout=4500,
    )
    page.wait_for_selector("#train-attempts li", timeout=20000)
    assert len(httpx.get(f"{server}/api/targets/{line['id']}/drills").json()) == 1

    # 3. Leave the trainer while the next attempt is being measured: a take can be recorded as
    # soon as that is done.
    held = hold(page, "**/drill?*")
    page.click("#mic-off")
    page.wait_for_timeout(1500)
    page.click("#train-say")
    page.wait_for_function("document.querySelector('#train-say-label').textContent === 'Stop'")
    page.wait_for_timeout(1500)
    page.click("#train-say")
    wait_until(page, lambda: held)
    page.click("#train-crumb")
    page.wait_for_selector("#train", state="hidden")
    assert page.is_disabled("#record")
    held[0].continue_()
    page.wait_for_selector("#record:not([disabled])", timeout=20000)
    assert page.errors == []


def test_hearing_the_end_of_a_line(server, page):
    """ending.js on made-up levels: speech at one level, a room at another, 60 readings a second."""
    page.goto(server)
    run = """async ({ lead, speech, room, voice, wait, enough, before }) => {
        const { Ending, waitFor, spoken } = await import('/ending.js');
        const ending = new Ending({ wait, enough });
        let t = 0;
        const hear = (seconds, level) => {
            for (let i = 0; i < seconds * 60; i++) {
                t += 1 / 60;
                if (ending.hear(level * (0.7 + 0.6 * ((i * 7919) % 13) / 13), t)) return true;
            }
            return false;
        };
        const early = hear(lead, before ?? room) || hear(speech, voice);
        const from = t;
        const over = hear(6, room);
        const words = [{ start: 0, end: 1 }, { start: 1.4, end: 2 }, { start: 2.1, end: 3 }];
        return {
            early,
            after: over ? t - from : null,
            wait: waitFor(words),
            none: waitFor([]),
            spoken: spoken(words),
        };
    }"""
    # 1. The whole line, in a quiet room and in a noisy one: it ends after the quiet it was told
    # to wait for.
    for room in (0.0, 0.0005, 0.01):
        heard = page.evaluate(
            run,
            {"lead": 0.5, "speech": 2.0, "room": room, "voice": 0.1, "wait": 1.0, "enough": 1.0},
        )
        assert not heard["early"] and 1.0 <= heard["after"] < 1.15, (room, heard)

    # 2. A device that starts with a second of digital silence, in a room with a fan: the
    # silence isn't the room, and the fan isn't speech.
    heard = page.evaluate(
        run,
        {
            "lead": 1.0,
            "before": 0.0,
            "speech": 2.0,
            "room": 0.0005,
            "voice": 0.1,
            "wait": 1.0,
            "enough": 1.0,
        },
    )
    assert not heard["early"] and 1.0 <= heard["after"] < 1.15, heard

    # 3. Speaking from the first moment, with no quiet before it to measure the room by.
    heard = page.evaluate(
        run,
        {"lead": 0, "speech": 2.0, "room": 0.0005, "voice": 0.1, "wait": 1.0, "enough": 1.0},
    )
    assert not heard["early"] and 1.0 <= heard["after"] < 1.15, heard

    # 4. A false start: half a second of a three-second line. It waits longer before giving up.
    heard = page.evaluate(
        run,
        {"lead": 0.5, "speech": 0.5, "room": 0.0005, "voice": 0.1, "wait": 1.0, "enough": 1.5},
    )
    assert not heard["early"] and 2.5 <= heard["after"] < 2.65, heard

    # 5. A click is not speech: nothing ends on it.
    heard = page.evaluate(
        run,
        {"lead": 0.5, "speech": 0.1, "room": 0.0005, "voice": 0.1, "wait": 1.0, "enough": 0},
    )
    assert not heard["early"] and heard["after"] is None, heard

    # 6. The quiet to wait for comes from the line: a little more than its longest pause,
    # within limits.
    assert heard["wait"] == pytest.approx(1.3)
    assert heard["none"] == pytest.approx(0.9)
    assert heard["spoken"] == pytest.approx(2.5)
