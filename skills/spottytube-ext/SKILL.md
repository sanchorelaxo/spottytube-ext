---
name: spottytube-ext
description: Use when editing SpottyTube settings, bridge, or pipeline.
version: 1.0.0
author: Hermes Agent
license: MIT
metadata:
  hermes:
    tags: [spottytube, spotykach, ffmpeg, chrome-extension, audio-pipeline, tdd]
    related_skills: [sample-hub, spotykach, ffmpeg, test-driven-development]
---

# SpottyTube (spottytube-ext)

An MV3 browser extension plus a local bridge (127.0.0.1:8765) plus a CLI
sampler. The tool downloads audio, cuts a range with ffmpeg, re-headers it as a
plain 48 kHz float WAV, and lands it on a Spotykach tape/slot over USB or SD.
Repo: ~/Documents/git/spottytube-ext (extension/, bridge/, tools/,
tests/, install.sh).

## When to Use

Any work in ~/Documents/git/spottytube-ext: the MV3 extension
(extension/), the local bridge (bridge/), the download/cut/retime tool
(tools/), the settings schema, or the USB/SD install path. Work here is strict
TDD with real files, one phase per commit; design docs precede multi-step
changes.

## The e2e/ browser harness: re-use before rewriting

Real end-to-end drives of the live widget live in e2e/: `cdp.mjs` is a
no-install CDP library (targets(), version(), rpc(), evalIn(), waitForTarget(),
and detectBrowser()), and `e2e_send.mjs` is a thin driver that imports its
primitives from cdp.mjs instead of inlining them. Node 22+ only (global fetch
and WebSocket; there is no package.json and no npm step).

When a new area needs a live-browser test (a different widget control, a new
panel row, a login wall, a different transport), EXTEND the harness, never
throw away and rewrite it:

- Pull the shared CDP plumbing (target discovery, rpc, evalIn, detection) from
  cdp.mjs; add a new exported primitive there only when it is genuinely
  reusable, and keep the one-off flow byte-specific in the driver script.
- Copy e2e_send.mjs to a new driver for the new flow and change only the
  flow, keeping the DEBUG/VIDEO/etc. env-knob pattern so the same driver
  retargets across Chrome / Brave / Chromium without editing code.
- Do NOT re-inline evalIn/rpc/targets in a new script -- that is how the old
  scratch driver and the repo driver drifted into two divergent copies.

### Browser detection is the process name, not the CDP string

Every Chromium family reports `product: "Chrome/x"` over CDP, and the
Flatpak/Snap builds strip their brand token from the User-Agent (a Flatpak
Brave on :9333 answers /json/version with "Chrome/158" and a plain Chrome UA).
So detection must be layered, and detectBrowser() in cdp.mjs already is:

1. Linux process name (authoritative): resolve the pid listening on the debug
   port (`ss -ltnp "sport = :PORT"`) and read /proc/<pid>/comm, then classify
   brave / chromium / chrome / edge / unknown from the binary name.
2. CDP product string, then User-Agent token, as the fallback only (non-Linux,
   a remote browser, or no /proc access) -- it cannot separate Chrome from
   Brave, it only reports "chrome" for both.

A run prints a `BROWSER:` summary line first (e2e_send.mjs), so a drive is
self-describing about which engine and brand it touched. The broken-extension
wake / SET-pointerdown / worker-capture gotchas live in e2e/README.md -- read
it before building a new drive, and extend it when a new flow teaches a new
one. e2e/ is the durable home for these files: they must survive scratch
pruning, so never leave the only copy in ~/.hermes/cache/scratch.

## Adding or changing a setting: schema-first

One schema is the single source of truth; the panel, the bridge and the tool
all read it. Add a field to settings.py and it shows up in the panel with no
edit to extension/content.js.

1. Append a dict to SCHEMA in tools/settings.py: key, section, scope
   (tool/widget/card/bridge), label, control (select/checkbox/number/text),
   help (the on-hover user-facing doc), default, plus per-control extras --
   min/max/step for number, choices (build with _choice()) for select.
2. Do not hand-validate in the tool. _coerce() enforces type/range/choices
   generically; put rules that span fields (A must differ from B, etc.) in
   _cross_check().
3. The bridge serves the schema at GET /settings and validates posts in
   _post_settings(); save() is atomic and nothing needs a restart.
4. In the tool, read settings per call with settings.load(). Give the function
   an explicit argument defaulting to None and resolve it from the file -- that
   is how CLI flags and tests override a single run.
5. Document the field in the README's `## Settings` section in the same change,
   in the exact shape the suite parses (tests/test_settings.py,
   TestReadmeSettingsSection -- see the section below): a new setting is not
   finished until its prose exists, and a stale bullet for a removed key fails
   just as loudly.

### Changing an existing field's control type

Flipping a field from text to select (or checkbox, or number) is a schema
change AND a data migration. Five places move, not one:

1. `choices` become the whole legal set, so the `default` must be one of them
   (TestSchema asserts the shipped default is offered). Keeping blank as the
   default therefore needs an explicit blank `_choice("", "...")` -- an empty
   string is not implicitly allowed. Shape to copy: `nr_model`, default `""`,
   first choice `("", "built-in default")`.
2. `_coerce`'s refusal hint interpolates the choices, so the blank choice
   prints as `must be one of , mp, lq ...`. Filter the blanks out of the hint
   (`named = [choice for choice in allowed if choice]`) while still accepting
   the blank value.
3. The README bullet's `shown` changes form with the control: `str(default)`
   for a select, so an empty default is `` (``) `` and NOT the text form
   `` (`""`) ``. Edit the bullet, not only its prose, then run
   TestReadmeSettingsSection.
4. Closing an open text field makes previously-legal stored values illegal.
   Walk both ends of that path and probe them: `load()` must degrade the
   refused value to the default per key rather than raise (a hand-edited
   settings.json must never brick the panel), and the save path must refuse it
   by name -- `validate({key: "nope"})` -> `(None, ["<key> must be one of ..."])`,
   while the blank value is still accepted.
5. Grep the tests for that field BEFORE rewriting the test that used it: the
   field you are converting may be the only witness of some other behaviour.
   A converted field that was the last test feeding whitespace to `_coerce`
   means swapping its input for a valid choice silently deletes the only test
   of `.strip()`, and the suite stays green while the guard becomes deletable.
   Re-home that witness on a field that keeps its old shape (a text key like
   `cache_dir`) in the same change, and mutation-test the orphaned guard.

Panel order and grouping come from SECTIONS. Collapse/expand is section
metadata, not a new control type. SECTIONS order is the panel's top-to-bottom
order, and the catch-all `advanced` group stays LAST (user preference);
tests/test_settings.py pins it with test_advanced_is_the_last_section.

### A save must touch the card only for a changed device value

The panel renders from the schema and posts the fields it holds, so a posted key
is not evidence that its value moved: `if any(k in body for k in CARD_KEYS)` is
true on every save, and the user gets the insert-the-card nag for a change they
did not make. Decide from values, not key presence: validate() already merges the
partial body over the stored file, so read the stored settings first, compare the
coerced merged values against them for the card keys, and call
write_card_config() only when one actually differs. The same rule answers any
"did this save change anything" question.

Narrowing WHEN the card is written (or any other "only when X" change) makes
prose elsewhere false, and nothing goes red. Grep the README for the old claim
and fix every hit in the same change: the per-key bullets in `## Settings` AND
the matching `help` string for each key, plus both scope bullets. The scope
bullet often already states the new rule, so the file contradicts itself and
still passes every test -- no test compares README prose against `help` text
(the README parser checks key, group, order and shown default only). Keep the
bullet and the help word-parallel anyway; the README promises the bullet carries
the hover help's own words.

See references/settings-and-card.md for the POST contract, the write_card_config
reply shapes and the card-write test recipe.

## A panel helper is not a setting

A one-click control that fills other fields (a preset, a shortcut row) is not a
schema key, and it must not behave like one.

- It writes the value of the EXISTING controls, so the user sees exactly what
  Save will send. Never add it to `settingsState.inputs`: that map is what
  `collectValues()` posts, so an entry there is stored as if it were a setting
  (an unknown key then makes the save path refuse), and `renderFields()` empties
  the map, the innerHTML and the fields object on every re-render.
- Its values must satisfy `_coerce`. Number fields enforce min/max, so a preset
  writing `highpass_hz = 200` works only while that field's bound allows 200; a
  preset that writes an out-of-range value leaves the panel in a state the user
  cannot save, which is worse than no preset. Read the bounds in
  tools/settings.py before choosing the values.
- Install it inside the section callback that owns one of its fields, where the
  section's group element is in scope -- an install call placed after the section
  loop, beside a per-field helper, has no such element and fails at runtime.
  Return early when any control it writes is missing, since the panel renders
  whatever schema the bridge serves.
- Document it in the README as prose, never as a ``- `key` (`shown`)`` bullet and
  never under a new `### heading`: the Settings parser compares the set of
  bullets and the set of group headings against the schema, so a non-setting
  bullet reads as an unknown key and fails TestReadmeSettingsSection.
- Have the wiring test assert the source never reaches `settingsState.inputs.set`
  or `collectValues` -- that is what keeps the helper an affordance rather than
  a hidden setting.

## The README's `## Settings` section is tested, not decorative

That section is read back against tools/settings.py in both directions: a key
added to the schema with no bullet is a real setting invisible to whoever reads
the repo instead of the panel, and a bullet left behind for a key the schema no
longer carries documents a knob that cannot be set. The parser is stricter than
prose, in ways worth knowing before you write 41 bullets:

- The heading must be exactly `## Settings` -- the test splits on that literal
  line -- and the section ends at the next line starting `## `.
- A bullet counts only when it starts at column 0: ``- `key` (`shown`)``. An
  indented bullet, or one written ``* `key` `` or `- key (shown)`, is invisible
  to the test, so the key reports as undocumented while the README plainly
  shows it.
- Group titles are exactly the SECTIONS labels and nothing else: the test
  compares the set of groups to the set of labels, so one extra
  `### <anything>` inside the section fails it. Group ORDER is free; the order
  of keys WITHIN a group must be the schema's order for that section.
- Bullets written before the first `###` heading are dropped, so a key that
  only appears in the intro is reported missing.
- `shown` is the shipped default as the panel renders it: `on`/`off` for a
  checkbox, the value or `""` for text, else `str(default)` -- an int prints
  `11` and a float `11.0`. It is compared as a string, and the regex stops just
  after the closing parenthesis, so the separator and the prose after it are
  free: match the dashes and backticks the neighbouring bullets already use.
- Everything else is ignored and can sit between bullets -- paragraphs,
  `- **Bold** -- ...` lines, and a bullet that only mentions a key inline.
- Prose continues inside an existing bullet on indented lines, with the
  bullet's own separator; a second column-0 `- ` line is a NEW bullet and
  registers as another key, which fails the schema comparison as unknown or
  duplicate. The multi-line `nr_model` bullet is the shape to copy.

Each bullet should answer what the panel cannot: the value it ships, what it
does, when it is worth changing, the field's own `help` text (that string is
the on-hover documentation), and the scope, since tool / widget / card / bridge
is what tells a reader whether a change needs the card mounted or a power-cycle.
Verify with code, never by eye: pull every ``- `key` (`shown`)`` pair out of the
README, render the same pairs from the schema, and diff both ways (missing key,
unknown key, wrong default, bullet under the wrong group). Forty-one bullets
read fine while one says `11` where the schema ships `11.0`. To replace a whole
section, splice the file in Python between two `## ` heading marks,
byte-preserving outside them, and match the document's existing separators
rather than retyping the file, so the diff shows only the section that changed.

## "The panel shows the wrong default": check three places, in order

A rendered control shows the STORED value, not the schema default, whenever a
value is stored. So a wrong-looking default survives a correct schema, and
checking the schema first wastes the trip and tempts you to "fix" a default that
is already right. Grep the README before concluding a default is wrong: it
usually documents the intended one, and a doc saying append while the panel says
bump is describing drift, not a decision.

1. The stored value in ~/.config/spottytube/settings.json. A stale value beats
   the schema default. Reset the one key through the module, never by hand
   editing the JSON:

       merged, errors = settings.validate({"default_mode": "append"})
       settings.save(merged, settings.config_path())   # atomic, whole merged dict

   validate() merges over the stored file, save() replaces it via os.replace,
   and every other key survives (check the key count before and after). A stored
   value that contradicts the intended default is not evidence someone chose it:
   a pre-change widget that hardcoded the old default persisted it. Report which
   value you changed and how to put it back.
2. extension/content.js fieldRow(), which renders each control from the schema
   field and owns the no-stored-value fallback. Selects are the trap:
   `input.value = ""` matches no option, so the control renders BLANK instead of
   defaulting to the first choice (verified in Chrome: selectedIndex -1, value
   ""), and a blank select then fails the save path because _coerce() rejects a
   value outside the choices ("<key> must be one of ..."). The select branch must
   honor the schema default:

       input.value = value == null ? String(field.default ?? "") : String(value);

   Only selects misrender on a non-matching value; the checkbox/number/text
   branches still fall back to "".
3. The default in the schema (tools/settings.py) -- check it last, and confirm
   the field's `choices` actually contain the value you want as the default.

## Live broadcasts: sample segments by timestamp, wait in the widget

A live HLS playlist cannot be ffmpeg-seeked: the seek counts from the live
edge, burns the offset in real time and writes the wrong audio (767 s wall for
a 41 s clip). The tool instead fetches the media playlist without
`_HLS_skip=YES`, places every segment by `#EXT-X-PROGRAM-DATE-TIME` (never by
summing `#EXTINF`, which drifts by 16 s), downloads only the covering segments
and cuts the local copy by decoding (`-c:a pcm_s16le`; `-c copy` lands on a
keyframe and can shift the clip). A range past the live edge fails at once
with "requested range not yet broadcast" and never falls back to the whole
file. `extension/content.js` owns the waiting: `liveEdge()` reads the player's
seekable end and `awaitBroadcast(end)` sends only once the edge is 4 s past
the range end. Full recipe in references/live-hls-sampling.md.

## Pitfalls

- The extension pins the bridge URL in TWO places that must change together:
  `extension/background.js` `BASE` and `extension/manifest.json`
  `host_permissions` (both `http://127.0.0.1:8765`). To end-to-end test a
  branch whose bridge adds endpoints the live bridge lacks, run that branch's
  bridge on a scratch port and load a scratch copy of `extension/` with both
  pins repointed at that port — never stop or repoint the live
  `spottytube-bridge.service` on 8765, which is serving the user's installed
  extension.

- A settings row that only means something under another row is greyed with a
  `sync<Name>()` helper called at the END of `renderFields` (see
  `syncModelPicker`, `syncSliceDeps`): it registers a `change` listener on the
  parent control, disables the dependent ones, and leaves their VALUES alone so
  `collectValues()` still posts them and Save keeps the choice. Return early when
  the bridge sends no such rows (older bridge). The row's own `background` and
  `color` beat Brave's UA disabled style, so the grey needs its own rule
  (`.srow select:disabled, .srow input:disabled { opacity: .45 }`) or nothing
  looks disabled. Test it by extracting the shipped body and running it against
  stub inputs asserting BOTH directions: flipping `!x.checked` to `x.checked`
  must fail the test (a token grep passes either way). When the next row depends on a dependent
  row's VALUE instead (pad only under a padded boundary), give that row its own
  `change` listener as well and keep the original control as the gate, so the
  whole chain goes dark together instead of leaving one live row that changes
  nothing about the build. Read the pad/boundary pair in `syncSliceDeps` for the
  shape.
- Patching one branch of an if/else chain can swallow the NEXT branch's opening
  line (`} else if (field.control === "checkbox") {`), re-parenting every branch
  below it into the one you edited. It stays syntactically valid, so
  `node --check` passes and the other tests can still pass -- re-read the
  patched region and count the branches instead of trusting the diff hunk, and
  put the next branch's opening line in BOTH old_string and new_string so it
  cannot be dropped.
- Run the python suite as `python3 -m unittest discover -s tests -t .`. Without
  `-t .` the modules import top-level, tests/__init__.py never runs, and its
  SPOTTYTUBE_SETTINGS pin is lost -- so the suite reads the developer's real
  ~/.config/spottytube/settings.json and fails on that machine only (symptom:
  test_default_mode_is_append_and_passes_no_flag gets 'bump'). (why: discovery
  only imports the package when the top-level dir is passed.)
- wav_builder.py is vendored: exactly one copy in tools/, imported by both
  sample_tool and the bridge. Nothing fetches it and nothing hashes it -- the
  old install.sh "check" only printed the sha256 of the file it had just
  written, with no expected digest, so it could not detect drift. To update,
  copy the file from the Spotykach skill repo byte-for-byte and run the tests
  (tests/test_wav_builder.py asserts a single copy exists in the repo).
- Do NOT widen the SECTIONS tuples. SECTIONS is ((key, label), ...) and
  tests/test_settings.py unpacks it as 2-tuples and asserts every field's
  section is in it. Put new per-section metadata (collapsible/collapsed) in a
  separate map, and widen the bridge's `sections` payload instead -- the
  payload shape is not pinned by a test. (why: 3-tuples break the unpack and
  the schema test.)
- Duration math assumes 2 channels. sample_tool.wav_seconds computes frames
  with 4 * wb.CHANNELS, and wav_builder's slot validation asserts
  channels == CHANNELS. If a change ever really alters the channel count,
  thread it through both; wb.convert(src, dst, sr, ch, fmt) already takes ch.
- Mono output means dual mono, never `-ac 1`. The firmware refuses a
  1-channel WAV with upload status 12 ("device rejected the file format"); a
  mono build downmixes and duplicates into both channels
  (`pan=stereo|c0=c0|c1=c0`) and stays a 2-channel file, so wav_seconds and
  the slot check stay as they are. (why: verified on the unit -- the identical
  2-channel file accepted through the same code path. config.txt's slc_mn_a/b
  are deck slice polyphony, unrelated to output channel count.)
- Keep ONE authority for a filter the pipeline can reach twice. extract_segment
  already takes loudnorm= and loudnorm_i=, and the chain's cfg dict also
  carries loudnorm -- do not let both drive it. Rule: when cfg is passed, cfg
  is the only authority; the legacy loudnorm args apply on the cfg-is-None
  path only, and build_sample folds its resolved values into the cfg it hands
  down. Treat any later parameter added to that signature the same way. (why:
  two governors for one filter either apply it twice or diverge silently when
  one is ignored.)
- extract_segment with cfg=None stays byte-identical to the old slice: no cut
  chain, no declick. The new filters apply only when a cfg is passed, so the
  default-on declick reaches the user through build_sample (CLI and bridge) and
  no direct library call changes output. (why: the default-settings rule is
  that nothing alters output except the declick, and existing tests call
  extract_segment with no cfg at all.)
- extract_segment raises "source shorter than the requested range" when the
  produced WAV is shorter than asked; trimming silence does exactly that, so
  relax or account for that guard whenever a trim is on.
- **A right-length cut can still be digital silence, and no log will say so.**
  The de-click tapers are absolute times on the ffmpeg filter graph's clock,
  and that clock's origin follows where the range sits relative to `-i`: the
  `fast` seek reaches the graph 0-based, while `accurate` (range after `-i`)
  runs on the source's own clock -- measured 12.0..21.0 for a 9 s cut starting
  at 12 s. A taper anchored to a 0-based clock therefore sits outside the kept
  range, and `afade` holds its terminal gain: gain 0 across the whole cut.
  ffmpeg exits 0 with an empty stderr, the WAV is the exact requested length,
  and the deck loads a silent sample -- so `-p warning`, the job's own record
  (exit 0, installed true) and every stderr grep all come back clean. Absence
  of errors is never evidence for this pipeline; only the delivered bytes are.
  Anchor both tapers to the graph origin (`_graph_origin(seek, start)` feeding
  `cut_filters(..., t0=...)`) and keep the twin guard, `is_digital_silence()` in
  extract_segment, so an all-zero cut is refused and deleted instead of shipped.
  `asetpts=PTS-STARTPTS` inside `-af` is NOT a fix -- measured, the cut stays
  silent. Mechanism, measurements and the reverse-pair trap:
  references/ffmpeg-chain.md.
- **Verify a cut fix on the real failing inputs, offline.** Replay the ranges
  from the jobs that went wrong through the shipped entry point
  (extract_segment) against the live ~/.config/spottytube/settings.json, and
  report nonzero-sample counts plus RMS per range in both seek modes. A suite
  green on synthetic fixtures does not prove the user's own source is audible.
  Do NOT use an already-built segment on the card/cache as a byte-identity
  reference for the default path: settings drift between jobs (that is exactly
  how the seek mode changed unnoticed), so the digests differ for innocent
  reasons. Pin byte-identity with the suite's own legacy-chain test instead.
- Keep new ffmpeg passes conditional. A 1x retime is a plain file copy and the
  default path spawns no extra process; only spawn a pass when its setting
  actually needs one, so defaults stay no-ops and change no existing output.
- Adding a NEW external binary to the pipeline (a detector ffmpeg cannot do,
  e.g. aubio for beats): resolve it with `shutil.which(...)` returning `None`
  when absent -- do NOT copy `wav_builder.ffmpeg()`'s `or "ffmpeg"` fallback,
  which hides absence until a spawn-time FileNotFoundError. Then unit-test the
  caller's subprocess wiring WITHOUT the real binary on the box: write a fake
  executable script (shebang `#!/usr/bin/env python3`, prints fixed lines to
  stdout, `chmod 0o755`) and take it through an injectable `binary=` keyword,
  rather than `skipUnless`-ing the test away. When the shipped caller resolves
  the binary itself with no injectable keyword (`detect_beats(segment)`, not
  `detect_beats(segment, binary=...)`), write the fake as a script named for
  the real binary in a fresh tempdir and prepend it to PATH
  (`mock.patch.dict(os.environ, {"PATH": d + os.pathsep + os.environ["PATH"]})`)
  -- monkeypatching the function bypasses the shipped code path the test exists
  to exercise. Parse each stdout line WHOLE, never `stdout.split()`: a summary
  line like `bpm: 120` yields a spurious `120` beat under whitespace splitting,
  so iterate `stdout.splitlines()` and drop non-float/non-finite tokens. That
  keeps the argv, the stdout
  parsing and the nonzero-exit handling under test regardless of install state
  -- the real binary's own algorithm is upstream's contract, not ours. Keep
  'binary absent' a loud RuntimeError separate from 'binary ran and found
  nothing', which routes through the feature's no-signal path: a silent pass
  on a broken opt-in hides a broken install. Make that separation a TYPE, not
  only a message: a subclass (AubioMissing(RuntimeError)) lets the caller route
  just the absence through the feature's no-signal policy -- warn keeps the
  sample and names the package, skip returns silently, block refuses -- while a
  binary that ran and failed stays a real error. It becomes load-bearing the
  moment the feature ships ON by default: every machine without the binary then
  fails every build, and the user sees a build failure instead of the feature's
  own policy. Prove the degrade on the DELIVERED sample under a throwaway PATH
  directory of symlinks to every real tool except the one, so shutil.which
  genuinely returns None while ffmpeg and the rest still resolve; a stub of the
  resolver proves nothing. install.sh REPORTS an optional dependency, it never
  installs one: the path when found, a warning plus the install command on
  stderr when not. Pin the docs to the installer -- a test reads README and
  INSTALL.md and fails when either drops the package name or its install line.
- **Docs layout**: README.md is the user front page and holds `## Settings`
  (pinned by tests/test_settings.py); docs/INSTALL.md is the step-by-step install
  guide; docs/WIDGET.md holds widget controls, site access and long sources;
  docs/DEVELOPMENT.md holds the send pipeline, slot order, bridge API and the
  test-module inventory. `test_install_deps.py` pins README.md and INSTALL.md.
- **Never render an ffmpeg time argument with `str(float)`.** `str(5e-05)` is
  `"5e-05"` and ffmpeg refuses scientific notation as a time value (measured:
  exit 234, "Invalid duration specification"), so any seek or pad bound inside
  `(0, 1e-4)` -- a first beat a hair above a small pad -- ships as a crash.
  Format fixed-decimal: `f"{start:.6f}"`. A subprocess helper must also raise
  this repo's exception class rather than propagate `CalledProcessError`: drop
  `check=True`, inspect `returncode`, and
  `raise RuntimeError(f"<tool> failed: {stderr.decode(errors='replace').strip()}")`,
  because the CLI's handler is `except (ValueError, RuntimeError)` and anything
  else reaches the user as a raw traceback. Pin `-ar`/`-ac`/`-acodec` explicitly
  on a re-slice too, so the header is written from wb.SAMPLE_RATE/wb.CHANNELS
  rather than from whatever ffmpeg inferred. A test that only feeds
  well-behaved values (start 0.0, a binary that exists) stays green on all three
  defects; write the near-zero bound and the failing-binary case first.
- Cut vs retime. extract_segment is the plain slice (never speeded);
  retime_segment re-records it and enforces the deck ceiling at every speed.
  The  ceiling is on STORED length = range / speed, not on the picked range.
- **The job's `seconds` is the SHIPPED length, not the picked range.** When
  `slice_to_beat` is on, `_apply_beat_slice` re-cuts the finished segment to
  its own beat bounds AFTER the retime and final filters, so a verbatim
  delivery of the picked range can come back far shorter than end-start —
  measured 5 s picked landing as 1.57 s on a jazz/uneven source under
  `slice_boundary: hard` + `slice_pad_ms: 5`. A `result.warning` of null plus a
  shortened file is PROOF the slice RAN (the warn/skip policy would otherwise
  have set a non-null warning); the aggressive shrink is the feature working,
  not a truncation bug. Before reporting a bug, confirm the shipped WAV's real
  duration with ffprobe (never trust the field on its own), and check the three
  slice levers — `slice_to_beat`, `slice_boundary`, `slice_pad_ms` — plus that
  aubio is present system-wide rather than only in the agent venv: the bridge's
  service PATH uses `/usr/bin/python3`, which can see `/usr/lib/python3/dist-packages/aubio`
  while the agent shell cannot.
- Loading a tools/*.py module from a standalone probe or script: register it
  in sys.modules[name] before exec_module. A module-level @dataclass otherwise
  dies with AttributeError: 'NoneType' object has no attribute '__dict__',
  because dataclasses resolves the class's __module__ through sys.modules.
  Anything that re-imports the module by name hits the same wall. When the
  probe runs in a long-lived kernel, re-load the module (or start the kernel
  fresh) after editing it: the cached copy silently runs the old code and the
  failure blames the wrong line -- `cut_filters() got an unexpected keyword
  argument 't0'` against a file that already accepts it means stale code, not
  a bad edit.
- **A test that reaches the card-write path can write to the user's real
  card.** write_card_config() asks bridge.visible_card(), which reads
  /proc/mounts and returns the first removable filesystem holding an `SK/`
  directory, and nothing stubs it: the settings pin in tests/__init__.py covers
  SPOTTYTUBE_SETTINGS only, so a save test run while the deck is mounted
  overwrites SK/config.txt on the real card. Monkeypatch
  `bridge.visible_card = lambda: root` against a tempfile.TemporaryDirectory in
  which you created `SK/`, and assert on the reply's card_config block
  (written / warning / error) rather than on a file left behind on disk.
- Choose a changed value in a card-write test with _cross_check in mind.
  validate() rejects the whole body when mid_ch_a == mid_ch_b ("must differ"),
  so a test that moves ch_a onto ch_b's stored value fails for validation
  instead of for the rule under test. Read the stored settings first and pick a
  value the cross-check accepts, then confirm the failing run of the test you
  meant to fail is the one that failed.
- A host-side format check is not the firmware's opinion. check_uploadable()
  only compares the header against DEVICE_FORMAT; test any new file shape on
  the unit before trusting it. See references/spotykach-usb.md for the
  non-destructive probe recipe.
- A green suite is not evidence that a guard exists. The widget's own functions
  are tested in the node harness (tests/test_widget_wiring.mjs, plain
  `node --test`; there is no jsdom and no package.json), and an assertion that
  merely greps the source for a token passes with the feature deleted. To test
  shipped widget code, extract the function text with a helper that asserts it
  matched (`assert.ok(src)`), execute it through `new Function` with
  plain-object stubs, and assert on behaviour -- and assert a marker
  `indexOf(...) !== -1` before slicing around it, or the slice is empty and the
  assertion vacuous. The extractor matches `function name(...)` and DROPS a
  leading `async`, so executing an extracted async body through `new Function`
  dies with `SyntaxError: await is only valid in async functions` -- re-prepend
  `"async "` to the extracted text before building the Function, then re-run to
  reach the real failure. Then delete the feature and watch the named test fail: one
  that stays green was decoration. (why: a guard that cannot fail certifies
  nothing, and removing a one-line reset or a keydown listener leaves no other
  test to notice.) Two traps in that harness. The extraction helper stops at the
  first line that is exactly two spaces then `}`, so it reaches the function's
  own closing brace only because inner blocks indent deeper: reformat such a
  function, or close a nested block at two-space indentation, and it returns a
  truncated body with no error -- assert the extracted text contains the
  function's LAST statement, not merely that it is non-empty. And a token
  assertion cannot pin a comparison: `assert.match(src, /[.]disabled\s*=/)` plus
  `assert.match(src, /"arnndn"/)` both pass with `!==` swapped for `===`, so pin
  the direction by executing the function with stubs and asserting BOTH states,
  then mutation-test by inverting the operator. Pinning that a statement is NOT
  swallowed by a conditional wrap needs the same care: assert the absence with a
  BOUNDED window --
  `assert.doesNotMatch(src, /if \(!ui\.busy\) \{[\s\S]{0,60}?closeSettings\(\)/)`
  -- because an unbounded `[\s\S]*?` matches a later unrelated call in the same
  function and fails on correct code. Prove it against BOTH fold shapes, a
  one-line `{ closeSettings(); ... }` and a multi-line block: the forward-slash
  form that catches one can miss the other, and the mutant that folds the close
  into the guard it should escape otherwise stays green.
- Mutation-proof a test before trusting it, in a scratch clone and never in the
  tree. Recipe: `git clone` the repo under
  ~/.hermes/cache/scratch/<name>/repo at the candidate commit; inject the
  mutation with the patch tool (never sed/echo); run just that module with the
  absolute interpreter, `/usr/bin/python3 -m unittest tests.<module> -v`;
  require that exact test -- not an incidental error -- to be the one that
  fails; restore with `git checkout -- <files>`, confirm `git status
  --porcelain` is empty, then finish with the full suite green (python
  `discover -s tests -t .` plus the node .mjs tests). Read the expected counts
  from the README, which is kept in sync -- do not trust a number quoted here,
  it goes stale the moment a test is added. Two rules make the experiment honest.
  (a) Prove the mutation is legal before trusting the failure:
  `/usr/bin/python3 -m py_compile` the mutated file, because an injected import
  placed before `from __future__ import annotations` is a file that was already
  broken, and catching it proves nothing about the fence.
  (b) Put an injected third-party import where a real one would live -- in the
  normal import block, or at the end of the file -- so the catch is a policy
  refusal of working code rather than a syntax accident. (c) A brief's mutation
  instruction can name a code shape the shipped code does not have -- an
  `if (a && b)` guard where the code shipped a ternary (`cond ? x : ""`).
  Translate the mutation to the shipped shape (delete the branch's value) and
  say so; forcing the named shape tests code that is not there. Do not tidy the clone
  with a `find ... -exec rm -rf`: the terminal lifecycle guard blocks recursive
  deletes. `git checkout --` is the restore, and __pycache__ in a scratch clone
  never dirties `git status`. (why: a fence is worth exactly what its RED run
  shows, and the controller owns that proof -- the implementer's report and a
  reviewer's re-run of the same green suite both stop short of it.)

## The runtime server is not your shell: check both

The bridge runs as the user unit `spottytube-bridge.service`
(ExecStart=%h/.local/bin/spottytube-bridge, a symlink to
bridge/spottytube_bridge.py, shebang `#!/usr/bin/env python3`) under the PATH
systemd hands a user service, which contains no Hermes directory and runs no
shell rc. Verified from the live process (`readlink -f /proc/$MainPID/exe`):

- **python3 in that PATH is /usr/bin/python3.14 (3.14.4)**; in an agent shell
  `python3` is a Hermes install venv (3.14.9). Both run today's suite green
  because tools/ is stdlib-only, and that is now enforced rather than assumed:
  tests/test_stdlib_only.py AST-scans every .py under tools/ and bridge/ and
  fails on any import root outside sys.stdlib_module_names or the stem of a
  file the scan itself walked (`tools/` has no __init__.py, so the first-party
  modules import each other by bare stem -- that allowance is load-bearing, not
  a loophole: a naive scanner calls audio_chain a third-party module). It also
  fails on a missing or empty scan directory and on a stray package.json,
  node_modules/, or a *.mjs mentioning jsdom. It is a fence, not a sandbox: it
  sees static imports only, so a runtime importlib.import_module or __import__
  walks past it. When a result must represent the server, run
  `/usr/bin/python3 -m unittest discover -s tests -t .` and name the
  interpreter version in the report.
- **A binary missing from the service PATH fails only at spawn time, and only
  from the bridge.** That was ffmpeg here: `wav_builder.ffmpeg()` is
  `shutil.which("ffmpeg") or "ffmpeg"`, so with no /usr/bin/ffmpeg the service
  got the bare name and every spawn would raise FileNotFoundError -- extension
  cuts fail while the identical command works in a shell. Fixed on this box by
  installing a system ffmpeg (`sudo apt-get install -y ffmpeg` ->
  /usr/bin/ffmpeg 8.0.1-3ubuntu2), which is on the service PATH by
  construction; re-check with the probe below and require an absolute path.
  Where apt is not an option, resolve through an absolute-candidate list the
  way sample_tool.node_binary() already does -- but note its Hermes candidate
  (~/.hermes/node/bin/node) means the service still depends on a Hermes path
  for node, since node is not on the service PATH either.

To see the server's own view of the world:

    pid=$(systemctl --user show -p MainPID --value spottytube-bridge.service)
    readlink -f /proc/$pid/exe
    tr '\0' '\n' < /proc/$pid/environ | grep -E '^(PATH|HOME)='
    systemctl --user show-environment | grep '^PATH='

## Is the bridge healthy, and is the deck stuck?

"Check the bridge logs for errors" and "the deck is stuck in write mode" are the
same recurring request. The job's own verdict is on the job, never in the
journal.

    curl -s http://127.0.0.1:8765/health     # ok, version, tool_present, pending_jobs
    curl -s http://127.0.0.1:8765/status     # usb.detail, card.present, transport
    curl -s http://127.0.0.1:8765/jobs/<id>  # status, exit_code, result block
    journalctl --user -u spottytube-bridge -p warning --since "<midnight>" --no-pager

- Clean looks like `-- No entries --` at `-p warning` plus an empty error grep
  (`... --no-pager | grep -ciE "error|traceback|fail|timeout|refus|exception"`).
  Do not judge from a raw tail: it is nearly all `GET /status 200` lines.
- Tally codes rather than reading lines:
  `journalctl ... | grep -oE 'HTTP/1.1" [0-9]{3}' | sort | uniq -c`.
- A 404 on `GET /jobs` is not a fault and not a missing feature. The bridge
  routes are /health, /status, /card, /settings, /restart and /sample; there is
  no /jobs LIST route, and the widget never calls it (it talks over the extension
  message channel with types settings, settingsSave, restart, health, status and
  sample). Attribute a stray request to your own probing before reporting it as
  a bug.
- A job that finished cleanly is proved by its own record: status done,
  exit_code 0, installed true, plus the result block's tape, slot and shifted.
- For idle vs transfer state, and where a job's wall time actually goes, see
  references/spotykach-usb.md

## Verify ffmpeg support before designing around a filter

The pipeline runs on whatever ffmpeg the tool resolves. Confirm the filter and
its exact option names first:

    ffmpeg -hide_banner -h filter=<name>

Facts that cost time:
- soxr is not a filter -- it is aresample's resampler=soxr. Dither is
  aresample=dither_method=<rectangular|triangular|triangular_hp|...>.
- arnndn needs a model file and has no built-in default; refuse clearly when
  none is configured instead of failing inside ffmpeg.
- alimiter is a sample-peak limiter, not true-peak; leave margin on the ceiling
  and say so in the help text.
- loudnorm has companions of I (TP, LRA) and a single-pass mode that the tool
  may hardcode; exposing them means all three plus dynamic (single-pass) vs
  linear (two-pass, which needs a measured first pass).
- **Existence is not effectiveness.** A term that parses can still be a silent
  no-op, and a term that looks inert can be doing the work: `dither_method`
  changes not one byte of this pipeline's float output, while a rate-less
  `aresample=resampler=soxr` really does resample, because the output's `-ar`
  makes the graph's aresample perform the conversion. Before a brief exposes a
  filter option, measure a raw-PCM differential with the term on and off -- the
  ffmpeg skill's `scripts/probe-filter-effect.sh` does that and exits non-zero
  when a variant came back byte-identical.
- **Build audio fixtures yourself, and print the peak you measured.** lavfi's
  `sine` source is amplitude 1/8, and a mono->stereo upmix costs another 3 dB
  (measured: `aevalsrc=0.5` DC lands at 0.353553), so a "hot" lavfi fixture
  peaks around 0.088 and never crosses a limiter ceiling -- a limiter test
  built on it is green while testing nothing. Generate the source in Python
  (a 44.1 kHz stereo float WAV at a known amplitude) or assert the measured
  source peak exceeds the ceiling before asserting the limited peak sits at it.
  Same rule for a noise fixture: compare an RMS you measured on both sides.

See references/ffmpeg-chain.md for the pass structure, the verified flag syntax
and the measured facts on what each term really does, and
references/spotykach-usb.md for the deck's transfer protocol, its status codes
and the non-destructive acceptance probe.

## Constraints that must not break

- 42 s stored ceiling: MAX_LOOP_SECONDS = 42; refuse a range/speed that will
  not fit, never truncate. RAW_CUT_CEILING = 84 (42 at the 2x max speed).
- Tape chain B G P R T Y, six slots each. Placement modes: bump (take slot 1,
  shift the chain, archive what falls off the end) vs append (first free slot).
  The two differ by orders of magnitude in cost: a bump moves every file it
  shifts, one at a time, at roughly 24 s each over USB, while append touches a
  single slot. Expect a bump job's wall time to scale with how full the tape is.
- Output is always plain 48 kHz float WAV; the firmware does not read an
  EXTENSIBLE header, so every write re-headers with wb.convert.
- Settings apply live: the tool reads the file per build, the widget reads
  chrome.storage.local. No restart for any of them.

## Working conventions

- Design docs first for multi-step work: docs/superpowers/specs/
  YYYY-MM-DD-<topic>-design.md, committed before implementation. Then implement
  one phase at a time, each phase TDD and committed on its own.
- A multi-step change also gets an implementation plan at
  docs/superpowers/plans/YYYY-MM-DD-<feature>.md (superpowers:writing-plans),
  and running it leaves per-task briefs, reports and reviews under
  .superpowers/sdd/<feature>/. Write the plan against this repo's real shapes --
  the module that owns the value, the real runner, the fixture that proves it --
  because a plan that schedules generic TDD steps produces tests the repo's
  discovery never collects and defaults nothing asserts.
- New vendored data files (model blobs, fixtures) follow the wav_builder rule,
  not a download: land them under tools/, add the install.sh line that ships
  them, and pin a sha256 in the same change. Verify by installing to a scratch
  prefix and checking the file arrived, since nothing in the repo fetches or
  hashes it for you. A bundled asset also needs the install guard that fails
  when it is absent (print the asset directory and the missing path, `exit
  1`) rather than only announcing success, and a `.gitattributes` line in the
  same change (`tools/rnnoise_models/*.rnnn binary`): a model blob carries no
  NUL byte early on, so git calls it text and an EOL-converting checkout
  rewrites the payload. Verify what the commit recorded, not the working
  tree: `git cat-file blob <sha>:<path> | sha256sum` against the pin.
- TDD with real files. Tests decode the produced WAVs and run real ffmpeg;
  never mock ffmpeg. Run the suite (python3 -m unittest discover -s tests -t .
  for all of it, or a single module, plus the node .mjs tests) individually and
  together -- a module that passes alone and fails in the suite usually means
  import-order or environment leakage, not a real break.
- A plan step that lands implementation before the test that covers it (a schema
  change scheduled ahead of its own test) cannot go RED by running it as
  written. Hide the production change, not the test: `git stash push --
  <production file>`, run just the target module to watch it fail for the real
  reason, `git stash pop`, then run it green. A test you never saw fail proves
  nothing; record the stash as a ruling.
- tools/ is flat, with no __init__.py, and test modules reach it two ways --
  both are in use: test_settings.py inserts tools/ on sys.path and imports the
  module bare (`import settings as st`), while test_sample_tool.py loads by path
  with importlib spec_from_file_location. Match the module you are extending;
  a bare `import audio_chain as ac` in a new test file only resolves if tools/
  is already on sys.path. A new tools/ module imported by another tools/ module
  the same bare way needs no change to the stdlib fence --
  tests/test_stdlib_only.py derives the first-party stems from the files it
  walks -- and every importer of settings (bridge, sample_tool, the test
  modules) already puts tools/ on sys.path before importing it.
- New test modules must be unittest.TestCase classes. The runner here is
  `python3 -m unittest discover -s tests -t .`, not pytest, and discovery
  collects TestCase subclasses only: a tests/test_*.py of bare `def test_...`
  functions -- the shape a plan or spec drafted elsewhere tends to hand you --
  is collected by nothing, so the suite stays green at its old count while the
  task's tests never run. Convert the plan's snippet style to the repo's, and
  check that the full-suite count rose by the number of tests you added.
- Report a pipeline diagnosis as root cause first, then the exact file paths and the measured
  evidence (nonzero-sample counts, dBFS, sample counts, PTS values). The user reads for the
  cause, the paths and the fix -- no tables of the search, and dead ends compressed to a line.
- Keep README and each field's help string in sync with the code -- the help
  string is the user-facing documentation of every setting.
- A small, well-scoped change (one field's default, one branch's fallback) is
  done directly in this repo, not delegated to a subagent: write the failing
  test first, patch, run that module alone and then the full suite, then report
  the file paths. The user asks for delegation explicitly when they want it.
- After editing extension/content.js, the user must reload the unpacked
  extension (the reload control on the browser's extensions page) and then
  reload the tab. A content script is injected from the copy in memory, so a
  tree edit is invisible until both reloads happen. Say so in the handoff: the
  user is often testing in the browser at the same moment and will otherwise be
  judging the old code.
- When you change a test count or add a suite, recount the README from real
  runner output in the same change. Per-file numbers come from running modules
  one at a time, named with DOTS (`python3 -m unittest tests.test_settings`
  prints `Ran N tests`; `node --test tests/<file>.mjs` prints `# tests N`), and
  the per-file bullets must sum to the documented total. Two ways a count loop
  lies to you: `-t .` is rejected alongside a module name (`unrecognized
  arguments: -t`), and naming a FILE (`python3 -m unittest tests/test_x.py`)
  reports `Ran 1 test` for every file -- a believable number, no error, so the
  loop looks like it measured when it did not. Iterate dotted names, then
  cross-check the sum against the `Ran N tests` line `discover -s tests -t .`
  prints for itself before writing either number into the README. The settings bullets themselves are
  generated from the schema, never retyped -- see "The README's `## Settings`
  section is tested, not decorative" above.
