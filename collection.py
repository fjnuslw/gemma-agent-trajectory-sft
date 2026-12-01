"""Record a short teacher continuation and freeze an independently reviewed tool action."""

from dataclasses import dataclass
from typing import Callable, Protocol

import torch


@dataclass(frozen=True)
class Reply:
    token_ids: tuple[int, ...]
    action_offsets: frozenset[int]  # Zero-based offsets bound to the serialized tool call.
    tool_call: dict | None


@dataclass(frozen=True)
class Turn:
    prompt_ids: tuple[int, ...]
    reply: Reply
    receipt: str


class Session(Protocol):
    """The harness owns the sandbox, tokenization, clock, tool budget and stop state."""

    def checkpoint_id(self) -> str: ...
    def is_open(self) -> bool: ...
    def prompt_token_ids(self) -> tuple[int, ...]: ...
    def execute(self, reply: Reply) -> str: ...


def short_branch(session: Session, expected_checkpoint: str,
                 generate: Callable[[tuple[int, ...]], Reply], max_actions: int = 4) -> list[Turn]:
    """Run after replay. The generation callback receives only the student's visible prefix."""
    if not 1 <= max_actions <= 4:
        raise ValueError("Short continuations allow one to four tool actions")
    if session.checkpoint_id() != expected_checkpoint:
        raise ValueError("Replay diverged from the recorded cut")
    turns = []
    for _ in range(max_actions):
        if not session.is_open():
            break
        prompt = tuple(session.prompt_token_ids())
        reply = generate(prompt)
        if reply.tool_call is None:
            break
        receipt = session.execute(reply)
        turns.append(Turn(prompt, reply, receipt))
    return turns


@dataclass(frozen=True)
class Review:
    scope: str  # LOCAL_BEHAVIOR, TASK_REPAIR or NORMAL_REFERENCE for accepted rows.
    witness: str  # Which receipt, diff or discriminating test justifies this action?
    offsets: tuple[int, ...]


def log_buckets(logits: torch.Tensor, support: torch.Tensor):
    """Return log probabilities for the teacher support and its exact complement."""
    logits = logits.float() if logits.dtype in (torch.float16, torch.bfloat16) else logits
    normalizer = torch.logsumexp(logits, dim=-1)
    chosen = logits.gather(-1, support) - normalizer.unsqueeze(-1)
    other = logits.scatter(-1, support, float("-inf"))
    return chosen, torch.logsumexp(other, dim=-1) - normalizer


@torch.no_grad()
def freeze_action(task_id: str, window_id: str, sample_id: str, turn: Turn, review: Review,
                  teacher_next: Callable, qat_next: Callable, k: int = 64):
    """Both scorers take integer prefix IDs and return 1-D unfiltered post-softcap logits."""
    if review.scope not in {"LOCAL_BEHAVIOR", "TASK_REPAIR", "NORMAL_REFERENCE"}:
        raise ValueError("Only a reviewed improvement or normal reference can be frozen")
    if not turn.receipt.strip() or not review.witness.strip() or not turn.prompt_ids:
        raise ValueError("Missing prefix, receipt or admission evidence")
    offsets = list(review.offsets)
    if not offsets or offsets != sorted(set(offsets)):
        raise ValueError("Expected sorted, nonempty and unique completion offsets")
    completion = turn.reply.token_ids
    if not set(offsets) <= turn.reply.action_offsets or offsets[0] < 0 or offsets[-1] >= len(completion):
        raise ValueError("Selected offset is outside the observed tool action")
    inputs = turn.prompt_ids + completion
    labels = [-100] * len(inputs)
    targets, audit = [], []
    for offset in offsets:
        pos = len(turn.prompt_ids) + offset
        prefix = inputs[:pos]
        teacher = teacher_next(prefix).detach()
        baseline = qat_next(prefix).detach()
        if teacher.ndim != 1 or teacher.shape != baseline.shape or not 0 < k < teacher.numel():
            raise ValueError("Teacher and student must share a vocabulary, with a nonempty tail")
        if not torch.isfinite(teacher).all() or not torch.isfinite(baseline).all():
            raise ValueError("Expected finite unfiltered logits")
        token = inputs[pos]
        if not 0 <= token < teacher.numel():
            raise ValueError("Observed target is outside scorer vocabulary")
        support = teacher.topk(k).indices
        top, tail = log_buckets(teacher, support)
        base_top, base_tail = log_buckets(baseline, support.to(baseline.device))
        labels[pos] = token
        targets.append(dict(position=pos, target_id=token, top_ids=support.tolist(),
                            top_logp=top.tolist(), log_tail=tail.item()))
        audit.append(dict(position=pos, qat_top_logp=base_top.tolist(), qat_log_tail=base_tail.item(),
                          qat_target_logp=baseline.float().log_softmax(-1)[token].item()))
    row = dict(sample_id=sample_id, task_id=task_id, input_ids=list(inputs),
               attention_mask=[1] * len(inputs), labels=labels.copy(), labels_action=labels,
               labels_reasoning=[-100] * len(inputs), kd_targets=targets,
               distillation_provenance=dict(window_id=window_id, prompt_length=len(turn.prompt_ids),
                                            scope=review.scope, witness=review.witness))
    return row, audit
