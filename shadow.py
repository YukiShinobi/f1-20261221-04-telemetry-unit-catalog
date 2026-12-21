"""Compare two logger releases driven by the same numbered acquisition triggers."""
import argparse
import csv
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
import io
import json
from pathlib import Path
import re

import catalog

FIELDS = catalog.REPLAY
MEASURED = {"time", "speed", "throttle", "brake"}
MAX_TRIGGERS = 25000


def read_plan(raw):
    plan = json.loads(raw, object_pairs_hook=catalog.unique)
    keys = {"capture", "origin", "first", "last", "holdout_lap", "tolerance", "minimum_span", "distance_m"}
    if not isinstance(plan, dict) or set(plan) != keys:
        raise ValueError("expected the exact plan keys in fixtures/plan.json")
    if not isinstance(plan["capture"], str) or not catalog.IDENTIFIER.fullmatch(
            plan["capture"].replace("-", "_")):
        raise ValueError("invalid capture ID")
    if plan["origin"] not in ("synthetic", "local-unverified"):
        raise ValueError("state the capture origin")
    if any(type(plan[k]) is not int for k in ("first", "last", "holdout_lap")):
        raise ValueError("expected integer boundaries")
    if not (0 <= plan["first"] <= plan["last"] < 2**53 and
            plan["last"] - plan["first"] < MAX_TRIGGERS and
            2 <= plan["holdout_lap"] <= 1000000):
        raise ValueError("invalid trigger span or holdout lap")
    tol = plan["tolerance"]
    if not isinstance(tol, dict) or set(tol) != MEASURED:
        raise ValueError("expected time, speed, throttle and brake tolerances")
    span = plan["minimum_span"]
    if not isinstance(span, dict) or set(span) != MEASURED - {"time"}:
        raise ValueError("expected speed, throttle and brake spans")
    for x in [plan["distance_m"], *tol.values(), *span.values()]:
        if type(x) not in (float, int) or not 0 <= x <= 1e9:
            raise ValueError("invalid tolerance")
    if any(span[k] <= 2 * tol[k] or span[k] > FIELDS[k][3] for k in span):
        raise ValueError("insufficient or impossible span for tolerance")
    return plan


@dataclass
class Capture:
    spec: dict
    rows: dict
    csv_bytes: bytes


def parse_capture(plan, spec_raw, data):
    spec = catalog.load(spec_raw)
    for key, (_, unit, *_) in FIELDS.items():
        if key not in spec:
            raise ValueError(f"missing sensor {key}")
        catalog.convert(0, spec[key][1], unit)
    columns = {entry[0] for entry in spec.values()}
    if columns.intersection(("trigger", "capture")):
        raise ValueError("reserved capture or trigger column")
    reader = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    header = next(reader, [])
    if (header[:2] != ["capture", "trigger"] or len(header) != len(columns) + 2
            or set(header[2:]) != columns):
        raise ValueError("expected capture,trigger then catalogue columns")
    raw = io.StringIO(newline="")
    writer = csv.writer(raw, lineterminator="\r\n")
    writer.writerow(header[2:])
    rows = {}
    last = plan["first"] - 1
    for row in reader:
        line = reader.line_num
        if len(row) != len(header) or row[0] != plan["capture"]:
            raise ValueError(f"line {line}: wrong capture or width")
        if not re.fullmatch(r"0|[1-9][0-9]{0,15}", row[1]):
            raise ValueError(f"line {line}: invalid trigger")
        tick = int(row[1])
        if not last < tick <= plan["last"]:
            raise ValueError(f"line {line}: repeated, unordered or unplanned trigger")
        last = tick
        writer.writerow(row[2:])
        fields = dict(zip(header, row))
        values, errors, original = {}, {}, {}
        for key, (_, dst, low, high) in FIELDS.items():
            col, unit, *_ = spec[key]
            x = catalog.reading(fields[col], spec[key])
            if isinstance(x, str):
                errors[key] = x
                continue
            original[key] = x
            y = catalog.convert(x, unit, dst)
            if low <= y <= high:
                values[key] = y
            else:
                errors[key] = "outside replay limits"
        rows[tick] = dict(line=line, values=values, errors=errors, raw=original)
    return Capture(spec, rows, raw.getvalue().encode())


def delta(x, y):
    # Subtract the decimal strings that the canonical CSV exposes.
    return float(Decimal(str(x)) - Decimal(str(y)))


def align(plan, reference, candidate):
    previous = {"reference": {}, "candidate": {}}
    trace = []
    for tick in range(plan["first"], plan["last"] + 1):
        issues, residual = [], {}
        frame = dict(trigger=tick, issues=issues, delta=residual)
        for side, source in (("reference", reference), ("candidate", candidate)):
            row = source.rows.get(tick)
            frame[side] = row
            if not row:
                issues.append(f"{side} absent")
                continue
            issues.extend(f"{side} {k} {v}" for k, v in row["errors"].items())
            values, prev = row["values"], previous[side]
            for k in ("lap", "time"):
                if k in values:
                    if k in prev and (values[k] < prev[k] or k == "time" and values[k] == prev[k]):
                        issues.append(f"{side} {k} order")
                    prev[k] = values[k]
        if frame["reference"] and frame["candidate"]:
            a, b = frame["reference"]["values"], frame["candidate"]["values"]
            for k in FIELDS:
                if k in a and k in b:
                    residual[k] = delta(b[k], a[k])
                    if abs(residual[k]) > plan["tolerance"].get(k, 0):
                        issues.append(k)
            # The onboard index uses the first positive brake sample, even
            # when a small sensor offset is within the numeric tolerance.
            if "brake" in residual and (a["brake"] > 0) != (b["brake"] > 0):
                issues.append("brake active state")
        trace.append(frame)
    return trace


def summarise(trace, plan):
    channels = {}
    for key in FIELDS:
        tol = plan["tolerance"].get(key, 0)
        observed = [(f["trigger"], f["delta"][key]) for f in trace if key in f["delta"]]
        peak = max(observed, key=lambda pair: abs(pair[1]), default=(None, None))
        channels[key] = dict(compared=len(observed), over=sum(abs(d) > tol for _, d in observed),
                             worst_trigger=peak[0], worst_signed=peak[1], tolerance=tol)
    return channels


def check_exercise(trace, plan):
    # A static pedal trace can agree with a disconnected sensor on both laps.
    blocks = []
    for name, early in (("discovery", True), ("holdout", False)):
        rows = [f["reference"]["values"] for f in trace if f["reference"]]
        group = [r for r in rows if "lap" in r and (r["lap"] < plan["holdout_lap"]) == early]
        if not group:
            blocks.append(f"no {name} reference lap")
            continue
        for k, required in plan["minimum_span"].items():
            values = [r[k] for r in group if k in r]
            if not values or delta(max(values), min(values)) < required:
                blocks.append(f"{name} {k} span below {required}")
    return blocks


def hypotheses(trace, spec, plan):
    """Nominate on early laps only. Never refit on holdout or change the catalogue."""
    split = plan["holdout_lap"]
    train, test = [], []
    for frame in trace:
        if any(issue not in ("speed", "brake", "throttle", "gear", "brake active state") for issue in frame["issues"]):
            return {"status": "incomplete or misaligned", "trials": []}
        lap = frame["reference"]["values"]["lap"]
        (train if lap < split else test).append(frame)
    if not train or not test:
        return {"status": "need both lap groups", "trials": []}

    trials = []
    for keys in (("speed",), ("brake", "throttle")):
        def score(frames, alternative):
            failed = 0
            for frame in frames:
                ref = frame["reference"]["values"]
                other = frame["candidate"]
                if alternative == "exchange pedals":
                    predicted = [other["values"]["throttle"], other["values"]["brake"]]
                elif alternative == "declared":
                    predicted = [other["values"][k] for k in keys]
                else:
                    predicted = [catalog.convert(other["raw"]["speed"], alternative, "km/h")]
                if any(not 0 <= p <= FIELDS[k][3] or
                       (k == "brake" and (p > 0) != (ref[k] > 0)) or
                       abs(delta(p, ref[k])) > plan["tolerance"][k]
                       for k, p in zip(keys, predicted)):
                    failed += 1
            return failed

        def varied(frames):
            return all(len({f["reference"]["values"][k] for f in frames}) >= 3 for k in keys)

        options = (["exchange pedals"] if len(keys) == 2 else
                   [u for u, info in catalog.UNITS.items()
                    if info[0] == "speed" and u != spec["speed"][1]])
        scores = {name: score(train, name) for name in ["declared", *options]}
        winners = [name for name in options if scores[name] == 0]
        trial = dict(channels=list(keys), discovery_failures=scores,
                     declared_holdout_failures=score(test, "declared"))
        if not scores["declared"]:
            trial["result"] = "no discovery mismatch"
        elif not varied(train) or len(winners) != 1:
            trial["result"] = "no unique explanation"
        else:
            trial["hypothesis"] = winners[0]
            trial["holdout_failures"] = score(test, winners[0])
            if trial["holdout_failures"]:
                trial["result"] = "contradicted"
            elif not varied(test) or not trial["declared_holdout_failures"]:
                trial["result"] = "inconclusive"
            else:
                trial["result"] = "supported for review"
        trials.append(trial)
    return dict(status="scored", discovery=len(train), holdout=len(test), trials=trials)


def impact(trace, plan):
    """Apply the dashboard's observed-distance rule on the shared trigger support."""
    laps = {}
    previous = None
    for f in trace:
        if "lap" not in f["delta"] or f["delta"]["lap"] != 0 or any(
                "order" in issue for issue in f["issues"]):
            previous = None
            continue
        pair = [f[s]["values"] for s in ("reference", "candidate")]
        lap = int(pair[0]["lap"])
        totals = laps.setdefault(lap, dict(lap=lap, shared_intervals=0, both_gaps=0,
                                            reference_m=0., candidate_m=0., peak_error_m=0.))
        if not all("speed" in row and "time" in row for row in pair):
            previous = None
            continue
        if previous and previous[0]["lap"] == lap:
            dt = [b["time"] - a["time"] for a, b in zip(previous, pair)]
            if min(dt) <= 0:
                f["issues"].append("non-positive interval")
            elif min(dt) > 1:
                totals["both_gaps"] += 1
            elif max(dt) > 1:
                f["issues"].append("coverage differs")
            else:
                totals["shared_intervals"] += 1
                for name, a, b, seconds in zip(("reference_m", "candidate_m"), previous, pair, dt):
                    totals[name] += (a["speed"] + b["speed"]) * 0.5 * seconds / 3.6
                error = totals["candidate_m"] - totals["reference_m"]
                f["distance_error_m"] = error
                if abs(error) > totals["peak_error_m"]:
                    totals.update(peak_error_m=abs(error), peak_trigger=f["trigger"])
                if abs(error) > plan["distance_m"]:
                    f["issues"].append("distance")
        previous = pair
    return list(laps.values())


def assess(plan_raw, reference_spec, reference_csv, candidate_spec, candidate_csv):
    plan = read_plan(plan_raw)
    a = parse_capture(plan, reference_spec, reference_csv)
    b = parse_capture(plan, candidate_spec, candidate_csv)
    trace = align(plan, a, b)
    trials = hypotheses(trace, b.spec, plan)
    laps = impact(trace, plan)
    blocks = check_exercise(trace, plan)
    if any(not lap["shared_intervals"] for lap in laps):
        blocks.append("no shared distance on at least one lap")
    bad = sum(bool(f["issues"]) for f in trace)
    inputs = dict(plan=plan_raw, reference_spec=reference_spec, reference_csv=reference_csv,
                  candidate_spec=candidate_spec, candidate_csv=candidate_csv)
    report = dict(format=1, plan=plan, inputs={k: sha256(v).hexdigest() for k, v in inputs.items()},
                  reference=a.spec, candidate=b.spec, channels=summarise(trace, plan), trials=trials,
                  laps=laps, blocked_triggers=bad, blocks=blocks, trace=trace)
    files = {}
    if not blocks and not bad:
        try:
            files = catalog.bundle(candidate_spec, b.csv_bytes)
        except ValueError as exc:
            blocks.append(str(exc))
        else:
            report["session_sha256"] = sha256(files["session.csv"]).hexdigest()
            files["candidate-stripped.csv"] = b.csv_bytes
    report["decision"] = "pass" if files else "hold"
    return report, files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("plan", "reference_spec", "reference_csv", "candidate_spec", "candidate_csv", "folder"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--verify", action="store_true", help="regenerate and compare the review folder")
    args = parser.parse_args()
    try:
        report, files = assess(*(p.read_bytes() for p in (args.plan, args.reference_spec,
                                args.reference_csv, args.candidate_spec, args.candidate_csv)))
        files["audit.json"] = (json.dumps(report, indent=2, allow_nan=False) + "\n").encode()
        files["review.html"] = render(report)
        if args.verify and set(p.name for p in args.folder.iterdir()) != set(files):
            raise ValueError("review file list differs")
        catalog.publish(files, args.folder, args.verify)
    except (OSError, csv.Error, ValueError) as exc:
        parser.error(str(exc))
    print(report["decision"], report["blocked_triggers"], "flagged triggers", *report["blocks"])
    return 0 if report["decision"] == "pass" else 1


def render(report):
    template = Path(__file__).with_name("review.html").read_text(encoding="utf-8")
    payload = json.dumps(report, separators=(",", ":"), allow_nan=False).replace("<", r"\u003c")
    return template.replace("/*REPORT*/", payload).encode()


if __name__ == "__main__":
    raise SystemExit(main())
