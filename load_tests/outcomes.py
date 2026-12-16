"""Business-journey counters, separate from HTTP latency/RPS statistics."""
from collections import Counter
import csv
import json
from pathlib import Path

COUNTS = Counter()


def record(journey, outcome, reason=""):
    if outcome not in {"attempted", "completed", "failed", "skipped"}:
        raise ValueError("Invalid journey outcome")
    COUNTS[(journey, outcome, reason)] += 1


def save(prefix, required=()):
    rows = [dict(journey=j, outcome=o, reason=r, count=n) for (j, o, r), n in sorted(COUNTS.items())]
    completed = {j for (j, o, _), n in COUNTS.items() if o == "completed" and n}
    missing = sorted(set(required) - completed)
    summary = dict(outcomes=rows, required_journeys=list(required), missing_required=missing,
                   failed=sum(n for (_, o, _), n in COUNTS.items() if o == "failed"))
    path = Path(str(prefix) + "_journeys.json")
    path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    with Path(str(prefix) + "_journeys.csv").open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=["journey", "outcome", "reason", "count"])
        writer.writeheader()
        writer.writerows(rows)
    return summary
