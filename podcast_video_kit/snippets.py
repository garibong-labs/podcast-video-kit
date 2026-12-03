"""Evaluate trusted Python snippets in a separate local worker."""
import ast
import builtins
from contextlib import redirect_stdout
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys


def scalar(value):
    return type(value) in (str, int) or (type(value) is float and math.isfinite(value))


def value_ok(value):
    return scalar(value) or (isinstance(value, list) and all(map(scalar, value)))


def _evaluate(source, data):
    tree = ast.parse(source)
    if not tree.body or not isinstance(tree.body[-1], ast.Expr):
        raise ValueError('end the snippet with an expression')
    namespace = {'__name__': '__main__', **data, '__builtins__': builtins.__dict__}
    expr = ast.Expression(tree.body.pop().value)
    exec(compile(tree, '<snippet>', 'exec'), namespace)
    result = eval(compile(expr, '<snippet>', 'eval'), namespace)
    if not value_ok(result):
        raise ValueError('expected a finite number, string, or flat list of those values')
    return result


def evaluate(source, data):
    try:
        worker = subprocess.run([sys.executable, '-I', '-S', str(Path(__file__).resolve())],
                                input=json.dumps([source, data]).encode(), capture_output=True,
                                timeout=2, check=False)
    except subprocess.TimeoutExpired as exc:
        raise ValueError('snippet exceeded its time limit') from exc
    if worker.returncode:
        raise ValueError(worker.stderr.decode(errors='replace').strip() or 'snippet exceeded worker limits')
    try:
        return json.loads(worker.stdout.decode())
    except (ValueError, RecursionError) as exc:
        raise ValueError('snippet produced no readable result') from exc


def filter_indices(inputs, outputs):
    """An ordered subsequence denotes filtering; duplicates consume one input each."""
    if len(outputs) > len(inputs):
        return None
    kept = []
    for i, item in enumerate(inputs):
        if len(kept) < len(outputs) and item == outputs[len(kept)]:
            kept.append(i)
    return kept if len(kept) == len(outputs) else None


def format_values(values, spec):
    if spec is None:
        return [repr(v) for v in values], False
    # Accept a bare spec or exactly one anonymous replacement field. Bound
    # widths/precision before Python allocates the formatted string.
    if spec.startswith('{:') and spec.endswith('}'):
        spec = spec[2:-1]
    if len(spec) > 32 or any(int(n) > 256 for n in re.findall(r'\d+', spec)):
        raise ValueError('display width and precision must fit the card')
    if any(type(v) not in (int, float) for v in values):
        raise ValueError('display requires numeric output')
    if not values:
        format(0, spec)
    labels = [format(v, spec) for v in values]
    return labels, any(label != repr(v) for label, v in zip(labels, values))


def deny_network(event, args):
    if event.startswith('socket.'):
        raise PermissionError('network access is disabled in the snippet worker')


if __name__ == '__main__':
    sys.addaudithook(deny_network)
    try:
        import resource
        if sys.platform.startswith('linux'):
            resource.setrlimit(resource.RLIMIT_AS, (256 << 20, 256 << 20))
        resource.setrlimit(resource.RLIMIT_CPU, (1, 1))
        # Reserve stdout for the result, even when lesson code calls print().
        with open(os.devnull, 'w') as discard, redirect_stdout(discard):
            payload = json.dumps(_evaluate(*json.load(sys.stdin)), allow_nan=False)
        if len(payload) > 1_000_000:
            raise ValueError('snippet output exceeds 1 MB')
        # Separate the result from direct fd writes so adjacent digits cannot merge.
        print('\n' + payload)
    except Exception as exc:
        sys.exit(str(exc)[:500] or type(exc).__name__)
