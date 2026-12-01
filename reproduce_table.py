"""Recompute the report's table and paired gains/losses from the released task outcomes."""

import json
from collections import defaultdict
from pathlib import Path


ROOT = Path(__file__).resolve().parent
NAMES = {
    "v2_public": "自拟提示 v2，公开开发题，T0.2",
    "patchsmith_public": "Patchsmith，公开开发题，T0.2",
    "jinja_holdout": "Jinja，按仓库留出，v2，T1.0",
}


def result(records, arm):
    values = [r[arm] for r in records]
    if all(v is None for v in values):
        return "—"
    if any(type(v) is not bool for v in values):
        raise ValueError(f"Partial or invalid arm: {arm}")
    return f"{sum(values)}/{len(values)}"


def main():
    groups = defaultdict(dict)
    for line in (ROOT / "outcomes.jsonl").read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        setting, task = record["setting"], record["task"]
        if setting not in NAMES or task in groups[setting]:
            raise ValueError("Unknown setting or duplicate task")
        groups[setting][task] = record
    if not all(groups[k] for k in NAMES) or groups["v2_public"].keys() != groups["patchsmith_public"].keys():
        raise ValueError("Missing or unpaired development tasks")

    lines = ["| 整题评测 | 底座 | CE | CE + KL |", "| --- | ---: | ---: | ---: |"]
    changes = []
    for k, title in NAMES.items():
        rows = list(groups[k].values())
        scores = [result(rows, arm) for arm in ("base", "ce", "cekl")]
        lines.append("| " + " | ".join([title] + scores) + " |")
        for arm in ("ce", "cekl"):
            if rows[0][arm] is None:
                continue
            gains = sum(r[arm] and not r["base"] for r in rows)
            losses = sum(r["base"] and not r[arm] for r in rows)
            changes.append(f"{k} {arm} vs base: +{gains} / -{losses}")
    table = "\n".join(lines)
    if table not in (ROOT / "REPORT.zh-CN.md").read_text(encoding="utf-8"):
        raise ValueError("The report table differs from the paired outcomes")
    print(table, end="\n\n")
    print("\n".join(changes))


if __name__ == "__main__":
    main()
