"""Every JSON fence is loaded in the same show/episode context used by the guide."""
import json
from pathlib import Path
import re
import tempfile
import unittest

from podcast_video_kit.config import load_config
from podcast_video_kit.problems import Problems
from podcast_video_kit.shots import SCHEMAS, evaluate_shots, validate_shots


class OperatorGuide(unittest.TestCase):
    def test_examples_validate_and_cover_every_visual_and_action(self):
        guide = (Path(__file__).resolve().parents[1]/'docs/producing-episodes.md').read_text()
        # An intentionally invalid example uses a fence like ```json error=invalid_field.
        examples = re.findall(r'^ *```json([^\n]*)\n(.*?)^ *``` *$', guide, re.M | re.S)
        self.assertEqual(len(examples), len(re.findall(r'^ *```json', guide, re.M)))
        parsed = [(tag.strip(), json.loads(body)) for tag, body in examples]
        show, = [obj for tag, obj in parsed if not tag and 'portrait_a' in obj and 'script' not in obj]
        self.assertEqual(set(show['mouth_frames']), {'A', 'B'})
        self.assertEqual(set(show['mouth_frame_fit']), {'B'})
        episode, = [obj for tag, obj in parsed if not tag and 'script' in obj]
        covered = {}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root/'episode.json'
            for tag, obj in parsed:
                with self.subTest(example=obj):
                    self.assertRegex(tag, r'^(?:error=[a-z_]+)?$')
                    shared, manifest = show, episode
                    if 'from' in obj:
                        manifest = dict(episode, shots=[obj])
                    elif 'script' in obj:
                        manifest = obj
                    else:
                        shared = obj
                    (root/episode['show']).write_text(json.dumps(shared))
                    config.write_text(json.dumps(manifest))
                    issues = []
                    try:
                        _, cfg = load_config(config)
                    except Problems as exc:
                        issues.extend(exc.entries)
                    else:
                        validate_shots(cfg, issues)
                        evaluate_shots(cfg, issues)
                    self.assertEqual({p['code'] for p in issues}, {tag[6:]} if tag else set())
                    if not tag and 'from' in obj:
                        actions = covered.setdefault(obj['visual']['type'], set())
                        for step in obj.get('steps', []):
                            actions.update(step.keys()-{'at'})
        self.assertEqual(covered, {name: set(actions) for name, (_, _, actions) in SCHEMAS.items()})
