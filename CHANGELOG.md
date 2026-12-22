# Changelog

This file lists the changes in each release of Echo, newest first.

## 1.3.1 (2026-12-22)

- A recording no longer fails with "Processing kept stopping before it
  finished" when Echo is opened from its installer and the installer was
  opened from Firefox. Windows then gave Echo the older ONNX Runtime that
  Windows 11 includes, instead of the one installed with Echo, and the
  separation of the voice from music crashed. Echo now always loads its own.
  A recording that failed this way is processed with **Try again**.

## 1.3.0 (2026-12-22)

A recording can now have several people in it. Echo works out who says each
line and asks whose voice to practise, which previous versions often got wrong.
The words are heard by a new speech recogniser, in recordings, lines and takes.

Saved scores change slightly, because every saved take, trainer attempt and
voice check is scored again with the new recogniser at the first start. The six
measures, their scales and their weights are unchanged.

### Recordings of several people

- Lines given to the right person rose from 72.3% to 96.1% on 125 videos
  with two to four people, and from 62.3% to 86.1% on 37 with three to
  nine ([method](docs/method.md#who-says-each-line)). Who speaks is now decided
  word by word with Nemotron-3-Diarization, and a line ends where somebody
  else starts to speak. Previously, a line could hold two people.
- When more than one person might be meant, the voice's page asks **Whose voice
  do you want to practise?** and gives, for each, their share of the talking,
  their typical pitch and up to three lines to play. Previously, Echo took
  whoever talked the most.
- When the voice already has lines, Echo recognises its person in a new
  recording and does not ask.
- If Echo took one person for two, **Same person** joins them.
- A line on which somebody else speaks at the same time is tagged "talked
  over", and one that nobody was clearly heard to say "unsure who". They
  replace the tag "other voice".
- A recording's list of lines can be limited to one person, or show everyone's.
- **Tell the people in it apart again** applies the new method to a recording
  that an earlier version processed. Its lines, and those added from it, stay.

### Words

- Parakeet TDT-CTC 110M replaces Whisper for transcription. It gets as many
  words right in podcasts and more in talks (4.5% wrong instead of 5.6%) and
  monologues (6.9% instead of 8.7%), in about a quarter of the processor time.
- The word check wrongly flags 3.3% of takes that did say the line, instead of
  7.1%.
- The phrases of a line follow the voice more closely: 8% of them now begin or
  end with more than 0.1 s of a neighbouring word, instead of 32%. The words of
  existing lines are timed again when they are next used, and words corrected
  by hand are kept.
- A line corrected by hand may contain digits and hyphens. "1995" and
  "well-known" previously counted as words that the take left out.
- Lines whose words the recogniser was sure of are suggested first.

### Appearance

- Echo is dark by default, in the page and in the app's window. **Appearance** in
  the sidebar changes it to light or to the system's setting. Previously, Echo
  always followed the system.
- On Windows 11, the title bar has the colours of the page, also when Windows
  shows its accent colour on title bars.

### Fixes

- Echo let go of too little memory after adding a line: it held about 3 GB until
  it was closed, and now holds 0.7 GB.
- A link added to an uploaded file before the file had been read made Echo
  download the link and ignore the file.
- A trainer attempt was shown under another phrase if the line had been
  regrouped since. It is now matched by its words.
- On 64-bit Windows, processing a recording ran at normal priority instead of
  below normal, and slowed other programs down.

## 1.2.0 (2026-12-21)

Echo is now a Windows app: one file installs it, and it opens in a window of
its own instead of a browser. An audit of the whole code and a review of the
interface preceded this release, and the faults they found are fixed. The
scoring is unchanged: on the same recordings the previous and the new code
give identical results, and saved scores are kept.

### Windows app

- `Echo-1.2.0-setup.exe` installs Echo for the current user, without
  administrator rights, and adds it to the Start menu. It replaces the
  download of 1.1.2, which opened in a browser from `Start Echo.bat`. The app
  uses the same folder, `%LOCALAPPDATA%\Echo\data`, so voices made with 1.1.2
  are found.
- The three models are part of the app, which therefore needs an internet
  connection only to download a video from a link. The copies that 1.1.2
  downloaded are no longer used and can be deleted: `%USERPROFILE%\.cache\echo`,
  and `models--Systran--faster-whisper-base.en` in
  `%USERPROFILE%\.cache\huggingface\hub`.
- Starting Echo a second time brings its window to the front. Closing the
  window stops everything Echo runs, and a recording being processed then
  continues at the next start.
- The app does not ask for permission to use the microphone. If Windows
  blocks it, Echo opens the settings page on which it can be allowed.
- Removing Echo asks whether to delete the voices and takes, and keeps them
  unless told to.
- `packaging/windows/build.py` builds the app and its installer from a
  release's tag. `packaging/windows/Echo.cs` is the window, and
  `echo_voice.desktop` is the server behind it.

### Links and recordings

- A recording that failed can be tried again or removed from the voice's
  page. If its download failed, Echo can also update yt-dlp and try again,
  which previously took a batch file and a restart.
- A link to a channel is refused within about a second. Previously, Echo first
  read the list of all the channel's videos.
- At most two recordings are processed at once, and others wait. Previously,
  all of them ran at once, and each held its audio and models in memory.
- A long recording is transcribed in pieces of up to 20 minutes, cut where it
  is quiet. Two hours of continuous speech now need at most 1.8 GB of memory,
  instead of 7.3 GB.
- A clip without a voice in it is refused. Previously, what vocal separation
  left of the music was turned up and became the line.
- A file can be dropped on a voice's page to add it.
- Closing Echo three times while a recording was processed marked the
  recording as failed. An interrupted run no longer counts as an attempt.

### Saved data

- A single damaged file could keep Echo from starting. It is now left out,
  and a voice whose own file is damaged keeps its lines as "Recovered voice".
- A file reaches the disk before it replaces the previous version, so that a
  power cut cannot leave an empty one.
- A voice, line or recording is deleted whole or not at all. Previously, a
  file still open in another program left the rest of it half deleted.
- Lines, recordings and voice checks added to a link's voice before it joined
  its channel's existing voice now move with it. Previously, they disappeared
  from the page.
- Two recordings that finished together for one voice could add the same line
  twice; each line is now added once.

### Practising

- Adding a clip to a voice while a take was being recorded on another page
  discarded the take. The take now continues, and the clip is added quietly.
- A take or clip that the server fails on can be sent again; previously it
  was lost.
- Leaving the trainer while an attempt was measured left **Record** without
  effect until the page was reloaded.
- A line opened while the previous one was loading could show the previous
  line's guide.
- A double click on the last step saved a voice check twice.
- In a voice check, a take cut short by the microphone going away no longer
  counts, and the line can be recorded again.
- **Space** pressed the button clicked last instead of starting a take.

### Interface

- Questions, such as a voice's name or whether to delete it, appear in Echo's
  own dialog, on the page.
- Messages stay in view at the top of the page when it is scrolled, and those
  that need no action disappear after 10 s.
- Text on buttons and small text in the accent colour now have a contrast
  ratio of at least 4.6:1; the lowest was 2.6:1.
- The page is centred in wide windows, and **Record a take** stays in view in
  small ones.
- The microphone list's first entry is called **System default**.

### Speed

- With 10 voices of 40 lines and 3 recordings each, the list of voices loads
  in 0.56 s instead of 8.42 s, and a voice's page in 0.54 s instead of 1.91 s.

## 1.1.2 (2026-12-09)

A new installation of Echo starts again: 1.1.1 refused the speaker model that
its publisher has distributed since 2026-12-07. This release also adds a
Windows download that runs without installing anything, and fixes the faults
found while the code and documentation were reorganised.

The reorganisation alone changed no behaviour: every saved take, trainer
attempt and voice check was scored again from its audio with the previous and
the new code, every result and every API response was byte-identical, and all
86 tests passed before and after. Of the fixes, only the one for trainer
attempts on regrouped words changes a saved result.

### Installation

- On 2026-12-07 the publisher of the speaker model replaced its file with one
  whose weights and graph are identical and whose metadata has one more entry,
  which Echo does not read. Echo 1.1.1 accepted only the earlier file's
  SHA-256, so on a computer without the model every start failed with "The
  downloaded wespeaker_en_voxceleb_resnet34_LM.onnx doesn't match its expected
  hash". Both files are now accepted, and scores are unchanged.
- The release has a Windows download, `Echo-1.1.2-windows.zip`. It contains
  Python 3.12, Echo with its libraries, Deno (the JavaScript runtime yt-dlp
  needs for YouTube links) and the Microsoft C++ runtime. `Start Echo.bat`
  starts Echo and opens it in the browser, and `Update yt-dlp.bat` updates the
  video downloader. Voices and takes are kept in `%LOCALAPPDATA%\Echo\data`.
  `packaging/windows/build.py` builds the download from a release's tag.

### Fixes

- Choosing a recording's speaker while it was still being processed could be
  undone: the processing job rewrote the recording's `meta.json` from its own
  copy. The job now writes only the fields it changed, and the server and the
  job each read and write that file under a lock shared between the two
  processes.
- A trainer attempt made before a line's words were regrouped failed to be
  scored again at every start. It is now measured against the unit that holds
  it, the unit the page lists it under; one that no unit holds is left as it
  is.
- An attempt at a word with too little sound to measure was saved without its
  length against the word, which every other attempt has.
- Deleting a recording whose processing took over 10 s to stop returned a
  server error; it now asks to try again in a moment.
- Leaving the trimming page while its selection was playing kept the audio
  playing.
- Showing an earlier take from the line's history reported nothing when the
  request failed, and could show the take on another line opened meanwhile.
- "Next line" on a recording still being processed reported an internal
  error; it now says the recording is still being processed.
- Drawing the trimming page's waveform scanned the whole clip, up to 10
  minutes, and looked up a colour for every pixel column at each move of a
  slider; the peak is now found once and the colours once a drawing.
- `tools/check_live_pitch.mjs` and `tools/check_live_resonance.mjs` failed or
  printed "NaN" for a group with nothing to measure; they now print "n/a".
- `tools/validate.py` broke ties between speakers by set order, which changes
  from run to run; ties now go to the first. Its formant check also reports
  the share of reference values a method gave no estimate for, which it
  collected but did not print.
- Two tests checked less than they claimed: one read a voice's line count
  from before the upload it was checking, and one described a second
  speaker's attempt at a word that it did not make. Both now check it.

### Code

- Every source file opens with a header giving its path, author and purpose.
  Every function and class has a docstring, and long files are divided into
  named sections.
- Lines are at most 100 characters; a statement that does not fit puts one
  item per line. `ruff format` and `ruff check`, configured in
  `pyproject.toml`, enforce both.
- Duplicated code is merged into shared helpers, and unused code is removed.

### Documentation

- The README, the user guide (`docs/guide.md`) and the method
  (`docs/method.md`) are rewritten in a formal register, with terms defined on
  first use, numbered tables and lists of references.
- The README's "Install and run" heading restores the project page's link to
  it. The section now begins with the Windows download, and states that only
  the speaker and vocal-separation models are checked against pinned hashes;
  Whisper is downloaded from Hugging Face.

## 1.1.1 (2026-11-20)

The source code is now public, under the MIT licence. This release fixes the
problems that a review of the whole code found before publication.

### Security

- Other websites can no longer use Echo's server. Previously, a page on
  another site could make the browser queue downloads or delete voices, and,
  through DNS (Domain Name System) rebinding, read the application
  programming interface (API), including the audio of takes. Echo now answers
  only requests made to its own address, and only its own page can change
  anything.
- An upload over the size limit is refused before it is read in.
- Live streams are refused, because they have no end to wait for, and a
  download stops at 2 GB.

### Recording

- Pressing Record or Space a second time while the microphone was still
  opening started a second recording that nothing could stop, after which
  every take ended within a quarter of a second. Nothing new can now start
  while a take is starting or being scored.
- Leaving a line in the middle of a take now discards the take. Previously,
  the take was scored against whichever line was open when it stopped.
- If the microphone is unplugged during a take, the take now ends and is
  scored with what was recorded. Previously, the page stopped responding.
- A take that begins with a moment of digital silence, as produced when a
  device wakes up or a Bluetooth headset switches mode, no longer fails to
  stop in a noisy room.
- The live meters no longer mistake a DC offset (a constant shift in the
  microphone's signal) for a voice.
- Errors from the server are shown as text, not as "[object Object]".

### Saved data

- Saved audio is no longer trimmed a second time when it is read back. The
  second trim moved a line's ends by up to 60 ms relative to its word timings,
  and by 160 ms on a clip that starts in digital silence. Saved takes are
  scored again the first time 1.1.1 starts, as with 1.1.0.
- Rescoring continues past a take whose audio is missing. A voice check is
  recalculated only once all its takes have been rescored.
- Choosing another speaker in a recording no longer deletes lines that have
  been practised in the trainer but not yet in a take.
- A name given to a voice while its video is downloading is now kept.
  Previously, the channel's name replaced it.
- Two simultaneous changes to a line or a voice no longer undo each other.
- A recording's list of lines is written whole, so an interrupted job cannot
  leave half a file behind.
- Splitting off a speaker marks the copy as ready only once it is complete.
- Auto-pick and Add cannot be clicked a second time while they run.

### Known limitations

- With the microphone open and no one speaking, a steady hum can appear as a
  pitch in the live readout. Echo cannot yet tell a hum from a very soft voice
  without also hiding the soft voice.

## 1.1.0 (2026-11-17)

Every measurement was audited against recordings whose correct answer is
known and against 70 real takes, and the parts that failed were rebuilt.
Scores from 1.0.0 and 1.1.0 are on different scales, so saved takes and voice
checks are scored again the first time 1.1.0 starts.

### Audit findings

- **Articulation responded to the voice, not to the speech sounds.** On the
  calibration recordings, a stranger saying the correct line scored the same
  as the correct person saying a different sentence. A take against a breathy
  voice scored 0 whatever was said.
- **Resonance was unreliable on a breathy or high voice.** The formant tracker
  took the first harmonic for the first formant as often as it found the
  formant. The line was read at one formant ceiling (the upper frequency limit
  of the formant search) and the take at another, and read that way a line did
  not score level with a copy of itself. Real takes against a breathy voice
  scored near zero whatever was done (a median of 13).
- **Rhythm and Resonance changed with the click on Stop.** A second of silence
  and a click after the last word changed Rhythm by 49 points and Resonance by
  38 points for one take in ten. Half of Rhythm was a measure that barely
  distinguished a retake from a stranger.
- **Pitch and Voice were robust.** The same changes moved Pitch by nothing and
  Voice by under 1 point for a typical take.

### Scoring

- Takes are aligned with the target by what a speech recogniser hears in
  each, not by their spectra. A line's words now land a median 50 ms from
  where the take's own transcript places them, against 80 ms before, and more
  than 200 ms off for 6% of words, against 16% before.
- Articulation compares those speech sounds, whoever is speaking. The real
  person saying the line again scores about 90, a stranger reading the same
  line around 80, and a different sentence about 20.
- Resonance is read from the second and third formants, with both recordings
  read at one formant ceiling and at four more ceilings around it.
- In Rhythm, pace is still the length from the first to the last voiced
  sound, now without a stray blip at either end. Timing within the line is read at
  ten stretches of it, and distinguishes a retake from a stranger far better
  than before: an area under the curve (AUC) of 0.71, up from 0.59, where 0.5
  is chance.
- A short isolated sound at either end of a recording, such as the click on
  Stop, is cut before anything is measured.
- From the third take on a line, the Resonance row also shows where the last
  three takes lie together, which is steadier than the reading from one take.
- Vocal fry is a new read beside the parts, not counted in the score: the
  share of the target's voiced sound that drops into a low creak, and the same
  share for the take. It explains lines on which Pitch could not previously be
  matched.

### Recording

- A take stops by itself about a second after the last word. The silence it
  waits for is derived from the line's own pauses, and the button and Space
  still stop it at any moment. A scored attempt in the trainer stops in the
  same way. The behaviour can be switched off under the microphone list, to
  stop each take by hand.

### Lines

- A suggested line that starts in the middle of a sentence is widened back to
  the sentence's start when it is added. Auto-pick leaves out a line it cannot
  repair.

### Fixes

- The tail of the live ring in the trainer no longer starts with a line from
  the middle of the map. It begins once both pitch and resonance have a
  reading.

### Known limitations

- Resonance on one short take is still a rough reading. Now that takes are no
  longer pinned near zero, small changes move it: cutting 30 ms off a take
  moves it by 3 points for a typical take and by 19 points for one take in
  ten, and faint hiss by 8 and 42 points. Judge it over several takes.
- On the Voice Conversion Challenge 2018 (VCC 2018) listening test, the
  headline score now agrees less with listeners: a Pearson correlation of 0.48
  per pair and 0.90 per system, down from 0.53 and 0.94. Those listeners
  judged only whether two clips were of the same speaker, and Articulation no
  longer responds to the speaker. The Voice part, which answers that question,
  is unchanged at 0.55 and 0.94. The details are in
  [docs/method.md](docs/method.md).
- The calibration's microphone is still simulated, and neither the vocal-fry
  read nor the new Articulation has been checked against listeners.

## 1.0.0 (2026-11-16)

The first release. Echo is a local web app for practising a voice impression:
it finds a voice's lines in a video, scores takes from 0 to 100 in the way
listeners judge voices, and states what to work on next. Everything runs on
the user's own computer.

### Creating a voice

- A voice can be created from a pasted YouTube link, an uploaded recording or
  a recorded clip. A long recording is transcribed and split into lines at its
  pauses.
- Speakers are told apart, and the user chooses whose voice to practise.
- The five best lines are picked automatically: whole sentences of around
  3.5 seconds, clearly voiced, at the voice's usual pitch. More lines are
  suggested, and lines can also be picked by hand.
- Music and background sound are removed from every line before it is scored.

### Scoring

- The score is made of six parts: voice, pitch, melody, resonance,
  articulation and rhythm. The real person on another microphone scores about
  90; a stranger saying the same line scores about 20.
- The voice part predicts the rating listeners would give the pair.
- Resonance is measured at one formant ceiling per speaker, so a reading
  changes when the voice changes and not when the tracker changes its choice
  of ceiling.
- A gender read is shown beside the parts and is not counted in the score.
- A line whose pitch cannot be trusted (creaky voice, an octave error) is not
  scored on pitch or melody.

### Practising

- A coach picks one part to work on after every take and stays on it until
  the part is close.
- The line is shown phrase by phrase, with words said in one breath kept
  together. Clicking a phrase plays the target saying it, then the take.
- The trainer works on pitch, resonance or articulation one phrase at a time,
  with a map of pitch against resonance for practising moving one while
  holding the other.
- During speech, the user's pitch is drawn over the target's, and a meter
  shows the user's resonance against the target's. In the trainer a ring
  follows the voice on the map, and "Try it live" does the same without
  scoring or keeping anything.
- A voice check takes one take on each of several lines, with no retries, and
  averages them into the voice score.
- Every take and trainer attempt is kept, with a progress view for each voice.

### Microphone

- The microphone is chosen in the sidebar. Echo remembers the choice and asks
  the browser for exactly that microphone, which matters when the system's
  default is a virtual device that hears nothing.
- The microphone stays open between takes, so a browser that asks for
  permission every time the microphone is opened asks only once.
- A microphone that gives no sound at all is reported during recording.

### Reliability

- Data files are written whole or not at all, so a crash cannot leave half a
  file behind. A damaged file is left out of its list and does not prevent the
  rest from opening.
- The same audio always gives the same transcript.
- A number such as "12,000" is treated as one word, as written.

### Validation

- Human judgments: a Pearson correlation of 0.53 per pair and 0.94 per system
  on the Voice Conversion Challenge 2018 listening test.
- Listeners' ratings of real-world clips (VoxSim): on pairs of different
  speakers, a rank correlation of 0.62 with the ratings, up from 0.15 with a
  speaker model alone.
- Pitch was checked against a laryngograph (an instrument that measures
  vocal-fold contact directly), formants against hand-checked vowels, the live
  pitch and resonance trackers against the app's own measurements, and speaker
  separation on 330 test recordings.

Every number, and how to reproduce it, is in [docs/method.md](docs/method.md).

### Known limitations

- The calibration's microphone is simulated. The check on real devices has
  not yet been done.
- Whispered and breathy voices are the difficult case: pitch and formants are
  least dependable there, and the live resonance meter has not been checked on
  them.
- Lines are split at pauses, not where the speaker changes, so two people
  speaking with no pause between them can share a line.
- Only English is supported.
