# Producing an episode from a shot list

Work in the checkout with the environment from the README activated. Keep the source recording, script, portraits, manifests and all output in private storage. Every invocation below needs a **fresh output directory**, including a retry after a failed run. Paths in each manifest resolve relative to that file.

## Set up the show once

Look at the two EXIF-oriented portraits and the episode's voice descriptions. Assign the portrait depicting voice A to `portrait_a` and the one depicting voice B to `portrait_b`. Historical filenames can carry the opposite visual letters. A filename alone cannot establish the speaker. Set `hosts.order` to the voice IDs in left-to-right screen order.

Use landscape portraits, as close to 16:9 as you can. The hosts view fills the frame with the current speaker's portrait, scaled to cover 16:9 and cropped around its centre. A portrait or square image stops with `portrait_not_landscape`. The centre of the face circle and the whole mouth area must lie inside that centred 16:9 area, or the run stops with `host_outside_view`. Neither check applies when the show sets `studio_wide`, because that image replaces the full-frame portrait.

Measure the original images including transparent margins. For `hosts.face`, divide the face center's x and the desired circle radius by image width and its y by image height. The full circle must fit. For `mouth_motion`, divide mouth center x and lip-corner distance by width and mouth center y by height. Omit mouth motion for a still portrait. These synthetic measurements illustrate the format.

```json
{
  "portrait_a": "navy.png",
  "portrait_b": "green.png",
  "hosts": {
    "order": ["B", "A"],
    "face": {"A": [0.5, 0.42, 0.22], "B": [0.48, 0.44, 0.23]}
  },
  "mouth_motion": {"A": [0.5, 0.53, 0.10], "B": [0.48, 0.55, 0.11]},
  "mouth_frames": {
    "A": ["mouth/A_0.png", "mouth/A_1.png", "mouth/A_2.png", "mouth/A_3.png"],
    "B": ["mouth/B_0.png", "mouth/B_1.png", "mouth/B_2.png", "mouth/B_3.png"]
  },
  "mouth_frame_fit": {"B": {"radii": [1.0, 0.8]}}
}
```

Save this as `private/show.json` with your own measurements. Confirm the voice labels, face circles, lip boxes and resulting crops by eye in `hosts-check.png` from the first storyboard. The white outline on each portrait is the 16:9 area the hosts view shows. Correct shared measurements in the show and repeat in a new output directory. An episode may also inherit `font`, `code_font`, `hosts.accent`, `studio_wide`, `section` and `language`. Declare each shared field once.

### Make and check mouth frames

Prepare the four optional poses once per voice and reuse them across episodes. Start **each edit from that voice’s original portrait**. Change only the mouth and nearby skin. Keep the lip width, material, color, head position, lighting and expression consistent. Order the PNGs as closed/rest, slightly open, ordinary speech and wide open. A matching original pose can be saved directly as a PNG. A voice with only landmarks uses procedural poses.

Match the source canvas, pixel mode and EXIF orientation. If the editor needs a square, crop the whole head and headphones, record the pixel bounds, then resize only the edited crop to its original size and paste it back at the same offset. Keep the prompts and source crops private. Save the four paths relative to the manifest that declares them. Each voice with frames also needs its own `mouth_motion` landmark.

Small differences in generated skin colour can flicker as the speaker changes poses. The CLI estimates the colour cast from nearby skin, excluding large changes around the lips. It subtracts that cast and pastes the mouth through a feathered ellipse. By default its radii are 0.95 lip widths horizontally and 0.60 vertically, centred 0.10 lip widths below the landmark.

Run a storyboard and inspect the four labeled crops in `hosts-check.png` at 100%. They show the composited mouth as the full-frame hosts view draws it. With `studio_wide` they come from the source portrait instead, because that view is not used. Under each crop, **tone** is the mean absolute colour correction in the surrounding ring (default limit 14), and **residual** is the remaining ring error (default limit 3.2). Both use a 0–255 scale. Check the mouth corners, lip shading and increasing openness even when both scores pass. A smooth ring can hide a shift. Preview a passage with both voices and a pause to check the surrounding skin as the poses switch.

The ellipse and both limits were measured on one pair of portraits. A show in another drawing style can override them per voice with `mouth_frame_fit`, as voice B does above. Set only what must change: `radii` (`[horizontal, vertical]` in lip widths), `center_y` (lip widths below the landmark), `max_tone` and `max_residual`. Widen the ellipse when an open mouth is cut off at its edge. A pose over a limit stops the run with `mouth_frame_misaligned`, but `hosts-check.png` is still written and marks the failing score with its limit, for example `tone 16.20 > 14`. Raise a limit only after the user has looked at that pose on the sheet and accepted it. Do not raise a limit to get a rejected frame through. The sheet prints each voice's effective ellipse and limits and names every override, so the user sees them when approving the frames.

## Workflow

1. **Get the turn list.** Create `private/run-turns.json` using only the paths the user named for this episode's DOCX, WAV, word-timestamp cache, show file and portraits. Verify that the cache is for that WAV and check the portrait paths in the show file. Supply the section heading and use a prepared local Whisper model if the user selected that timing source. If an input is missing and you find a candidate elsewhere, report its absolute path, size and modification time and wait for confirmation before using it. List the absolute paths of the inputs actually used in every run report. Start with an empty shot list. The libraries below support the synthetic shot examples later in the guide.

   ```json
   {
     "show": "show.json",
     "script": "lesson.docx",
     "section": "Script",
     "narration": "lesson.wav",
     "words_json": "lesson-words.json",
     "output": "runs/turns-01",
     "plan_only": true,
     "snippets": {
       "count": "counts = [len(bin) for bin in bins]\ncounts",
       "first": "heads = [bin[0] for bin in bins]\nheads",
       "third": "[n / 3 for n in sizes]",
       "halve": "[n / 2 for n in sizes]",
       "fold": "from functools import reduce\nreduce(lambda acc, x: acc + x, sizes, 0)"
     },
     "data": {"bins": [[2, 3], [1, 4, 6]], "sizes": [2, 3], "running": [0, 2, 5]},
     "shots": []
   }
   ```

   ```bash
   python3 -m podcast_video_kit --config private/run-turns.json
   ```

2. **Write and plan one chapter at a time.** Read `turns.txt` alongside the script. Choose the opening phrase and progressive reveals for each visual. Put these shots in playback order in `private/run-plan.json`. Keep `plan_only`, change `output`, and run the command below after each chapter. Plans cover the recording. Reserve `preview_turns` for storyboard and video runs.

   ```bash
   python3 -m podcast_video_kit --config private/run-plan.json
   ```

   Inspect resolved seconds, omitted sentences, interpolated words and snippet outputs in `plan.json`. On a nonzero exit, follow the printed path to `problems.json`, fix every entry, choose a fresh output and repeat. A successful run has no problems file. Layout preflight runs when the compositor renders.

3. **Inspect the storyboard.** Copy the planned manifest to `private/run-board.json`, remove `plan_only`, set `storyboard` to true and choose a fresh output. For a chapter set `preview_turns` to its inclusive first and last turn numbers. Omit the range to review the entire episode.

   ```bash
   python3 -m podcast_video_kit --config private/run-board.json
   ```

   Open `storyboard.png`, `hosts-check.png` and any dense full-size `state-*.png`. Read each opening card and reveal in order. Check wording against the script, contrast, layout, host identity and caption placement. Two anchors at the same instant can apply together. Only states with screen time have tiles.

4. **Preview the densest chapter.** Use `private/run-preview.json` with another fresh output. Remove `storyboard` and set `preview_turns` to the chapter's inclusive turn range. Play `preview.mp4`, check the speaker, phrase timing, code reveals and caption changes, and read `verification.json`. The preview extracts only this audio excerpt. SRT and plan timestamps stay absolute.

   ```bash
   python3 -m podcast_video_kit --config private/run-preview.json
   ```

5. **Render the full episode.** After reviewing the authored chapters, save `private/run-full.json` with a fresh output. Remove all plan, storyboard and preview selectors. This renders the complete WAV with hosts wherever no shot applies.

   ```bash
   python3 -m podcast_video_kit --config private/run-full.json
   ```

   Deliver `episode.mp4` with `captions.srt` and the verification result. The CLI verifies decode, frame count, dimensions, rate, audio duration and identity to the locally encoded AAC. Report the windows and stills checked by eye, what you listened to, and what the automated checks covered.

## Division of responsibility

| The CLI (deterministic, tested) | The operating agent (judgment, checked by the CLI) |
|---|---|
| Parse the script, align words, resolve phrase anchors to times | Write `shots`, `snippets`, `data` for each episode |
| Computes trace results and checks typed chain values against the spoken script | Choose which phrase triggers which visual change |
| Lay out cards, code, values, hosts and captions | Measure `hosts.face` and `mouth_motion` once per show |
| Reject unknown keys, bad anchors, overflow, occlusion, unfit captions | Read problems, inspection images and plans, then fix its own config |
| Produce inspection outputs (plan, turn list, storyboard, host check) | Decide when a storyboard or preview is good enough to show the user |
| Encode, preserve audio, verify the output | Keep all screen content grounded in the spoken script |

## Authoring rules

- Run only configs you wrote or reviewed. Trace snippets execute on the local machine with your permissions. Worker limits guard against accidental or runaway code. A hostile config can still access your files.
- Use only the script, narration, word-timestamp cache, show file and portrait paths the user named for the episode. If an input is missing, report the absolute path, file size and modification time of any candidate you found elsewhere. Wait for the user to confirm it before use. Every report must list the absolute paths of the inputs actually used.
- Copy the script’s input data into `data`. Use a values card for inputs and a trace for computed results. Use a chain only for intermediate values the script states. Copy each value exactly as the script writes it and anchor its reveal to the phrase that says it. Omit any intermediate value the script skips.
- Every on-screen claim, label, example and input must come from the script. When the script gives a pattern without data, use a code card with the pattern.
- Declare every display transform with `display` and `display_note`. The CLI adds the note when the formatted output differs from Python's representation.
- Skip sentences marked `[not in recording: …]` in `turns.txt`. Choose Korean words beside code as anchors. In these illustrative examples, ASR transcribes `get_score` as “겟 스코어” and `slot:` as “슬롯 콜론”.
- Read each problem's code and location. Correct the config or verify the source data against the recording. Avoid guessed timings or moving a cut merely to suppress feedback.
- Check chapter content and visual quality yourself. Distinguish playback, listening and still-image inspection from automated checks in the delivery report.

## Shot and step reference

Each example below is a complete entry for the episode's `shots` array using the libraries above. Use the episode's actual spoken phrases. Turn numbers and highlighted line numbers start at one. A shot starts at `from` and holds until the next shot. The last shot ends with the turn containing its last anchor. A missing `phrase` selects the turn start. A repeated phrase selects the first occurrence at or after the preceding anchor in that turn. Anchors move forward or coincide. Steps apply cumulatively, and a later action replaces the previous value for that key.

### Hosts

Show the studio or speaking host. This visual has no fields or actions.

```json
{"from": {"turn": 1}, "visual": {"type": "hosts"}}
```

### Chapter

Center the label, title, rule and subtitle. Use this at a section boundary.

```json
{"from": {"turn": 2}, "visual": {"type": "chapter", "label": "Workshop", "title": "Packing bins", "subtitle": "Count and compare"}}
```

### Question

Set a positive question number and the prompt. Reveal related question numbers when the speaker introduces them.

```json
{
  "from": {"turn": 3},
  "visual": {"type": "question", "number": 2, "text": "How can we describe the contents of a bin?"},
  "steps": [{"at": {"turn": 3, "phrase": "the earlier exercises"}, "related": [1, 4]}]
}
```

### Definition

Supply a term and definition. Reveal a note, then example chips.

```json
{
  "from": {"turn": 4},
  "visual": {"type": "definition", "term": "Size", "text": "The number of objects in a bin."},
  "steps": [
    {"at": {"turn": 4, "phrase": "count every object"}, "note": "Count duplicates"},
    {"at": {"turn": 4, "phrase": "our two bins"}, "examples": ["Tile bin", "Block bin"]}
  ]
}
```

### Code

Select a snippet and optional caption. Highlight lines, underline a token on highlighted lines and reveal the caption. Code panels display source in any language.

```json
{
  "from": {"turn": 5},
  "visual": {"type": "code", "snippet": "count", "caption": "len(bin)"},
  "steps": [
    {"at": {"turn": 5, "phrase": "read the first line"}, "highlight": [1]},
    {"at": {"turn": 5, "phrase": "take the length"}, "token": "len"},
    {"at": {"turn": 5, "phrase": "our operation"}, "reveal_caption": true}
  ]
}
```

### Code comparison

Name the left and right snippets and optionally both panel titles. At each line position the comparison replaces each snippet's own first simple assignment target at identifier boundaries before testing equality.

```json
{
  "from": {"turn": 6},
  "visual": {"type": "code_compare", "left": "count", "right": "first", "titles": ["Size", "First object"]},
  "steps": [
    {"at": {"turn": 6, "phrase": "different operations"}, "mark_diff": true},
    {"at": {"turn": 6, "phrase": "common ending"}, "mark_same": true}
  ]
}
```

### Values

Show the named script input. The label is literal, and the boxes read their contents from the referenced data entry.

```json
{"from": {"turn": 7}, "visual": {"type": "values", "name": "Bin sizes", "data": "sizes"}}
```

### Trace

Use Python for evaluated snippets. Supply a flat displayable input and finish the snippet with an expression. Reveal its computed output, optionally switch snippets and declare any numeric formatting and its explanation together. Both computations use the same bin sizes. An ordered sublist result marks kept and dropped inputs.

```json
{
  "from": {"turn": 8},
  "visual": {"type": "trace", "snippet": "halve", "input": "sizes"},
  "steps": [
    {"at": {"turn": 8, "phrase": "halve the sizes"}, "reveal_output": true},
    {"at": {"turn": 8, "phrase": "divide by three"}, "swap_snippet": "third"},
    {"at": {"turn": 8, "phrase": "round the result"}, "display": ".1f", "display_note": "Rounded to one decimal place"}
  ]
}
```

### Chain

Use a chain to follow spoken values in order. Each row holds up to six boxes. The opening state shows the optional header and inputs. Each `show` sets how many chain boxes to reveal from the left. Each `mark` highlights the listed input boxes and connects them to the newest visible chain box. Use `[]` to clear the marks.

```json
{
  "from": {"turn": 9},
  "visual": {"type": "chain", "data": "running", "input": "sizes", "snippet": "fold"},
  "steps": [
    {"at": {"turn": 9, "phrase": "start at 0"}, "show": 1},
    {"at": {"turn": 9, "phrase": "reach 2"}, "show": 2, "mark": [1]},
    {"at": {"turn": 10, "phrase": "finish at 5"}, "show": 3, "mark": [2]}
  ]
}
```

### Bullets

Provide the title and all items. The opening state reserves their places. Each `show` count reveals the first items up to that count, including zero.

```json
{
  "from": {"turn": 11},
  "visual": {"type": "bullets", "title": "Describe a bin", "items": ["Count the objects", "Inspect the first object"]},
  "steps": [
    {"at": {"turn": 11, "phrase": "first count"}, "show": 1},
    {"at": {"turn": 11, "phrase": "then inspect"}, "show": 2}
  ]
}
```

### Table

Supply column headings and a string cell per column in every row. Use a table for comparisons present in the script. Send computed results through a trace.

```json
{
  "from": {"turn": 12},
  "visual": {"type": "table", "columns": ["Operation", "Question"], "rows": [["Count", "How many objects?"], ["Inspect", "Which object comes first?"]]}
}
```

## Diagnosing a run

Use `shot`, `step` (zero means opening state), `turn`, `phrase`, absolute `time` and pixel `bbox` where present. A failed run prints the path to its diagnostics. If the configured output already exists, look for the fresh `episode-problems-*` directory named in the error.

| Problem code | Meaning | Usual fix |
|---|---|---|
| `unknown_key` | Unrecognized manifest, shot, step or anchor field | Correct the spelling and check the visual's fields. |
| `missing_key` | A required episode path is absent | Supply the missing path in the episode or allowed shared settings. |
| `invalid_path` | A path value is malformed | Supply a nonempty filename or directory string. |
| `invalid_show` | The shared file cannot be read as a JSON object | Check its relative path, permissions and JSON syntax. |
| `show_conflict` | The show and episode both set a shared key | Keep it in its intended file only. |
| `invalid_setting` | A mode, type or combination of settings is invalid | Follow the message, especially for timing sources and run selectors. |
| `invalid_field` | A visual, action or calibration field fails its schema | Check types, counts, required fields, column counts and pairing of display settings. |
| `unknown_reference` | The named snippet or data entry is absent | Correct the reference or add the script-backed entry. |
| `missing_input` | A required local script, WAV or portrait is missing | Verify the filename relative to the manifest that declares it. |
| `anchor_not_found` | Turn is out of range or phrase does not occur | Copy a spoken phrase and turn number from the turn list. |
| `anchor_order` | The anchor would precede an earlier one | Check shot order and occurrences of repeated phrases. |
| `anchor_in_unspoken_sentence` | The recording omits the sentence | Anchor to the spoken introduction or omit that visual. |
| `anchor_unmatched_audio` | The turn or phrase has no aligned audio | Check the script and cache, then select nearby matched wording. |
| `not_in_script` | A typed chain value is absent from the spoken text of the shot’s turns | Check the value and turn range against `turns.txt`. Correct the value or range, or remove a value the script never states. Never change the script to make a value pass. |
| `snippet_error` | Evaluation, timeout, result type or formatting failed | Inspect the named snippet, its input and final expression, and the format spec. |
| `invalid_window` | Requested turns do not provide a valid recording window | Use existing turns with recorded speech. |
| `invalid_image` | The optional studio image cannot be decoded | Check its path and local image file. |
| `invalid_portrait` | Portrait decode, face crop or lip calibration failed | Check the oriented image, transparency and normalized coordinates. |
| `mouth_frame_size` | The frame's source dimensions, mode or EXIF orientation differs from the portrait | Export the frame in matching geometry and mode and preserve its orientation. |
| `mouth_frame_misaligned` | The frame exceeds a ring limit for tone or residual | Use the reported voice, zero-based index, measure, value and limit. For tone, check lighting and skin colour. For residual, compare crop position, contours, texture and transparency against the original. Change a limit in `mouth_frame_fit` only with the user's approval of that frame. |
| `portrait_not_landscape` | A portrait is not wider than it is tall and no `studio_wide` is set | Use a landscape portrait, ideally 16:9, and measure the face circle and mouth again. |
| `host_outside_view` | The face circle's centre or the mouth area falls outside the centred 16:9 area of the full-frame hosts view | Check `part` (`face` or `mouth`). Use a portrait with the head nearer the middle, or one closer to 16:9. |
| `invalid_font` | The selected text or code font cannot load | Point to a readable local font file. |
| `card_overflow` | Material exceeds its allocated space at minimum size | Split or shorten script-backed material and review the full-size state. |
| `occlusion` | Material pixels intersect a host circle or ring | Rework the affected state to reduce its extent, then inspect the storyboard. |
| `caption_overflow` | Caption cannot fit two lines at minimum size | Verify source text and font metrics against the recording, then rerun preflight. |
| `caption_no_frame` | A cue has no sampled frame in the render window | Verify word timings against audio and check the excerpt boundaries. |
| `caption_zero_duration` | A cue still has no duration after its words were given shared time and joined to a same-speaker neighbour | Inspect `interpolated_words` for that sentence in `plan.json` and the word cache around it; correct the timings, then plan again. |
| `preflight_error` | Other input, alignment, filesystem or media command failure | Read the underlying message and correct the named input or dependency. |

In `plan.json`, `captions[].forced_break` explains a word-boundary cut inside an oversized bracketed expression or code run. `short_cue_reason` explains why an unusually short cue stayed separate. Review these with the absolute SRT times. See the episode settings for alignment coverage, repair details and display options. [Episode settings](episodes.md)
