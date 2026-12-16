"""Summarize a completed marketplace run offline, including every OpenAPI operation."""
import argparse
import csv
import json
import math
import re
from collections import Counter
from pathlib import Path
from statistics import mean


def read_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def write_rows(path, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)


def percentile(histogram, pct):
    target = math.ceil(sum(histogram.values()) * pct / 100)
    if not target:
        return None
    for ms, n in sorted(histogram.items()):
        target -= n
        if target <= 0:
            return ms


def percentage(n, total):
    return round(100 * n / total, 4) if total else None


def aggregate(rows, operations):
    routes = {re.sub(r"\{[^}]+\}", ":id", op.replace("/api/v1/", "/")): op for op in operations}
    counts = {op: Counter() for op in operations}
    stages = {}
    failures = Counter()
    for row in rows:
        stage = int(row["stage"])
        n = int(row["count"])
        label = row["label"]
        op = routes[label.split(" [", 1)[0]]
        failed = int(row["failed"]) * n
        stats = stages.setdefault(stage, Counter())
        for bucket in (stats, counts[op]):
            bucket["requests"] += n
            bucket["failures"] += failed
            if row["method"] == "GET" and row["status"] in ("200", "304"):
                cache = row["cache"].lower()
                bucket[cache if cache in ("hit", "miss") else "bypass"] += n
        if failed:
            failures[label, row["status"]] += failed
    return counts, stages, failures


def metrics(counts):
    return dict(requests=counts["requests"], failures=counts["failures"],
                failure_pct=percentage(counts["failures"], counts["requests"]),
                hits=counts["hit"], misses=counts["miss"], bypasses=counts["bypass"],
                hit_pct=percentage(counts["hit"], counts["hit"] + counts["miss"]))


def summarize(folder):
    def read(name):
        return json.loads((folder / name).read_text(encoding="utf-8"))

    config = read("settings.json")
    duration = config["seconds_per_stage"]
    targets = config["stages"]
    routes, stages, failures = aggregate(read_rows(folder / "phase-events.csv"), config["operations"])
    times = read("phase-times.json")
    sessions = read("sessions.json")
    paid = read("orders.json")["paid"]
    journeys = read("locust_journeys.json")
    samples = read_rows(folder / "resources.csv")
    history = folder / "locust_stats_history.csv"
    # History is sampled. Use the final request events, not the last CSV snapshot, for totals.
    observed = {}
    with history.open(encoding="utf-8-sig", newline="") as stream:
        start = None
        for row in csv.DictReader(stream):
            if row["Name"] != "Aggregated":
                continue
            stamp = int(row["Timestamp"])
            if start is None:
                start = stamp
            observed[stamp - start] = (int(row["User Count"]), float(row["Requests/s"]))
    if not observed or max(observed) < duration * len(targets) - 10:
        raise ValueError("Incomplete history. Check the Locust log before reporting stage rates.")
    peak_users, peak = max(observed.values(), key=lambda sample: sample[1])

    summary = []
    total_times = Counter()
    for index, users in enumerate(targets):
        phase = index + 1
        counts = stages[phase]
        histogram = {int(ms): n for ms, n in times[str(phase)].items()}
        if sum(histogram.values()) != counts["requests"]:
            raise ValueError(f"Request count mismatch in stage {phase}")
        total_times.update(histogram)
        start = index * duration
        window = [s for s in samples if start <= int(s["seconds"]) < start + duration and int(s["seconds"]) > 0]
        seen = [n for sec, (n, _) in observed.items() if start <= sec < start + duration]
        summary.append(dict(stage=phase, target=users, reached=users in seen,
                            rps=round(counts["requests"] / duration, 2),
                            p50_ms=percentile(histogram, 50), p95_ms=percentile(histogram, 95),
                            p99_ms=percentile(histogram, 99), **metrics(counts),
                            host_cpu_pct=round(mean(float(s["cpu_percent"]) for s in window), 2),
                            max_db_connections=max(int(s["db_connections"]) for s in window)))
    totals = metrics(sum(stages.values(), Counter()))
    coverage = [dict(operation=op, successes=c["requests"] - c["failures"], **metrics(c))
                for op, c in routes.items()]
    missing = [row["operation"] for row in coverage if not row["successes"]]
    write_rows(folder / "operation-coverage.csv", coverage)
    write_rows(folder / "stages.csv", summary)
    started = sessions["started"]
    chosen = sessions.get("selected", 0)
    finished = sessions.get("finished", 0)
    orders = routes["POST /api/v1/orders"]
    goal = 40 if duration == 50 else 2
    lines = [
        "# Marketplace simulation" + (" (accelerated smoke)" if duration == 50 else ""),
        "",
        f"{config['products']:,} initial products, Redis {config['redis']}, {config['workers']} workers, "
        f"pool {config['pool'][0]}/{config['pool'][1]} per worker. Synthetic users on one host.",
        "",
        f"{totals['requests']:,} requests over {len(targets)*duration} scheduled seconds, "
        f"{totals['failures']:,} failures ({totals['failure_pct']}%). "
        f"Peak sampled Locust rate {peak:.1f} RPS at {peak_users:,} users. "
        f"Overall p50/p95/p99 in ms were {percentile(total_times, 50)}/"
        f"{percentile(total_times, 95)}/{percentile(total_times, 99)}.",
        "",
        "| Stage | Target | Reached | Requests | RPS | p50 ms | p95 ms | p99 ms | Errors | Error % | Hits % | Host CPU % |",
        "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in summary:
        lines.append("| " + " | ".join(str(row[k]) for k in (
            "stage", "target", "reached", "requests", "rps", "p50_ms", "p95_ms", "p99_ms",
            "failures", "failure_pct", "hit_pct", "host_cpu_pct")) + " |")
    lines += [
        "",
        f"Each window includes ramp time at {config['spawn_rate']} users/s. RPS uses the scheduled "
        "window length. Latency uses completed request events including failures, rounded to the nearest "
        "millisecond. Locust HTML uses coarser buckets. User counts and whole-host CPU are sampled.",
        "",
        f"Cache hits {totals['hits']:,}, misses {totals['misses']:,}, bypasses {totals['bypasses']:,}. "
        f"Hit rate {totals['hit_pct']}% among HIT and MISS responses on GET 200/304. "
        f"Redis evictions at last sample {samples[-1]['evictions']}.",
        "",
        "## Coverage and purchases",
        "",
        f"{len(routes)-len(missing)}/{len(routes)} OpenAPI operations had a successful request.",
        *[f"- No successes for {op}" for op in missing],
        "",
        f"{started:,} buyer sessions started, {finished:,} finished. "
        f"{chosen} selected for checkout ({percentage(chosen, started)}% of starts, {goal}% target). "
        f"{orders['requests']} POST /orders calls, {orders['failures']} failed. "
        f"{paid} paid orders verified in PostgreSQL ({percentage(paid, finished)}% of finished sessions). "
        "Selections can be interrupted during ramp-down or shutdown.",
        "",
        f"Journey failures recorded separately: {journeys['failed']}. "
        f"Missing required journeys: {journeys['missing_required'] or 'none'}.",
        "",
        "## Failed request events",
        "",
        "Status 0 means no HTTP response. See locust_failures.csv for recorded reasons.",
        "",
        *[f"- {label}, status {status}, {n} failed" for (label, status), n in failures.most_common()],
        *([] if failures else ["No failed requests."]),
        "",
        "[Locust](locust.html) | [Operation coverage](operation-coverage.csv) | "
        "[Stages](stages.csv) | [Journeys](locust_journeys.json) | [Cache](locust_cache.csv)",
    ]
    (folder / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return missing


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    if summarize(parser.parse_args().folder):
        raise SystemExit("Some operations have no successful requests. Check report.md")
