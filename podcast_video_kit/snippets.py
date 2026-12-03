"""Evaluate the local, data-only Python subset in an isolated worker."""
import ast
import json
import math
from pathlib import Path
import re
import subprocess
import sys


FUNCTIONS = {fn.__name__: fn for fn in (
    abs, all, any, bool, enumerate, filter, float, int, len, list, map, max, min,
    range, reversed, round, sorted, str, sum, tuple, zip,
)}
NODES = (
    ast.Module, ast.Expr, ast.Assign, ast.AugAssign, ast.For, ast.If, ast.IfExp, ast.Lambda,
    ast.arguments, ast.arg, ast.Name, ast.Load, ast.Store, ast.Constant, ast.List,
    ast.Tuple, ast.Dict, ast.Subscript, ast.Slice, ast.Call, ast.keyword, ast.Attribute,
    ast.ListComp, ast.GeneratorExp, ast.comprehension, ast.BinOp, ast.UnaryOp,
    ast.BoolOp, ast.Compare, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv,
    ast.Mod, ast.Pow, ast.USub, ast.UAdd, ast.Not, ast.And, ast.Or, ast.Eq, ast.NotEq,
    ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn, ast.FunctionDef,
    ast.Return, ast.Pass, ast.Break, ast.Continue,
)


def scalar(value):
    return type(value) in (str, int) or (type(value) is float and math.isfinite(value))


def value_ok(value):
    return scalar(value) or (isinstance(value, list) and all(map(scalar, value)))


def _evaluate(source, data):
    tree = ast.parse(source)
    if not tree.body or not isinstance(tree.body[-1], ast.Expr):
        raise ValueError('end the snippet with an expression')
    for node in ast.walk(tree):
        if not isinstance(node, NODES):
            raise ValueError(f'unsupported Python syntax: {type(node).__name__}')
        if isinstance(node, ast.Attribute) and node.attr != 'append':
            raise ValueError('only list.append attribute access is supported')
        if isinstance(node, ast.Name) and node.id.startswith('_'):
            raise ValueError('private names are unavailable')
        if isinstance(node, ast.FunctionDef) and (node.decorator_list or node.name.startswith('_')):
            raise ValueError('use a plain named function')
    # Only JSON data and these pure functions enter the namespace. The AST
    # cannot import, inspect Python objects, or obtain file or network handles.
    namespace = {**data, '__builtins__': FUNCTIONS}
    expr = ast.Expression(tree.body.pop().value)
    exec(compile(tree, '<snippet>', 'exec'), namespace)
    result = eval(compile(expr, '<snippet>', 'eval'), namespace)
    if not value_ok(result):
        raise ValueError('expected a finite number, string, or flat list of those values')
    return result


def evaluate(source, data):
    try:
        worker = subprocess.run([sys.executable, '-I', '-S', str(Path(__file__).resolve())],
                                input=json.dumps([source, data]), text=True, capture_output=True,
                                timeout=2, check=False)
    except subprocess.TimeoutExpired as exc:
        raise ValueError('snippet exceeded its time limit') from exc
    if worker.returncode:
        raise ValueError(worker.stderr.strip() or 'snippet exceeded worker limits')
    return json.loads(worker.stdout)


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
        payload = json.dumps(_evaluate(*json.load(sys.stdin)), allow_nan=False)
        if len(payload) > 1_000_000:
            raise ValueError('snippet output exceeds 1 MB')
        print(payload)
    except Exception as exc:
        sys.exit(str(exc)[:500] or type(exc).__name__)
