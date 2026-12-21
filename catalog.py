"""Check two telemetry releases or translate a local recording between them."""
import argparse
import csv
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from hashlib import sha256
import io
import json
import math
from pathlib import Path
import re

# dimension, scale, origin. Base value = (reading - origin) * scale.
UNITS = {
    "lap": ("lap", 1, 0), "gear": ("gear", 1, 0),
    "ms": ("time", 0.001, 0), "s": ("time", 1, 0),
    "km/h": ("speed", 1, 0), "m/s": ("speed", 3.6, 0), "mph": ("speed", 1.609344, 0),
    "%": ("ratio", 1, 0), "fraction": ("ratio", 100, 0),
    "bar": ("pressure", 100, 0), "kPa": ("pressure", 1, 0), "Pa": ("pressure", 0.001, 0),
    "C": ("temperature", 1, 0), "K": ("temperature", 1, 273.15),
    "F": ("temperature", Fraction(5, 9), 32),
}
# Stable sensor id -> CSV column, unit, minimum and maximum in that unit.
REPLAY = {
    "lap": ["lap", "lap", 1, 1000000], "time": ["elapsed_s", "s", 0, 1e9],
    "speed": ["speed_kph", "km/h", 0, 2000], "throttle": ["throttle_pct", "%", 0, 100],
    "brake": ["brake_pct", "%", 0, 100], "gear": ["gear", "gear", 0, 8],
}
IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")


def unique(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError(f"duplicate key {name}")
        result[name] = value
    return result


def load(raw):
    spec = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(spec, dict) or not spec:
        raise ValueError("expected a nonempty channel catalogue")
    columns = set()
    for key, entry in spec.items():
        if not IDENTIFIER.fullmatch(key) or not isinstance(entry, list) or len(entry) != 4:
            raise ValueError(f"{key}: expected [column, unit, minimum, maximum]")
        col, unit, lo, hi = entry
        if not isinstance(col, str) or not IDENTIFIER.fullmatch(col) or col in columns:
            raise ValueError(f"{key}: invalid or repeated column")
        columns.add(col)
        if not isinstance(unit, str) or unit not in UNITS:
            raise ValueError(f"{key}: unknown unit")
        if not all(type(x) in (float, int) and abs(x) <= 1e15 for x in (lo, hi)) or lo > hi:
            raise ValueError(f"{key}: invalid limits")
    return spec


def convert(x, old, new):
    a, scale, start = UNITS[old]
    b, divisor, end = UNITS[new]
    if a != b:
        raise ValueError(f"incompatible dimensions {old} and {new}")
    if old == new:
        return x
    # Preserve decimal scales at inclusive limits, e.g. 7% from 0.07.
    base = (Fraction(str(x)) - Fraction(str(start))) * Fraction(str(scale))
    return float(base / Fraction(str(divisor)) + Fraction(str(end)))


def compare(old, new):
    changes = {}
    for key in sorted(old.keys() | new.keys()):
        if key not in old or key not in new:
            changes[key] = ["added" if key in new else "removed"]
            continue
        col, u, lo, hi = old[key]
        dest, v, low, high = new[key]
        flags = ["renamed"] if col != dest else []
        if UNITS[u][0] != UNITS[v][0]:
            flags.append("incompatible")
        else:
            if u != v:
                flags.append("convert")
            if any(not math.isclose(convert(x, u, v), y, rel_tol=1e-12, abs_tol=1e-12)
                   for x, y in ((lo, low), (hi, high))):
                flags.append("limits_changed")
        if flags:
            changes[key] = flags
    return changes


def reading(text, entry):
    if not text.strip():
        return "missing"
    try:
        if not text.isascii() or "_" in text:
            raise ValueError
        value = float(text)
        exact = Decimal(text.strip())
    except (ValueError, InvalidOperation):
        return "invalid"
    _, unit, low, high = entry
    if not math.isfinite(value) or (value == 0 and exact != 0):
        return "invalid"
    # Check the written value before binary64 rounding hides a boundary breach.
    if unit in ("gear", "lap") and exact != exact.to_integral_value():
        return "invalid"
    return value if Decimal(str(low)) <= exact <= Decimal(str(high)) else "outside"


def scan(spec, data, target=None, *, replay=False):
    if target:
        for key, (_, unit, *_) in target.items():
            if key not in spec:
                raise ValueError(f"missing sensor {key}")
            convert(0, spec[key][1], unit)
    reader = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    header = next(reader, [])
    if len(header) != len(spec) or set(header) != {e[0] for e in spec.values()}:
        raise ValueError("CSV columns do not match catalogue")
    stats = {key: dict(valid=0, missing=0, invalid=0, outside=0, min=None, max=None,
                       first_bad_line=None) for key in spec}
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    if target:
        writer.writerow(e[0] for e in target.values())
    last_lap, last_time = 0, -1
    count = 0
    for row in reader:
        if len(row) != len(header):
            raise ValueError(f"line {reader.line_num}: incorrect width")
        count += 1
        fields = dict(zip(header, row))
        values = {}
        for key, entry in spec.items():
            x = reading(fields[entry[0]], entry)
            s = stats[key]
            if isinstance(x, str):
                if target and key in target:
                    raise ValueError(f"line {reader.line_num}: {key} {x}")
                s[x] += 1
                s["first_bad_line"] = s["first_bad_line"] or reader.line_num
                continue
            s["valid"] += 1
            s["min"] = x if s["min"] is None else min(s["min"], x)
            s["max"] = x if s["max"] is None else max(s["max"], x)
            if target and key in target:
                _, unit, low, high = target[key]
                y = convert(x, entry[1], unit)
                if not low <= y <= high:
                    raise ValueError(f"line {reader.line_num}: {key} outside target limits")
                values[key] = int(y) if float(y).is_integer() else y
        if replay:
            if values["lap"] < last_lap or values["time"] <= last_time:
                raise ValueError(f"line {reader.line_num}: invalid lap or clock order")
            last_lap, last_time = values["lap"], values["time"]
        if target:
            writer.writerow(values[k] for k in target)
    if not count:
        raise ValueError("no samples")
    output = buf.getvalue().encode()
    if replay and len(output) > 2 * 1024 * 1024:
        raise ValueError("replay exceeds 2 MiB")
    return dict(rows=count, channels=stats), output


def bundle(spec_bytes, data, target_bytes=None):
    spec = load(spec_bytes)
    target = REPLAY if target_bytes is None else load(target_bytes)
    profile, output = scan(spec, data, target, replay=target_bytes is None)
    manifest = dict(format=1, source_sha256=sha256(spec_bytes).hexdigest(),
                    data_sha256=sha256(data).hexdigest(),
                    target_sha256=sha256(target_bytes).hexdigest() if target_bytes is not None else None,
                    output_sha256=sha256(output).hexdigest(), target=target,
                    changes=compare(spec, target), profile=profile)
    return {"session.csv": output, "manifest.json": (json.dumps(manifest, indent=2) + "\n").encode()}


def publish(files, folder, verify):
    if verify:
        for name, raw in files.items():
            if (folder / name).read_bytes() != raw:
                raise ValueError(f"does not reproduce {name}")
        return
    # All validation finishes before creating any output.
    folder.mkdir()
    for name, raw in files.items():
        with (folder / name).open("xb") as f:
            f.write(raw)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for action in ("diff", "audit", "export", "verify"):
        cmd = commands.add_parser(action)
        cmd.add_argument("source", type=Path)
        if action == "diff":
            cmd.add_argument("target", type=Path)
        else:
            cmd.add_argument("csv", type=Path)
            if action != "audit":
                cmd.add_argument("folder", type=Path)
                cmd.add_argument("--target", type=Path, help="defaults to dashboard/replay CSV")
    args = parser.parse_args()
    try:
        raw = args.source.read_bytes()
        if args.command == "diff":
            result = compare(load(raw), load(args.target.read_bytes()))
        elif args.command == "audit":
            result, _ = scan(load(raw), args.csv.read_bytes())
        else:
            files = bundle(raw, args.csv.read_bytes(), args.target.read_bytes() if args.target else None)
            publish(files, args.folder, args.command == "verify")
            result = json.loads(files["manifest.json"])
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, csv.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
