# Podcast Video Kit

A local command-line tool that turns a Word script, a WAV recording, and two host portraits into a 2D podcast video with subtitles. A phrase-anchored shot list puts code, computed values, and text cards on screen at the moment a host says them, with both hosts still visible. No cloud service or Blender required.

The CLI is built to be driven by an AI agent such as Claude or Codex, or by a person. The operator writes JSON; the CLI does everything that can be computed, checks the operator's choices, and reports every problem it finds.

![Four storyboard frames: a full-frame host, a chapter card, a map trace with its computed result, and a reduce chain](docs/images/demo-screens.png)

<sub>Storyboard frames from a synthetic demo episode. The script, voices and portraits were made up for this README.</sub>

## What goes on screen

When no shot applies, the current speaker fills the frame. A shot replaces that with a material card above two small host circles and the subtitle.

| Family | Visual types | What it shows |
|---|---|---|
| Hosts | `hosts` | The speaking host's portrait, full frame |
| Text cards | `chapter`, `question`, `definition`, `bullets`, `table` | Section titles, prompts, terms, lists and comparisons, revealed step by step |
| Code panels | `code`, `code_compare` | Source in any language, with line highlights, token underlines and same/different marks |
| Values | `values`, `trace`, `chain` | Input data, a Python snippet's computed output, or intermediate values the hosts say aloud |

Each shot starts at a phrase from the script rather than a timestamp. The CLI aligns the recording to the script and turns phrases into times. Two rules keep the screen honest:

- **Computed values are never typed by hand.** A `trace` runs its snippet on the script's input data, and the card shows the result.
- **Spoken values are checked.** Every value in a `chain` must appear in the spoken text of the shot's turns, or the run stops with `not_in_script`.

## How it works

The operator makes the judgment calls. The CLI does the deterministic work and checks those calls. A person reviews images and previews, and approves anything that needs taste.

```mermaid
flowchart LR
    subgraph OP["Operator: AI agent or person (judgment)"]
        direction TB
        show["show.json, once per show<br/>portraits, face circles,<br/>mouth, fonts"]
        ep["episode.json, per episode<br/>inputs, shots,<br/>snippets, data"]
        fix["Reads problems and check images,<br/>fixes its own config"]
    end

    subgraph IN["Private inputs (never committed)"]
        direction TB
        docx["Script DOCX<br/>A: and B: turns"]
        wav["Narration WAV"]
        art["Portraits and<br/>optional mouth frames"]
        words["Word timestamps<br/>words.json or local Whisper"]
    end

    subgraph CLI["podcast-video-kit CLI (deterministic, tested)"]
        direction TB
        c1["Parse script, align words"] --> c2["Resolve phrase anchors to times"]
        c2 --> c3["Run trace snippets,<br/>check chain values against script"]
        c3 --> c4["Lay out cards, code, hosts, subtitles;<br/>reject overflow and occlusion"]
        c4 --> c5["Render, encode, verify"]
    end

    subgraph OUT["Outputs"]
        direction TB
        review["For review<br/>turns.txt, plan.json, problems.json,<br/>storyboard.png, hosts-check.png"]
        final["Deliverables<br/>preview.mp4 or episode.mp4,<br/>captions.srt, verification.json"]
    end

    person(["Person (reviewer)<br/>approves host check,<br/>storyboard, preview, video"])

    OP -- "configs" --> CLI
    IN -- "paths named in the configs" --> CLI
    CLI --> OUT
    OUT --> person

    classDef operator fill:#fdebd3,stroke:#c47a1c,color:#3b2a12
    classDef cli fill:#dce9fb,stroke:#2f6db5,color:#12263f
    classDef file fill:#f2f2f2,stroke:#8a8a8a,color:#222222
    classDef human fill:#fde2e2,stroke:#b54848,color:#3f1212
    class show,ep,fix operator
    class c1,c2,c3,c4,c5 cli
    class docx,wav,art,words,review,final file
    class person human
    style OP fill:#fff7ec,stroke:#c47a1c,color:#3b2a12
    style CLI fill:#f0f6ff,stroke:#2f6db5,color:#12263f
    style IN fill:#fafafa,stroke:#8a8a8a,color:#222222
    style OUT fill:#fafafa,stroke:#8a8a8a,color:#222222
```

| The CLI guarantees (deterministic, tested) | The operator decides (and the CLI checks) |
|---|---|
| Parse the script, align words, turn phrases into times | Write `shots`, `snippets` and `data` for each episode |
| Run snippets and compute every displayed result | Choose which phrase brings in which visual |
| Lay out cards, code, values, hosts and subtitles | Measure face circles and mouth positions once per show |
| Reject unknown keys, bad anchors, unspoken values, overflow, occlusion, long subtitles | Read the problem list and check images, then fix its own config |
| Write review outputs: turn list, plan, storyboard, host check | Decide when a storyboard or preview is ready to show a person |
| Encode, keep the full recording intact, verify the video | Keep every on-screen word grounded in the spoken script |

## Settings: one show, many episodes

Settings are split so that a series shares one look and each episode only adds its own content.

| File | Written | Holds |
|---|---|---|
| `show.json` | Once per show | Portraits, face circles, mouth landmarks and frames, host order and colours, fonts, script section heading, language |
| `episode.json` | Once per episode | `"show": "show.json"`, the script, narration, timing source, output folder, and the `shots`, `snippets` and `data` |

A key may live in only one of the two files. Setting the same key in both stops the run with `show_conflict`. A shot in `episode.json` looks like this:

```json
{
  "from": {"turn": 4, "phrase": "With map"},
  "visual": {"type": "trace", "snippet": "fee", "input": "prices"},
  "steps": [{"at": {"turn": 4, "phrase": "the result"}, "reveal_output": true}]
}
```

The [operator guide](docs/producing-episodes.md) has a complete example for every visual and step.

## Workflow

Every run uses the same command with a different config and a fresh output folder. The run mode decides how far the CLI goes.

```mermaid
sequenceDiagram
    autonumber
    box rgb(253,226,226) Person
        actor P as Reviewer
    end
    box rgb(253,235,211) Operator: AI agent or person
        participant O as Operator
    end
    box rgb(220,233,251) CLI
        participant C as podcast-video-kit
    end

    Note over P,C: Once per show
    P->>O: Name the script, recording, portraits and timing source to use
    O->>O: Measure face circles and mouths, write show.json
    O->>C: Storyboard run
    C-->>O: hosts-check.png
    O->>P: Host check
    P-->>O: Approve voices, crops and mouth frames

    Note over P,C: Each episode
    O->>C: Plan run with an empty shot list
    C-->>O: turns.txt (turns, times, unspoken sentences)
    loop One chapter at a time
        O->>O: Write shots, snippets and data anchored to spoken phrases
        O->>C: Plan run
        C-->>O: plan.json, or problems.json to fix
    end
    O->>C: Storyboard run for a turn range
    C-->>O: storyboard.png and full-size frames
    O->>P: Storyboard
    P-->>O: OK or corrections
    O->>C: Preview run for the densest chapter
    C-->>O: preview.mp4, verification.json
    O->>P: Preview
    P-->>O: OK
    O->>C: Full render
    C-->>O: episode.mp4, captions.srt, verification.json
    O->>P: Video, plus what was checked by eye and by the CLI
```

| Run mode | Config keys | Output |
|---|---|---|
| Plan | `"plan_only": true` | `turns.txt`, `plan.json`, `captions.srt`, or `problems.json` |
| Storyboard | `"storyboard": true`, optional `"preview_turns": [first, last]` | `storyboard.png`, `state-*.png`, `hosts-check.png` |
| Preview | `"preview_turns": [first, last]` or `"preview": seconds` | `preview.mp4`, `verification.json` |
| Full | none of the above | `episode.mp4`, `captions.srt`, `verification.json` |

## Technical specs

- Python 3.11+, Pillow, NumPy, and FFmpeg/ffprobe with H.264 (`libx264`) and AAC support.
- MP4 at 1280×720, 24 fps, with AAC audio; SRT subtitles and a JSON render plan. Full renders keep the recording intact without cuts or speed changes.
- Timing comes from a local Whisper model or an existing word-timestamp cache for the same WAV. Portrait animation follows audio level, not phonemes.

## Install and run

Install FFmpeg and a font that covers your script language. On macOS, `brew install ffmpeg` provides `ffmpeg` and `ffprobe`. On Linux, set `font` in `episode.json` to the installed font file’s path or export `PVK_FONT` with that path; the default font path is macOS-only.

From the checkout:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

Save `private/episode.json` next to your inputs. In the DOCX, use `A:` and `B:` paragraphs under the heading you set in `section`.

```json
{
  "script": "script.docx",
  "section": "Script",
  "narration": "narration.wav",
  "portrait_a": "A.png",
  "portrait_b": "B.png",
  "words_json": "words.json",
  "preview": 30,
  "output": "runs/preview"
}
```

```bash
podcast-video-kit --config private/episode.json
```

Paths are relative to the JSON file. Check `preview.mp4` in the output folder. For the full video, remove `preview` and set `output` to a new directory. Keep input media and settings private.

To add material shots, measure the host face circles, add a `shots` list, and follow the [operator guide](docs/producing-episodes.md). It keeps the shared host settings in a `show.json`.

## Status and roadmap

The kit is developed against a real Korean lecture podcast and has rendered a full 30-minute episode. It is not yet a general release:

- The question and definition cards use fixed Korean labels.
- Trace snippets run as local Python. Run only configs you wrote or reviewed; see [SECURITY.md](SECURITY.md).

Planned work is in the [roadmap](docs/roadmap.md).

## Documentation

- [Producing episodes from a shot list](docs/producing-episodes.md): the operator guide, with every visual, step and problem code
- [Episode settings and Whisper setup](docs/episodes.md)
- [Development checks](docs/validation.md)
- [Roadmap](docs/roadmap.md)
- [Legacy reference](docs/baseline.md)
