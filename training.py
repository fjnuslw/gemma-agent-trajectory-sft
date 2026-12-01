"""A small PyTorch training objective compatible with the released D08 row layout."""

from collections import Counter, defaultdict
from hashlib import sha256
from struct import Struct

import torch
from torch.nn import functional as F

from collection import log_buckets


def balance_rows(rows):
    """Reject repeated labels, then give equal mass to tasks and windows within tasks."""
    if not rows or len({r["sample_id"] for r in rows}) != len(rows):
        raise ValueError("Expected a nonempty collection with distinct sample IDs")
    windows = defaultdict(set)
    counts = Counter()
    seen = set()
    pack_id = Struct("<I").pack
    keys = []
    for row in rows:
        task = row["task_id"]
        provenance = row["distillation_provenance"]
        window = provenance["window_id"]
        inputs = row["input_ids"]
        labels = row["labels_action"]
        if len(labels) != len(inputs) or row["labels_reasoning"] != [-100] * len(inputs):
            raise ValueError("This recipe supervises only action tokens")
        positions = [i for i, token in enumerate(labels) if token != -100]
        targets = row["kd_targets"]
        if not positions or positions != [target["position"] for target in targets]:
            raise ValueError("CE and KL must cover the same nonempty set of positions")
        if not 0 < provenance["prompt_length"] <= positions[0]:
            raise ValueError("A supervised position falls in the prompt")
        if any(inputs[i] != labels[i] or labels[i] != t["target_id"] for i, t in zip(positions, targets)):
            raise ValueError("Target ID and observed completion disagree")
        digest = sha256()
        first = 0
        for i in positions:
            for token in inputs[first:i + 1]:
                digest.update(pack_id(token))
            first = i + 1
            signature = (task, digest.digest())  # Includes this target and every preceding ID.
            if signature in seen:
                raise ValueError("Duplicate task, prefix and target token")
            seen.add(signature)
        windows[task].add(window)
        keys.append((task, window))
        counts[task, window] += len(positions)
    return [len(rows) / (len(windows) * len(windows[t])) * len(r["kd_targets"]) / counts[t, w]
            for r, (t, w) in zip(rows, keys)]


def selected_loss(current_logits, row, alpha=0.5):
    """Token mean for one row. Supply one live, post-softcap vocabulary vector per site."""
    soft = row["kd_targets"]
    if current_logits.ndim != 2 or current_logits.shape[0] != len(soft):
        raise ValueError("Expected [number of selected sites, vocabulary size]")
    if alpha not in (0.0, 0.5):
        raise ValueError("The paired experiment uses alpha 0 or 0.5")
    logits = current_logits.float() if current_logits.dtype in (torch.float16, torch.bfloat16) else current_logits
    device = logits.device
    gold = torch.tensor([s["target_id"] for s in soft], device=device)
    ce = F.cross_entropy(logits, gold)
    if alpha == 0.0:
        return ce
    support = torch.tensor([s["top_ids"] for s in soft], device=device)
    teacher = logits.new_tensor([s["top_logp"] for s in soft])
    teacher_tail = logits.new_tensor([s["log_tail"] for s in soft])
    model, model_tail = log_buckets(logits, support)
    kl = (teacher.exp() * (teacher - model)).sum(-1) + teacher_tail.exp() * (teacher_tail - model_tail)
    return (1 - alpha) * ce + alpha * kl.mean()


def causal_row_loss(sequence_logits, row, alpha=0.5):
    """Convenience API for [sequence length, vocab] model output with the standard causal shift."""
    if sequence_logits.ndim != 2 or sequence_logits.shape[0] != len(row["input_ids"]):
        raise ValueError("Expected one causal logits vector per input token")
    sites = [t["position"] - 1 for t in row["kd_targets"]]
    if not sites or min(sites) < 0:
        raise ValueError("A target needs a preceding token")
    return selected_loss(sequence_logits[sites], row, alpha)
