# How it works

The [README](../README.md) shows the short version. This page shows every part of the pipeline and every step of the workflow. The operator is an AI agent such as Claude or Codex, or a person. The [operator guide](producing-episodes.md) explains each step in full.

## Structure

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
| Run trace snippets and show their computed results | Choose which phrase brings in which visual |
| Lay out cards, code, values, hosts and subtitles | Measure face circles and mouth positions once per show |
| Reject unknown keys, bad anchors, chain values not in the spoken script, overflow, occlusion, long subtitles | Read the problem list and check images, then fix its own config |
| Write review outputs: turn list, plan, storyboard, host check | Decide when a storyboard or preview is ready to show a person |
| Encode, keep the full recording intact in the full render, verify the video | Keep every on-screen word grounded in the spoken script, and check that a chain's input row and code agree with its values |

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

A storyboard needs a `shots` key and face circles for both voices in `hosts.face`. For the first host check, an empty `"shots": []` is enough.

A preview cuts the selected stretch out of the recording, and its `verification.json` compares the video with that excerpt only. Only the full render's verification shows that the whole recording made it into the video.
