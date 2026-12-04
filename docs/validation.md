# Validation

## Current episode CLI

In the development environment, install the tools with pip 25.1 or newer and run the local checks.

```bash
python -m pip install --group dev
podcast-video-kit --help
ruff check podcast_video_kit tests tools
python -m unittest discover -s tests -v
python -m compileall -q podcast_video_kit tools reference tests
```

Synthetic tests cover manifest validation, script timing, caption visibility, and preview/full encodes with decode and AAC verification. Media tests use FFmpeg and ffprobe. Hangul tests check glyph bitmaps, caption wrapping, and an encoded preview with Noto Sans CJK on Ubuntu or Apple SD Gothic Neo on macOS. Set `PVK_TEST_CJK_FONT` to test another font file. Local unittest discovery allows missing media prerequisites to skip tests. To enforce the CI rule that every test must run, use `python -m tools.run_tests --no-skips`.

CI does not use private media or download Whisper models. For a real run, inspect `plan.json` and `verification.json`, then play the preview to check captions, audio, and mouth alignment.

For a script-caption run, use `python -m tools.check_caption_runs OUTPUT` to check the exported SRT against the plan. The check compares each timed code run with every cue and reports split runs and unlabeled cues inside spoken sentences. Cue numbers start at one.

## Pull request and merge checks

**Source checks** runs two parallel Ubuntu jobs on each PR update. Both run the complete unittest suite. A new commit cancels the older run.

- `quick` uses Python 3.14 and current dependencies. It runs Ruff and compileall, builds and checks the wheel and sdist, installs the wheel, removes the source package from the checkout, verifies the import path, and tests the CLI and installed package.
- `oldest` uses Python 3.11 and resolves the lowest direct dependency versions allowed by `pyproject.toml` with uv.

**Full checks** must pass on the PR's last commit before merging. Start it from the Actions tab → **Full checks** → **Run workflow** → choose the PR branch, or run:

```bash
gh workflow run full.yml --ref <branch>
```

Run it again after any further commits. Full checks also runs every Tuesday at 03:23 UTC and automatically on PRs that change `.github/workflows/**` or `pyproject.toml`. Neither workflow runs on push.

Ubuntu jobs refresh the apt index on every run and reuse downloaded packages from the cache. A cache saved by a PR is visible only to that PR, while a weekly or manual **Full checks** run on `main` fills the cache shared by all PRs.

The full suite runs Ruff, tests the source and CLI on Ubuntu (Python 3.11 and 3.14) and macOS (Python 3.14), and repeats the installed-wheel and minimum-dependency checks. It also installs the sdist in a clean virtual environment and runs its CLI. Every test job fails on any skip. The final `ci-ok` job succeeds only when lint, the entire test matrix, installed-package checks, and minimum-version checks all pass.

## Historical initial-import validation

Validated locally on macOS arm64 with Python 3.14, Pillow 12.1.1, NumPy 2.4.3 and installed FFmpeg/ffprobe.

- Standard-library synthetic tests: 15 passed.
- Python source compilation: passed; reference modules are parsed without executing import-time I/O in CI.
- Actual private-bundle preflight: 20 allowlisted input files, expected timing counts and PCM formats passed.
- Fresh staging: copied only selected inputs and four repository source/calibration files into an ignored directory. Original asset bundle is not a rendering workspace.
- Preview: 42,993-frame timeline at 1791.375 seconds; generated contact sheet byte-identical to the prior reference storyboard.
- Encoded multi-window sample: 50.375 seconds, 1,209 video frames; audio 50.36 seconds; complete decode passed.
- Sample MP4 was byte-identical to the existing swapped-reference sample on the validation host. Nine representative encoded sample frames inspected. This demonstrates import parity on this host, not portability or absence of inherited visual defects.
- Full 29-minute master was NOT rerendered in this bootstrap validation. The prior master verification is historical baseline evidence only.
- No subjective audio listening performed during this import.
- Public index: explicit source/docs/test allowlist; supplementary pattern scan found no personal home paths, personal identifiers, email addresses, common credential patterns, chat URLs or card-like numeric strings in the changed files at review time. This scan is not a guarantee; manual review and external-asset separation remain required.

Recreating or comparing the original edit requires the private reference asset bundle and a compatible font; the current CLI's synthetic tests do not.
