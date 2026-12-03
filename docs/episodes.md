# New-episode input and review

Run `podcast-video-kit --config private/episode.json`. The config requires `script` (Word DOCX), `narration` (local WAV), `portrait_a`, `portrait_b`, `output` (a new directory), and exactly one of `words_json` or `whisper_model`. The renderer does not use the legacy timeline or storyboard assets. See the [README](../README.md#install-and-run) for a complete example.

## Settings and migration

Optional top-level keys: `section` (exact heading; defaults to `7. 팟캐스트 대본`), `language` (Whisper language code; defaults to autodetect), `font` (local font; otherwise `PVK_FONT` or macOS Apple SD Gothic Neo), `preview` (seconds, greater than 0 and at most 900), `preview_start` (seconds, requires `preview`), `plan_only` (boolean, incompatible with `preview` when true), `timing_mode` (`repair`, the default, or `strict`), and the presentation keys below. Omitting `preview` and `plan_only` renders the full recording.

Relative paths, including `output`, start at the config file's directory. Absolute paths and `~/` also work; shell variables inside JSON are not expanded. Keep custom config names such as `preview.json` in an ignored `private/` directory or outside the checkout. Git ignores `episode.json` by basename, but ignore rules do not protect files already tracked. Keep inputs and outputs under private or ignored directories as well.

Old episode flags are no longer accepted. Copy their names into JSON using underscores for hyphens, e.g. `--portrait-a A.png` → `"portrait_a": "A.png"`, `--preview 30` → `"preview": 30`, and `--plan-only` → `"plan_only": true`. Drop `--repair-zero-duration`: repair is already the default; use `"timing_mode": "strict"` to disable estimates. Recheck old relative paths against the JSON's directory.

## Local Whisper and previews

For `words_json`, use a word-timestamp cache from the same WAV. To transcribe instead, replace that key with `"whisper_model": "~/.cache/whisper/small.pt"` and optionally add `"language": "ko"`. The episode command uses the local Whisper CLI and an existing trusted `.pt` file; it does not download a model. For one-time setup on macOS, install Whisper and prepare the checkpoint with one second of generated silence. On Linux, install the Whisper CLI first and start at `sample_dir`:

```bash
brew install openai-whisper
sample_dir=$(mktemp -d)
ffmpeg -v error -f lavfi -i anullsrc=r=16000:cl=mono -t 1 "$sample_dir/sample.wav"
whisper "$sample_dir/sample.wav" --model small --model_dir "$HOME/.cache/whisper" \
  --device cpu --fp16 False --language ko --output_dir "$sample_dir" --output_format txt
```

- A preview transcribes the full WAV when using `whisper_model`, but encodes only the selected excerpt. `preview_start` must be inside the WAV and is snapped to the frame grid. For the full render, remove both preview keys and use a fresh `output`. Replace `whisper_model` with `words_json` pointing to the preview run's cache to avoid retranscribing. The full video is `episode.mp4`; preview is `preview.mp4`.
- Use `"plan_only": true` without preview keys to generate the plan and SRT without decoding portraits. The portrait files must still exist. Each run requires a new output directory. Plan and subtitle times always refer to the full recording.
- `verification.json` reports decode, dimensions, frame count, audio duration and AAC identity. Full rendering encodes the WAV to AAC once and copies that track into the MP4 without cutting or retiming the recording. Check playback and captions yourself.

## Script, alignment, and timing

Inside the selected section, use a paragraph for each `A:` / `B:` turn. The parser keeps consecutive turns by one speaker. It stops at the next sequential typed section number or a heading at the same or higher Word outline level. It also recognizes conventional top-level automatic decimal labels such as `7. Script` or `7) Script` when the paragraphs share a Word list with an explicit start value and a known level. In such a list, the next top-level numbered paragraph without an A/B label ends the section. A unique bare heading such as `Script` also selects it.

Numbered dialogue and nested list notes can stay in the section. Word paragraphs with an explicit top-level bullet format stay in the section as notes or labeled dialogue unless their outline level ends the section. For style-inherited numbering, exactly one effective list level must link to the paragraph style or one of its parent styles. When automatic numbering makes the heading or boundary ambiguous, the CLI identifies the paragraph. Use typed numbers or consistent Word outline headings for section boundaries in those documents. Paragraphs without a speaker label appear in `plan.json` with their positions. If an unlabeled continuation creates a poor match, add the intended voice label in a private copy of the script, then inspect a new plan.

The aligner matches normalized character runs against timestamped words. The script limit of 30,000 normalized characters is checked before transcription. The same limit applies to ASR word text after transcription. If a segment supplies text, its timed words must account for that text after case, punctuation, and spacing normalization. Caches that omit segment text are supported. The aligner reports per-turn coverage and lists turns below 60%. The episode must reach 50% overall script coverage. A turn with no matched characters remains untimed. In shots or script-caption mode, turn times follow the first and last spoken sentences. A preview range that contains only omitted turns has no recording window.

Set `caption_text` to `"script"` or `"asr"`. Shots default to the reviewed script. A config without shots defaults to the original ASR captions and grouping. Both modes record sentences in `plan.json` with 1-based turn and sentence indices. A period, question mark, or exclamation mark ends a sentence before whitespace or the end of a turn. An internal period in an identifier stays in the sentence. Coverage is the fraction of normalized sentence characters matched by the aligner. The 0.25 cutoff sits between the incidental matches in omitted sentences and the substantially higher coverage of spoken code-heavy sentences. Below it the sentence is marked unspoken, has null times, appears in `unspoken_sentences`, and is marked inline in `turns.txt`. A phrase anchor inside it reports `anchor_in_unspoken_sentence`.

Script captions keep the punctuation, spelling, and code from spoken sentences. Each display word uses the first and last of its matched character times. Consecutive unmatched words divide the time between their neighbours equally. At a sentence edge the planner uses adjacent unassigned ASR time for a missing prefix or suffix, stopping at a pause, sentence boundary, another match, or the number of missing characters. With no such time, the unmatched words and their adjacent timed word divide that word's interval equally, so every word keeps a positive duration; the shared timed word is listed with `"shared": true`. Review the resulting word intervals in `interpolated_words`. A cue that still has no duration is joined to the neighbouring cue of the same speaker; if there is none, planning stops with `caption_zero_duration`. The reviewed script supplies the entire caption within each spoken sentence, including gaps between timed words. Unmatched ASR words outside all spoken sentence intervals appear as unlabeled ad-libs. These decisions use text alignment and can be checked against the recording.

Script captions and shots with ASR captions prefer a complete sentence, then a comma or semicolon, then a word boundary within the length and timing limits. Paired parentheses, brackets and braces keep an expression together across word and pause boundaries. Caption grouping also keeps code runs together. A run spans adjacent whitespace-delimited tokens with a nonempty prefix before the first Hangul character. At least one prefix must contain a code symbol (`:`, `=`, `+`, `-`, `*`, `/`, `<`, `>`, `(`, `)`, `[`, `]`, `{`, `}`, `_` or `.`) or end in a comma followed by another token in the run. An attached Korean particle stays with its token. A word cut inside a bracketed expression or code run longer than the cue limit is recorded on the cue as `forced_break`. A cue under six normalized characters joins an adjacent cue of the same speaker when the combined text fits two lines and the gap is at most 0.6 seconds. The previous cue has priority. A remaining short cue carries a `short_cue_reason` in the plan. A cue can contain two complete short sentences. A long individual identifier stays intact for measured text fitting. The SRT uses the same cues as the video; its times remain absolute in previews.

During the exact time span of a spoken word with no matched characters, the studio keeps the planned shot but leaves the speaker indicators idle. Captions keep their own display timing.

By default, a nonblank word with equal start and end times gets a bounded estimate. Repair uses nearby free time first; each neighboring word can lend up to 40 ms total while retaining at least half its original duration and at least 20 ms. The planner reserves time for later repairs and checks alternative placements against the full-video frame grid when needed. It keeps the WAV and raw cache unchanged. Review warnings and `estimated_word_timings` in `plan.json`; in a `neighbor_boundary` record, `source_end` (when present) is the raw end, and `original_end` is the WAV-clipped end before the repair trim. `"timing_mode": "strict"` rejects zero-duration words without estimating. If a bounded repair is impossible, correct a private copy of the cache and retry.

Each caption cue that overlaps the selected render window must be visible on at least one frame at 24 fps. If a cue falls between frames, the render error gives the cue number and time range. Adjust the word timing or preview bounds and retry. Preview text fitting covers the captions and cards visible in that preview. Review warnings and play back the preview before rendering the full recording.

## Studio camera cuts

No setting is needed. Turns shorter than 6 seconds stay in the two-host wide shot. For turns of at least 6 seconds, the camera holds wide for the first 3 seconds, then holds a single close-up until the turn ends. Brief quiet or unmatched speech within a turn does not trigger a cut. Scripted concept cards retain their own timing, and a preview or recording boundary may truncate a shot. Camera cuts do not change audio, caption timing, or when mouth motion is active.

## Optional mouth motion

Add `mouth_motion` to `episode.json` to animate one or both portraits. These are illustrative coordinates, not values calibrated for your images:

```json
{
  "mouth_motion": {
    "A": [0.49, 0.64, 0.13],
    "B": [0.52, 0.62, 0.12]
  }
}
```

Replace the sample values with measurements from each portrait. Open the original image as displayed after EXIF rotation or mirroring, including any transparent margins. Divide the mouth center's horizontal pixel position by the image width, its vertical position by the image height, and the distance between the lip corners by the image width. Values must be between 0 and 1, and the lip area must fit inside the portrait. Omit a speaker to leave that portrait still, or omit the entire field to keep the default behavior. This field can coexist with `title` and `scenes` in the same file.

For a voice with landmarks alone, the renderer stretches a small region of the original portrait and adds a shaded inner-mouth opening. The current speaker's audio level selects a cached pose; during silence, unmatched speech, and the other speaker's turn, the portrait returns to the original image. This is not phoneme lip sync. Set a short `preview` with both speakers and a pause to check the landmarks before rendering the whole episode. Keep episode-specific calibration private.

For procedural poses, if the dark inner-mouth opening extends past the corners of the lips during speech, keep `x` and `y` fixed and reduce the third value (`width`) for that portrait. Re-render the same excerpt into a fresh output directory and check a close-up while the speaker is talking. Adjust each portrait separately: a mouth viewed at an angle can look narrower than a front-facing mouth.

### Pre-drawn mouth frames

Set `mouth_frames` in the show or directly in the episode. Give each configured voice four portrait paths in order. For example, `"mouth_frames": {"A": ["mouth/A_0.png", "mouth/A_1.png", "mouth/A_2.png", "mouth/A_3.png"]}` uses edited frames for voice A and requires `mouth_motion.A`. Paths resolve relative to the declaring file. Frame 0 is the listening pose during silence, unmatched speech and the other voice’s turn. Increasing speech levels select frames 1 through 3. The renderer caches the poses in each portrait view.

Frames must match the portrait's stored dimensions, pixel mode and EXIF orientation (`mouth_frame_size`). The renderer estimates the smooth RGB difference between each frame and its portrait from pixels around the mouth. It excludes large changes and their neighbours so the opening and lip shading do not bias that estimate. Subtracting the estimate keeps skin colour consistent when poses switch.

By default the compositing ellipse has horizontal and vertical radii of 0.95 and 0.60 lip widths. Its centre sits 0.10 lip widths below the landmark to clear the nose shadow. The inner 85% of each radius is opaque, and the edge feathers into the portrait. Pixels outside the ellipse and the portrait's alpha stay intact.

Each frame has two scores in the ring extending 20% beyond the ellipse, in 8-bit channel units. **Tone** measures the mean absolute colour correction (default limit 14). **Residual** measures remaining differences after correction (default limit 3.2), taking the larger of the premultiplied RGB and alpha mean absolute errors. Exceeding either limit stops the render with `mouth_frame_misaligned`. In shots mode `hosts-check.png` is still written when every frame decodes at the portrait's size, with the exceeded score marked, so the pose can be inspected. A ring of smooth skin can conceal a displaced mouth even at a low residual. Check the lip positions and shading in the storyboard’s `hosts-check.png`. [Show setup and frame preparation](producing-episodes.md#make-and-check-mouth-frames)

The ellipse and both limits were measured on one pair of portraits. Override them per voice with `mouth_frame_fit` when a show's drawing style needs other values, for example `"mouth_frame_fit": {"B": {"radii": [1.1, 0.9], "center_y": 0.2, "max_tone": 18, "max_residual": 4}}`. Every key is optional and the others keep their defaults. `radii` holds the horizontal and vertical radii in lip widths (greater than 0, up to 3). `center_y` moves the centre down from the landmark in lip widths (−1 to 1). `max_tone` and `max_residual` replace the limits (greater than 0, up to 255). An ellipse that covers no whole visible pixel is rejected, whether it is too small for that lip width or lies outside the opaque portrait. A voice with `mouth_frame_fit` needs `mouth_frames`. `hosts-check.png` prints each voice's effective values and names the overrides.

## Optional concept cards

Add these optional keys to the same `episode.json`:

```json
{
  "title": "Illustrated example",
  "scenes": [
    {
      "first_turn": 3,
      "last_turn": 4,
      "title": "Add one to each entry",
      "body": "Input: 1, 3, 5\nOutput: 2, 4, 6"
    }
  ]
}
```

Turn numbers are 1-based. Each range must cover at least two seconds after alignment and must not overlap another range. Legacy scenes display their wording and numbers literally. In shots mode, the CLI executes Python snippets used by traces to compute the displayed output. Preview the densest cards and subtitles at the intended delivery size. Keep generated `words.json`, `plan.json`, media and subtitles under an ignored `runs/` or private directory, and never attach them to public issues or commits.

## Shared show settings

Set `"show": "../show.json"` in the episode to reuse the two portraits and their calibration. A show accepts `portrait_a`, `portrait_b`, `mouth_motion`, `mouth_frames`, `mouth_frame_fit`, `hosts`, `studio_wide`, `font`, `code_font`, `section`, and `language`. Each path resolves relative to the file that declares it. Declare each shared key in only one file. Episode settings such as `script`, `narration`, timing source, and `output` belong in the episode.

In shots mode set `hosts.face.A` and `hosts.face.B` to measured triples `[x, y, radius]` for their respective portraits. Use the original EXIF-oriented image, including its transparent margins. Divide the center x and radius by image width and the center y by image height. The circle must fit inside the image. The file called `portrait_a` always depicts the speaker of voice A, regardless of its historical asset name. Set `hosts.order` to the left-to-right voice IDs (default `["A", "B"]`). The optional `hosts.accent` object accepts a `"#rrggbb"` ring color per voice. Inspect the mouth and face overlays in `hosts-check.png` when calibrating a new show.

Shots mode needs landscape portraits unless `studio_wide` is set. The full-frame hosts view scales the portrait to cover 16:9 and crops around its centre, so a portrait or square image stops with `portrait_not_landscape`. The centre of the face circle and the whole mouth area must lie inside that centred 16:9 area, or the run stops with `host_outside_view`. `hosts-check.png` outlines the area in white on each portrait.

## Material shots

Put `shots` in the episode to select this compositor. Use a separate config for legacy `scenes`. This synthetic fragment assumes its script includes the phrases and input values shown here.

```json
{
  "snippets": { "double": "[n * 2 for n in tiles]" },
  "data": { "tiles": [2, 4, 6] },
  "shots": [
    {
      "from": { "turn": 1 },
      "visual": { "type": "values", "name": "tiles", "data": "tiles" }
    },
    {
      "from": { "turn": 2, "phrase": "double each tile" },
      "visual": { "type": "trace", "snippet": "double", "input": "tiles" },
      "steps": [
        { "at": { "turn": 2, "phrase": "the result" }, "reveal_output": true }
      ]
    }
  ]
}
```

Each shot begins at `from` and runs to the next shot. The last one ends at the end of the turn containing its last anchor. Uncovered time uses the hosts view. A turn-only anchor uses the aligned turn start. A phrase is literal script text. The CLI looks for its first occurrence at or after the previous anchor position in that turn, and takes the first matched normalized character in that occurrence. Equal times are allowed. All steps at a shared time apply together. Earlier actions persist until the shot ends or another step changes that key.

| Visual type | Fields | Cumulative step actions |
| --- | --- | --- |
| `hosts` | none | none |
| `code` | `snippet`, optional `caption` | `highlight` (1-based line numbers), `token` (underline a substring on those lines), `reveal_caption` |
| `code_compare` | `left`, `right`, optional `titles` (two strings) | `mark_diff`, `mark_same` |
| `values` | `name` (label), `data` (data key) | none |
| `trace` | `snippet`, `input` (data key) | `reveal_output`, `swap_snippet`, `display`, `display_note` |
| `chain` | `data` (nonempty list), optional `input` (list) and `snippet` (header in any language) | `show` (visible prefix length, initially 0), `mark` (distinct 1-based input positions, `[]` clears) |

Use booleans for reveal and comparison actions. Comparison pairs lines by position. In each panel it replaces the first simple assignment's target wherever that identifier appears as a whole word, then compares the resulting lines literally. Code panels display source text in any language. A trace evaluates its snippet once per run, including snippets selected by a swap. Values cards display the referenced JSON data directly.

A chain holds its header and boxes in fixed positions as steps reveal or hide values. Each row fits up to six boxes. The newest visible value and the marked inputs are highlighted, with arrows from those inputs to that value. Labels use Python `repr`. The header is display-only.

The CLI checks **every chain value**, including hidden ones, against the spoken text from the opening turn through the highest turn in the shot’s anchors, inclusive. It removes sentences marked unspoken and applies Unicode NFKC normalization. A number must match its Python `repr` exactly as a complete digit sequence with an optional decimal fraction. For example, `2` and `2.0` are distinct. Tokens immediately after an ASCII letter, digit or underscore are skipped. A following letter or Korean particle is fine. An adjacent `-` or `−` gives a negative token unless a digit, ASCII letter, underscore, `)` or `]` immediately precedes the sign. Thus `(-3)` contains negative three and `5-3` contains positive three. Thousands separators and number words are not interpreted. Strings must contain text after normalization and match a substring after case folding and removal of spacing and punctuation. One occurrence supports repeated values. Each chain adds a `script_values` entry to `plan.json` with its shot number, data key, inclusive turn range, values and missing values. A missing value raises `not_in_script` and blocks the run.

A config file’s trace snippets are Python code that runs on the local machine with your permissions. Run only configs you wrote or reviewed. The CLI starts a separate `python -I -S` worker with the standard library and normal builtins. Names from JSON `data` take precedence over builtins of the same name. Finish each snippet with an expression returning a finite number, string, or flat list of those values. A two-second timeout, CPU limit, Linux memory limit, 1 MB result limit and socket audit hook guard against accidental or runaway code. A hostile config can still access your files.

Author the snippets and input data from the lesson. Select phrases that actually introduce each visual. The operator checks that all labels, examples, code and input values belong to the script. The CLI checks references, resolves the anchors, and computes output values. A list result that is an ordered subsequence of the input list displays as a filter, with retained boxes marked and dropped boxes crossed out. Duplicate values consume their first remaining matching input. An identical result keeps all boxes. Other results use arrows. Raw labels use Python `repr`. Set a numeric format such as `".1f"` (also accepts `"{:.1f}"`) and a `display_note` to disclose rounding. The card draws the note whenever a revealed label differs from its raw representation.

With `studio_wide`, the hosts view cover-fits the image and material uses its darkened, blurred version. Without a studio image, the hosts view cover-fits the current speaker’s portrait to the full frame and uses a wider caption box. It holds the last speaking host through silence and ad-libs. Before the first voice, it shows the first host in `hosts.order`. The material background uses a fixed, blurred, darkened cover of that first portrait. Material views place the active host's ring and the dimmed second portrait below the paper card. Host/material cuts crossfade over the last quarter-second of the outgoing state, shortened for a briefer state. Material-to-material changes cut on the anchor. Set `code_font` to a local monospace font covering your code's language when needed. Shots group captions at 38 characters and measure each cue for two lines down to 19 px. Each material block is vertically centered using its drawn bounds. Both card fit and actual ink under the host rings are checked at that final position in the chosen window.

Chapter, question, definition, bullet and table cards use measured text. Bullet reveals keep each item in place. See the [operator guide](producing-episodes.md) for complete shot and step examples.

## Planning, storyboards and turn previews

1. Start with `plan_only: true` and a fresh output directory. Every aligned run writes `turns.txt` with a tab-separated 1-based turn number, speaker, absolute start and end seconds, and text. Read it to choose phrases. In shots mode, `plan.json` includes the resolved anchors in seconds and the raw `snippet_outputs`. The plan also records alignment warnings and estimated timings. Image-dependent checks run in storyboard or video mode.
2. For a storyboard remove `plan_only`, set `storyboard: true` and optionally add `"preview_turns": [2, 4]` to select inclusive turn numbers. Pick a fresh output. Run the same episode command. Inspect `storyboard.png`, the full-size `state-*.png` frames, and `hosts-check.png`. Tiles identify the source shot, applied step, turn and anchor time. Step zero is the opening visual. Shot zero denotes uncovered hosts time. A state already active at the window start is sampled there. The compositor samples the actual caption and active speaker, with the mouth at rest. A storyboard uses the timing source and produces no audio or video encode.
3. For a turn preview, remove `storyboard`, keep `preview_turns`, and choose another fresh output. The excerpt begins at the first aligned turn's start and ends at the last aligned turn's end. Its first video frame samples the exact start. Inspect `preview.mp4` and `verification.json`. Seconds-based previews still use `preview` and optional `preview_start` on the recording's frame grid. These keys conflict with `preview_turns` and `storyboard`. Remove preview and storyboard keys for a full render.
4. On failure, read the location printed on stderr. `problems.json` is a JSON array. Each entry has a stable `code` and one-line `message`, with `shot`, `step`, `turn`, `phrase`, absolute `time` and pixel `bbox` when applicable. Inspect all entries, correct the config or its private inputs, select a fresh output directory, and retry. When a run cannot claim its output or a legacy config fails before a run starts, diagnostics go in a fresh `episode-problems-*` directory beside the manifest.
