"""CPU example with a real temporary worktree file and scripted model outputs."""

import argparse
from contextlib import contextmanager
from difflib import unified_diff
from hashlib import sha256
from pathlib import Path
from runpy import run_path
from tempfile import NamedTemporaryFile

import torch

from collection import Reply, Review, freeze_action, short_branch
from training import balance_rows, causal_row_loss


ORIGINAL = "def limit(value):\n    return value or 8\n"
BROAD = "def limit(value):\n    return value or 16\n"
NARROW = "def limit(value):\n    return 16 if value is None else value\n"
REFERENCE = "def limit(value):\n    if value is None:\n        return 16\n    return value\n"
OPTIONS = {5: BROAD, 6: NARROW}
VOCAB = 9


@contextmanager
def example_file():
    with NamedTemporaryFile(suffix=".py", delete=False) as stream:
        path = Path(stream.name)
    try:
        yield path
    finally:
        path.unlink(missing_ok=True)


class ExampleSession:
    """All writes are confined to the example file and two hardcoded replacement strings."""

    def __init__(self, path):
        self.path = path
        self.path.write_text(ORIGINAL, encoding="utf-8")
        self.receipt = self.path.read_text(encoding="utf-8")
        self.remaining = 1

    def checkpoint_id(self):
        state = (self.path.read_text(encoding="utf-8"), self.receipt, self.remaining)
        return sha256(repr(state).encode()).hexdigest()

    def is_open(self):
        return self.remaining > 0

    def prompt_token_ids(self):
        if self.receipt != ORIGINAL:
            raise ValueError("The toy vocabulary defines just the original read receipt")
        return (0, 1, 2)  # Start, task ("default 16, allow zero"), preceding source read.

    def execute(self, reply):
        self.remaining -= 1
        before = self.path.read_text(encoding="utf-8")
        replacement = OPTIONS[reply.tool_call["replacement"]]
        self.path.write_text(replacement, encoding="utf-8")
        self.receipt = "".join(unified_diff(before.splitlines(True), replacement.splitlines(True),
                                            fromfile="a/limits.py", tofile="b/limits.py"))
        return self.receipt

    def regressions(self):
        # This demo executes only the fixed source strings above.
        limit = run_path(str(self.path))["limit"]
        return tuple(limit(x) == y for x, y in ((None, 16), (0, 0), (5, 5)))


def policy(replacement):
    def generate(_visible_prefix):
        return Reply((3, 4, replacement), frozenset({0, 2}), {"replacement": replacement})
    return generate


def example(alpha):
    torch.manual_seed(7)
    with example_file() as base, example_file() as alternate, example_file() as control:
        student, teacher = ExampleSession(base), ExampleSession(alternate)
        cut = student.checkpoint_id()
        empty_control = student.regressions()
        original = short_branch(student, cut, policy(5))[0]
        proposed = short_branch(teacher, cut, policy(6))[0]
        # Only the evaluator opens the separate checkout containing the reference patch.
        reference = ExampleSession(control)
        reference.path.write_text(REFERENCE, encoding="utf-8")
        reference_control = reference.regressions()
        assert not all(empty_control) and all(reference_control)
        assert student.regressions() == (True, False, True) and all(teacher.regressions())
        assert original.receipt != proposed.receipt and proposed.prompt_ids == original.prompt_ids
        review = Review("TASK_REPAIR", "Same cut. Both change default; only candidate preserves zero.", (2,))

        # Fixed toy score tables stand in for the two real next-token model calls.
        base_logits = torch.zeros(VOCAB, VOCAB)
        teacher_logits = base_logits.clone()
        teacher_logits[4, 6] = 2.0
        scored_inputs = {"teacher": [], "qat": []}

        def scorer(table, name):
            def score(prefix):
                scored_inputs[name].append(prefix)
                return table[prefix[-1]]
            return score

        row, audit = freeze_action("limits_zero", "before_edit", "candidate", proposed, review,
                                   scorer(teacher_logits, "teacher"), scorer(base_logits, "qat"), k=3)
        assert scored_inputs["teacher"] == scored_inputs["qat"] == [(0, 1, 2, 3, 4)]
        assert row["labels_action"] == [-100, -100, -100, -100, -100, 6]
        weight, = balance_rows([row])

        # Tiny rank-2 trainable update for a bigram table, initialized with zero delta.
        left = torch.nn.Parameter(torch.randn(VOCAB, 2) * 0.1)
        right = torch.nn.Parameter(torch.zeros(2, VOCAB))
        opt = torch.optim.SGD([left, right], lr=0.3)

        def objective():
            logits = (base_logits + left @ right)[row["input_ids"]]
            return weight * causal_row_loss(logits, row, alpha)

        before = objective()
        before.backward()
        opt.step()
        after = objective()
        assert after.item() < before.item()
        print(f"Original tests {student.regressions()}  |  teacher continuation {teacher.regressions()}")
        print(f"Selected position {audit[0]['position']}  |  observed ID {row['kd_targets'][0]['target_id']}")
        print(f"One toy update (alpha={alpha:.1f}): {before.item():.6f} -> {after.item():.6f}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--alpha", type=float, choices=(0.0, 0.5), default=0.5)
    example(parser.parse_args().alpha)
