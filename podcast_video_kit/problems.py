"""Stable, JSON-compatible episode diagnostics."""


class Problems(ValueError):
    def __init__(self, entries, output=None):
        self.entries = entries
        self.output = output
        super().__init__('\n'.join(row['message'] for row in entries))


def problem(code, message, **context):
    return dict(code=code, message=' '.join(str(message).splitlines()), **context)
