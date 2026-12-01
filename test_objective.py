import unittest

import torch

from collection import Reply, Review, Turn, freeze_action
from training import balance_rows, causal_row_loss


class ObjectiveTests(unittest.TestCase):
    def test_tail_and_causal_shift(self):
        teacher_probs = torch.tensor([0.70, 0.20, 0.07, 0.03], dtype=torch.double)
        base_probs = torch.tensor([0.1, 0.2, 0.3, 0.4], dtype=torch.double)
        turn = Turn((0, 2), Reply((1, 3), frozenset({1}), {"replacement": 3}), "nonempty diff")
        row, _ = freeze_action("t", "w", "r", turn, Review("LOCAL_BEHAVIOR", "checked diff", (1,)),
                               lambda _: teacher_probs.log(), lambda _: base_probs.log(), k=2)
        self.assertNotIn(3, row["kd_targets"][0]["top_ids"])
        sequence = torch.zeros(4, 4, dtype=torch.double)
        sequence[2] = base_probs.log()
        sequence.requires_grad_()
        loss = causal_row_loss(sequence, row)
        p = torch.tensor([.7, .2, .1], dtype=torch.double)
        q = torch.tensor([.1, .2, .7], dtype=torch.double)
        expected = 0.5 * (-base_probs[3].log() + (p * (p.log() - q.log())).sum())
        torch.testing.assert_close(loss, expected)
        loss.backward()
        self.assertEqual(sequence.grad[[0, 1, 3]].count_nonzero().item(), 0)
        self.assertGreater(sequence.grad[2].abs().sum().item(), 0)

    def test_mass_and_duplicates(self):
        def record(task, window, sample, prefix, completion):
            inputs = [prefix] + list(completion)
            targets = [{"position": i, "target_id": x} for i, x in enumerate(inputs) if i > 0]
            return {"task_id": task, "sample_id": sample, "input_ids": inputs,
                    "distillation_provenance": {"window_id": window, "prompt_length": 1},
                    "labels_action": [-100] + list(completion), "labels_reasoning": [-100] * len(inputs),
                    "kd_targets": targets}

        rows = [record("a", "w1", "a1", 0, [1]), record("a", "w1", "a2", 2, [3, 4, 5]),
                record("a", "w2", "a3", 6, [7]), record("b", "w1", "b1", 0, [1])]
        self.assertEqual(balance_rows(rows), [.25, .75, 1., 2.])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            balance_rows(rows + [record("a", "w3", "new", 0, [1])])

    def test_masked_offset_is_rejected_before_scoring(self):
        turn = Turn((0,), Reply((1, 2), frozenset({1}), {"edit": 2}), "actual receipt")
        with self.assertRaisesRegex(ValueError, "outside"):
            freeze_action("t", "w", "r", turn, Review("LOCAL_BEHAVIOR", "diff", (0,)),
                          lambda _: self.fail(), lambda _: self.fail(), k=1)


if __name__ == "__main__":
    unittest.main()
