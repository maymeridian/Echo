# <img src="https://maymeridian.dev/projects/echo/logo.svg?v=2" alt="" width="36" height="36" align="top"> Echo

Echo is a Windows app for practising voice impressions. It scores a recording
of the user saying a line (a *take*) against a recording of the person being
imitated (the *target*) on a scale from 0 to 100, in six parts, and names the
part that would raise the score most. On the calibration set, a speaker's own
retake scores higher than a same-sex stranger in 96.4% of pairs. All
processing runs on the local computer; no recording leaves it. Installed from
source, Echo runs as a page in a browser instead.

[Project page](https://maymeridian.dev/projects/echo/) · [User guide](docs/guide.md) · [Method and validation](docs/method.md) · [Changelog](CHANGELOG.md) · MIT licence

<img src="https://maymeridian.dev/projects/echo/img/window-dark.webp?v=1" alt="Echo's window after a recording of three people was added. It asks whose voice to practise, and lists each person with their share of the talking, their typical pitch and three lines to play" width="800">

*Figure 1. Echo after a recording of three people was added. Each person is
listed with their share of the talking, their typical pitch and three lines to
play.*

## What it does

- **Practice lines from a recording.** Echo transcribes a YouTube link or an
  uploaded file, splits the speech into lines, and selects five suited to
  practice.
- **Recordings of several people.** In an interview, a podcast or a
  compilation, Echo works out who says each line, plays samples of each person,
  and asks whose voice to practise.
- **A six-part score:** voice, pitch, melody, resonance, articulation and
  rhythm (defined under [Scoring](#scoring)), each calibrated on recordings
  with known answers.
- **Coaching.** After each take, Echo names the part worth the most points and
  gives an exercise for it.
- **Live feedback.** While the user speaks, the page draws their pitch over
  the target's and shows a resonance meter.
- **Phrase-by-phrase training** of pitch, resonance or articulation, including
  moving pitch while holding resonance.
- **Voice checks:** one take on each of several lines, without retries,
  averaged into one score.

<img src="https://maymeridian.dev/projects/echo/img/line-dark.webp?v=4" alt="A take's result in Echo: the target's pitch line with the take's drawn over it, a score of 42 out of 100, and the six parts that make it up" width="560">

*Figure 2. A scored take: the target's pitch contour with the take's drawn
over it, the headline score (42) and the six part scores.*

<img src="https://maymeridian.dev/projects/echo/img/coach-dark.webp?v=4" alt="Echo's coaching after the take: resonance rose from 14 to 83, and the next exercise is for rhythm, because the take was 17% shorter than the target" width="560">

*Figure 3. The coaching after the same take: resonance rose from 14 to 83, and
the next exercise is for rhythm.*

## Install and run

### Windows app

The app requires 64-bit Windows 11, or Windows 10 version 1809 or later.

1. Download `Echo-<version>-setup.exe` (about 560 MB) from the
   [latest release](https://github.com/maymeridian/Echo/releases/latest) and
   open it. It installs Echo for the current user and needs no administrator
   rights.
2. The installer is not signed, so Windows may report an unknown publisher
   ("Windows protected your PC"). Select **More info**, then **Run anyway**.
   The release's notes give the installer's SHA-256, with which the download
   can be checked.
3. Open **Echo** from the Start menu.

The app contains Python 3.12, Echo with its libraries, the five models, Deno
(the JavaScript runtime yt-dlp needs for YouTube links) and the Microsoft C++
runtime, and occupies about 1.3 GB. It needs an internet connection only to
download a video from a link. Its window uses the Microsoft Edge WebView2
Runtime, which is part of Windows 11 and present on most Windows 10 computers;
if it is missing, Echo offers Microsoft's download.

Voices and takes are kept in `%LOCALAPPDATA%\Echo\data`. Installing a later
version replaces the program and keeps this folder. Removing Echo
(**Settings › Apps › Installed apps**) asks whether to delete it.

### From source

Installing from source requires Python 3.10 or later, and a browser with
microphone access (Chrome, Edge or Firefox). YouTube links also require Node,
Deno, Bun or QuickJS, which yt-dlp uses.

```bash
git clone https://github.com/maymeridian/Echo
cd Echo
python -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"     # Windows: .\.venv\Scripts\python
.venv/bin/echo-voice serve                       # Windows: .\.venv\Scripts\echo-voice serve
```

Then open http://127.0.0.1:8000. On first use Echo downloads five models,
about 410 MB in total. Four are checked against pinned SHA-256 hashes; the
fifth, Whisper, is downloaded from Hugging Face.

### Network access

In both forms, Echo's server accepts connections from the local computer only
and refuses state-changing requests from other websites. From source,
`echo-voice serve --host 0.0.0.0` makes it reachable from the local network;
use this only on a trusted network.

## Inputs and outputs

| | |
| --- | --- |
| Target voice | A YouTube link, or an audio or video file |
| Takes | Recordings made in the page from the microphone, up to 30 s each |
| Result of a take | A headline score and six part scores (0–100), a score for each word, and up to three hints |
| Storage | `%LOCALAPPDATA%\Echo\data` (from source: `data/`): audio as WAV files, results as JSON files |

From source, `echo-voice score target.wav take.wav --json` prints the full
result of one take as JSON.

## Usage

1. Paste a YouTube link on the first screen. Echo builds a voice with five
   practice lines; for a 15-minute talk that took 51 s on a desktop computer,
   besides the download. If several people speak in the video, choose whose
   voice to practise.
2. Select the microphone in the sidebar. **Appearance**, below it, changes the
   window from dark, the default, to light or to the system's setting.
3. Open a line, listen to it, and use **Warm up** to find its pitch.
4. Press **Record a take** or the space bar. Recording stops about one second
   after the last word, and the take is scored.
5. Use **Train ›** on any part to practise it phrase by phrase (Figure 4). Run
   a **voice check** once several lines are consistent (Figure 5).

<img src="https://maymeridian.dev/projects/echo/img/train-live-dark.webp?v=4" alt="Echo's trainer on the phrase offer: a map of pitch against resonance with the target's box at the centre, a numbered dot for each attempt, and a ring for the live reading" width="560">

*Figure 4. Training the phrase "offer". Numbered dots are scored attempts, the
ring is the live reading from the microphone, and an attempt inside the dashed
box scores 90 or more.*

<img src="https://maymeridian.dev/projects/echo/img/check-dark.webp?v=4" alt="A voice check in Echo: a score of 35 out of 100 over five lines, the score of each line and of each part, and what to work on" width="560">

*Figure 5. A voice check: the average over five lines (35), each line's score,
each part's average, and the habits that recur in every line.*

The [user guide](docs/guide.md) describes every screen.

## Scoring

The take is first aligned with the target by dynamic time warping (DTW) over
the frames of the encoder of Whisper, a speech recogniser, so that each moment
of the take is compared with the same moment of the target. Both recordings must
therefore contain the same words.

| Part | Weight | Measures |
| --- | --- | --- |
| Voice | 23% | The rating listeners would give the pair when asked whether it is the same speaker, predicted by a model trained on VoxSim ratings [3] |
| Pitch | 14% | The difference in median fundamental frequency (F0), in semitones |
| Melody | 11% | The difference in the shape of the pitch contour |
| Resonance | 18% | The shift of the second and third formants (F2, F3: resonances of the vocal tract), heard as a brighter or darker voice |
| Articulation | 13% | How each sound is formed, as Whisper's encoder represents it |
| Rhythm | 21% | The overall pace, and how evenly it is kept |

Each part's distance is mapped to 0–100 so that a speaker's retake on another
microphone scores about 90 and a same-sex stranger about 20. Each part is
weighted in proportion to how well it separates a retake from a stranger: its
area under the receiver operating characteristic (ROC) curve (AUC) minus 0.5.
A gender estimate and a vocal-fry estimate are shown but not counted. The
[method](docs/method.md) gives every definition and curve.

## Accuracy

| Check | Data | Result |
| --- | --- | --- |
| Retake against stranger | RAVDESS [1], takes through a simulated microphone | The retake scores higher in 96.4% of pairs |
| Agreement with listeners' same-speaker ratings | VCC2018 listening test [2], 21,343 rated pairs | Voice: Pearson correlation 0.55 per pair, 0.94 per system |
| Ranking strangers as listeners do | VoxSim test split [3], 2,775 pairs | Spearman correlation 0.62 on different-speaker pairs (speaker model alone: 0.15) |
| Pitch against a laryngograph | PTDB-TUG [4] | 2.1% of frames more than 20% off |
| Formants against hand-measured vowels | Hillenbrand et al. (1995) [5] | 1.5% of F2 and 2.8% of F3 values more than 15% off |
| Who says each line, two to four people | 125 videos from MSDWild [6] | 96.1% of lines given to the right person (version 1.2.0: 72.3%) |
| Who says each line, three to nine people | 37 videos from MSDWild | 86.1% (version 1.2.0: 62.3%) |
| Words of long recordings | 83 podcasts, talks and monologues | 4.5% to 13.6% of words wrong, depending on the kind |

The [method](docs/method.md) gives the full results and the procedure behind
each.

## Limitations

- The microphone and room in the calibration are simulated. Real phone and
  computer microphones have not been tested.
- Breathy and whispered voices are the least reliable case. On a single take,
  changes a listener would not hear move Resonance by 3 to 8 points for a
  typical take, so the page also shows the last three takes together.
- Melody, rhythm and articulation are calibrated on recordings with known
  answers but have not been compared with listeners' judgements of
  impressions; no public listening test of impressions exists.
- English only.
- In a recording of several people, somebody who says only a few words, or
  speaks mostly at the same time as others, may be missed.
- The Windows app has been tested on Windows 11 only.

## Command-line interface

An installation from source provides these commands:

```bash
echo-voice serve [--host HOST] [--port PORT] [--data DIR]   # run the app
echo-voice score target.wav take.wav [--json]                # score one take
echo-voice import <video link or file> [--name NAME]         # make practice lines from a recording
```

## Reproducing the results

The fitted values shipped in `src/echo_voice/` (`calibration.json`,
`speaker_mean.json`, `similarity_model.json` and `gender_model.json`) are
produced by `tools/calibrate.py`, `tools/train_similarity.py` and
`tools/train_gender.py`; every check above is a command of
`tools/validate.py`. The datasets are not included. The
[method](docs/method.md) gives where to obtain each dataset and the command
for every table.

## Development

```bash
python -m pip install -e ".[dev,e2e]"
python -m pytest -q          # about 12 minutes; the browser tests need Edge or Chrome
ruff check . && ruff format --check .
```

The source is in `src/echo_voice/` (the scorer, the server and the page), the
calibration and validation scripts in `tools/`, the tests in `tests/`, and the
Windows app's window (`Echo.cs`), installer (`Echo.iss`) and build script in
`packaging/windows/`. `python packaging/windows/build.py v<version>` builds
the app of a release, and its installer, into `build/`. It runs on Windows
with [Inno Setup 6](https://jrsoftware.org/isinfo.php), and pins Python, Deno,
the models, WebView2's libraries and Echo's libraries
(`packaging/windows/constraints.txt`).

## Licence and credits

MIT ([LICENSE](LICENSE)). The models have their own licences: Parakeet TDT-CTC
110M (speech recognition), Nemotron-3-Diarization (who speaks when), WeSpeaker
ResNet34-LM (speaker embeddings), UVR-MDX-NET Voc_FT (vocal separation) and
Whisper base.en (alignment and Articulation). The Windows app contains them; an
installation from source downloads them on first use. The fitted values
in `src/echo_voice/` come from RAVDESS (CC BY-NC-SA 4.0), VoxSim and VCC2018
(CC BY 4.0), PTDB-TUG and Hillenbrand et al. (1995); none of their recordings
are included. The test clips in `tests/data/arctic` are from CMU ARCTIC, a
corpus of read speech from Carnegie Mellon University (Kominek and Black,
2004), under the licence in that folder. The Windows app also contains Python,
Deno, Microsoft's WebView2 libraries and C++ runtime, and Echo's libraries,
each under its own licence; its `THIRD-PARTY-NOTICES.txt` lists them.

## References

1. Livingstone, S. R. and Russo, F. A. (2018). The Ryerson Audio-Visual
   Database of Emotional Speech and Song (RAVDESS). *PLoS ONE* 13(5).
   https://doi.org/10.1371/journal.pone.0196391
2. Lorenzo-Trueba, J. et al. (2018). The Voice Conversion Challenge 2018:
   promoting development of parallel and nonparallel methods. *Odyssey 2018*.
   https://arxiv.org/abs/1804.04262
3. Ahn, J. et al. (2024). VoxSim: a perceptual voice similarity dataset.
   *Interspeech 2024*. https://arxiv.org/abs/2407.18505
4. Pirker, G., Wohlmayr, M., Petrik, S. and Pernkopf, F. (2011). A pitch
   tracking corpus with evaluation on multipitch tracking scenario.
   *Interspeech 2011*.
5. Hillenbrand, J., Getty, L. A., Clark, M. J. and Wheeler, K. (1995).
   Acoustic characteristics of American English vowels. *Journal of the
   Acoustical Society of America* 97(5). Data:
   https://github.com/santiagobarreda/hillenbrand_et_al_1995
6. Liu, T. et al. (2022). MSDWild: multi-modal speaker diarization dataset in
   the wild. *Interspeech 2022*. https://x-lance.github.io/MSDWILD/
