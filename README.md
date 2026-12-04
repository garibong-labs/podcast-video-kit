# Podcast Video Kit

A local command-line tool that turns a Word script, a WAV recording, and two host portraits into a 2D podcast video with subtitles. A phrase-anchored shot list puts code, computed values, and text cards on screen at the moment a host says them, with both hosts still visible. No cloud service or Blender required.

The CLI is built to be driven by an AI agent such as Claude or Codex, or by a person.

![Four storyboard frames: a full-frame host, a chapter card, a map trace with its computed result, and a reduce chain](docs/images/demo-screens.png)

<sub>Storyboard frames from a synthetic demo episode. The script, voices and portraits were made up for this README.</sub>

## What goes on screen

These screens belong to shots mode, which an episode enters when it has a `shots` list. When no shot applies, the current speaker fills the frame, or a studio image does if the show sets `studio_wide`. A shot replaces that with a material card above two small host circles and the subtitle. An episode without `shots` uses the simpler studio layout of the quick start below, with wide two-host views and speaker close-ups.

| Family | Visual types | What it shows |
|---|---|---|
| Hosts | `hosts` | The speaking host's portrait, full frame (or the studio image) |
| Text cards | `chapter`, `question`, `definition`, `bullets`, `table` | Section titles, prompts, terms, lists and comparisons, revealed step by step |
| Code panels | `code`, `code_compare` | Source in any language, with line highlights, token underlines and same/different marks |
| Values | `values`, `trace`, `chain` | Input data, a Python snippet's computed output, or intermediate values the hosts say aloud |

Each shot starts at a phrase from the script rather than a timestamp. The CLI aligns the recording to the script and turns phrases into times. Two checks keep values honest:

- **Trace results are computed.** A `trace` runs its snippet on the script's input data, and the card shows the result.
- **Chain values are checked against the script.** The operator types a `chain`'s values, and each one must appear in the spoken text of the shot's turns, or the run stops with `not_in_script`. The CLI does not run a chain's snippet or check its optional input row, so the operator checks those.

## How it works

The agent writes a shot list in JSON. The CLI does everything that can be computed, checks the agent's choices, and reports every problem it finds. A person reviews the stills and previews before the full render.

```mermaid
flowchart LR
    agent(["Agent or person<br/>decides what to show"])
    inputs["Script, recording,<br/>two portraits"]
    cli["CLI<br/>times, computes,<br/>checks, renders"]
    video["Video and<br/>subtitles"]

    agent -- "shot list (JSON)" --> cli
    inputs --> cli
    cli --> video
    agent ~~~ inputs
    cli -. "problems and previews" .-> agent

    classDef op fill:#fdebd3,stroke:#c47a1c,color:#3b2a12
    classDef tool fill:#dce9fb,stroke:#2f6db5,color:#12263f
    classDef file fill:#f2f2f2,stroke:#8a8a8a,color:#222222
    class agent op
    class cli tool
    class inputs,video file
```

[Full diagram and the split of responsibilities](docs/how-it-works.md#structure)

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

```mermaid
sequenceDiagram
    box rgb(253,235,211) Judgment
        actor P as Reviewer
        participant A as Agent
    end
    box rgb(220,233,251) Deterministic
        participant C as CLI
    end

    P->>A: Inputs to use
    loop until no problems
        A->>C: Shot list
        C-->>A: Problems or plan
    end
    A->>C: Storyboard and preview
    C-->>P: Still frames, preview video
    P-->>A: OK or corrections
    A->>C: Full render
    C-->>P: Video and subtitles
```

Every run uses the same command with a fresh output folder. Settings choose a plan, storyboard, preview or full render. [Every step of the workflow](docs/how-it-works.md#workflow)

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
- [How it works](docs/how-it-works.md): full structure and workflow diagrams, run modes
- [Development checks](docs/validation.md)
- [Roadmap](docs/roadmap.md)
- [Legacy reference](docs/baseline.md)
