"""Exercise real dashboard readers and the Live telemetry HTTP handler, offline."""
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
from urllib.request import Request, urlopen

import catalog
from shadow import assess, parse_capture, read_plan


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def compare_engines(path, engine, expected):
    from motorsport.telemetry import read_samples, summarize

    rows = read_samples(path)
    py = summarize(rows)
    cpp = json.loads(subprocess.check_output([engine, path], timeout=10))
    check(len(py) == len(cpp) == len(expected), "missing lap")
    for left, right, distance in zip(py, cpp, expected):
        for k, v in left.items():
            check(math.isclose(v, right[k], rel_tol=1e-10, abs_tol=1e-9), k)
        check(math.isclose(left["estimated_distance_m"], distance), "wrong distance")
    print(path.name, "Python + C++", [round(x["estimated_distance_m"], 3) for x in py])
    return rows


def replay_check(saved, other, expected):
    from replay import Handler, ThreadingHTTPServer, Recording

    recording = Recording.load(saved)
    old = Recording.load(other)
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.recording = recording
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()

        def get(path, headers=None):
            req = Request(f"http://127.0.0.1:{server.server_port}" + path, headers=headers or {})
            with urlopen(req, timeout=4) as response:
                return response.read()

        try:
            meta = json.loads(get("/meta"))
            check(meta["lap_cursors"] == {"4": 0, "5": 12}, "bad cursors")
            token = meta["session"]
            check(get("/session.csv?session=" + token) == saved.read_bytes(), "changed bytes")
            stale = get("/events?session=" + old.meta["session"], {"Last-Event-ID": "12"})
            check(stale == b"event: changed\ndata: {}\n\n", "accepted stale interpretation")
            stream = get("/events?after=1&rate=10&session=" + token, {"Last-Event-ID": "12"})
            events = stream.decode().strip().split("\n\n")
            check(events.pop() == "event: complete\ndata: {}", "completion")
            check(len(events) == 12, "wrong resume length")
            for i, message in enumerate(events, 13):
                event_id, body = message.splitlines()
                check(event_id == f"id: {i}", "repeated or skipped event")
                check(json.loads(body.removeprefix("data: ")) == expected[i-1], "changed reading")
            print("Stale interpretation refused. Resumed IDs 13–24 with reviewed readings.")
        finally:
            server.shutdown()
            worker.join()


def check_braking(common, reviewed, data, after):
    from onboard import Track, observations

    drift = data.replace(b"77,100,0,8", b"77,100,0.1,8", 1)
    audit, files = assess(*common, reviewed, drift)
    check(not files and audit["channels"]["brake"]["over"] == 0, "brake state was ignored")
    raw = parse_capture(read_plan(common[0]), reviewed, drift).csv_bytes
    offset = after.with_name("offset.csv")
    offset.write_bytes(catalog.bundle(reviewed, raw)["session.csv"])
    track = Track.parse(dict(frames=150, fps="25", start_ms=0))
    first = [observations(path, 4, track, 0, 0, 5500, 0, 250)["first_positive_brake"]["frame"]
             for path in (offset, after)]
    check(first == [0, 25], "unexpected first braking frames")
    print("Onboard index at 25 fps: 0.1% offset selects frame 0, reviewed frame 25.")


def main(dashboard, live, onboard):
    sys.path[:0] = [str(dashboard.resolve()), str(live.resolve()), str(onboard.resolve())]
    fix = Path("fixtures")
    plan = (fix/"plan.json").read_bytes()
    data = (fix/"candidate.csv").read_bytes()
    common = (plan, Path("release-a.json").read_bytes(), (fix/"legacy.csv").read_bytes())
    proposed = (fix/"proposed.json").read_bytes()
    reviewed = (fix/"reviewed.json").read_bytes()
    held, empty = assess(*common, proposed, data)
    passed, files = assess(*common, reviewed, data)
    check(held["decision"] == "hold" and not empty, "unsafe export")
    check(passed["decision"] == "pass", "blocked reviewed mapping")
    with tempfile.TemporaryDirectory() as tmp:
        engine = Path(tmp) / "telemetry"
        subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Wpedantic", "-Werror", "-O3",
                        dashboard/"cpp/telemetry.cpp", "-o", engine], check=True, timeout=60)
        # Counterfactual only. Never place a held interpretation in a review folder.
        before = Path(tmp) / "range-only.csv"
        raw = parse_capture(read_plan(plan), proposed, data).csv_bytes
        before.write_bytes(catalog.bundle(proposed, raw)["session.csv"])
        after = Path(tmp) / "reviewed.csv"
        after.write_bytes(files["session.csv"])
        for trial in (held, passed):
            check(all(math.isclose(l["reference_m"], d) for l, d in zip(trial["laps"], [311.75, 319.25])),
                  "reference distance")
        baseline = compare_engines(before, engine, [311.75/3.6, 319.25/3.6])
        rows = compare_engines(after, engine, [311.75, 319.25])
        check(baseline[0]["brake_pct"] == 100 and rows[0]["brake_pct"] == 0, "pedal interpretation")
        replay_check(after, before, rows)
        check_braking(common, reviewed, data, after)


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit("python check_consumers.py DASHBOARD_DIR LIVE_DIR ONBOARD_DIR")
    main(*map(Path, sys.argv[1:]))
