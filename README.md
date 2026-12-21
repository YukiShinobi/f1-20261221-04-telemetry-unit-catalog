# Telemetry unit catalogue

**Would you trust a new logger if every reading passed its range check?** At trigger 7800 the candidate records 77. The proposed mapping says km/h. The reference records 77 m/s, or **277.2 km/h**. Both values are plausible. The proposed mapping also turns full throttle into full braking.

This AI-assisted student project compares two releases on a synthetic rig. One acquisition pulse drives both loggers. The exercise tests whether a candidate can replace a reference for a six-channel replay. No car, team data or live feed is involved.

## Reproduce the review

Run from this directory with Python 3.10+ and the standard library. The two CSVs stay fixed. Only the mapping changes. Use new output folders on each run.

```sh
mkdir -p local-data
python shadow.py fixtures/plan.json release-a.json fixtures/legacy.csv fixtures/proposed.json fixtures/candidate.csv local-data/proposed
python shadow.py fixtures/plan.json release-a.json fixtures/legacy.csv fixtures/speed-only.json fixtures/candidate.csv local-data/speed-only
python shadow.py fixtures/plan.json release-a.json fixtures/legacy.csv fixtures/reviewed.json fixtures/candidate.csv local-data/reviewed
```

The first two commands **intentionally return 1** for a hold. Run each separately in shells that stop on failure. A pass returns 0. Invalid structure or file errors return 2.

| Mapping | Lap 4 excerpt | Lap 5 excerpt | Triggers flagged | Replay |
| --- | ---: | ---: | ---: | --- |
| Proposed | 86.60 m | 88.68 m | 24 / 24 | Withheld |
| Speed fixed | 311.75 m | 319.25 m | 24 / 24 | Withheld |
| Speed and pedals reviewed | 311.75 m | 319.25 m | 0 / 24 | Available |

Open each folder’s **review.html** locally. In the proposed report select **Inspect #7811** to see a 225.15 m shortfall. In the speed-only report select **Brake** and **First holdout**. At trigger 7812 the reference is off and the candidate shows 100%. The reviewed report gives the correct pedal to the replay server. Tab counts show numerical tolerance breaches. The total also covers missing data, brake state and timing issues.

[Explore the separate public replay](https://yuki-motorsport-lab.vercel.app/). The logger review and its reports run locally only.

## What earns a pass

1. **Match the capture.** Prefix each catalogue CSV with `capture,trigger`. The capture ID must agree with [the plan](fixtures/plan.json). Use strictly increasing, unwrapped, non-negative integer triggers below 2⁵³. Each integer in the inclusive plan range is expected once per file. Duplicate or foreign records fail parsing. Missing records remain visible even if both loggers drop the same pulse. Set `origin` to `local-unverified` for your own permitted captures.
2. **Compare the six replay channels.** Convert by stable ID with [catalog.py](catalog.py). Compare candidate minus reference on the same pulse. Require equal gears and laps, increasing session clocks and non-decreasing laps. The example permits 2 ms, 0.5 km/h and 0.2 percentage points on pedals. It also requires the same brake active state, since the [onboard index](https://github.com/YukiShinobi/f1-20261221-10-onboard-frame-index) looks for a positive reading. A 0.1% offset alone moves first braking from frame 25 to frame 0 in the 25 fps integration example.
3. **Exercise the sensors.** Each reference group must span at least 60 km/h and 50 percentage points on each pedal here. Two flat signals can agree without demonstrating a useful range. The split uses reference lap numbers below the configured holdout lap for discovery and all later laps for confirmation.
4. **Check distance throughout each lap.** Each logger integrates its own speed and clock by the dashboard trapezoid rule on adjacent, shared triggers. An interval over one second on both sides adds nothing. A disagreement on that cutoff blocks export. Require at least one shared interval per observed lap. Check the accumulated difference after every included interval against 0.25 m in this fixture. Equal final totals can hide earlier drift.

These thresholds are modelling choices. The 24 pulses cover two 5.5-second excerpts. The tool does not infer travel between laps. Use at most 25,000 planned pulses per review. The report retains per-trigger detail in memory and embeds it in the HTML.

### How to interpret a proposed explanation

The tool tries alternative speed units and an exchange of the two normalised pedals. It nominates only a unique alternative with zero discovery misses when the declared interpretation failed. It needs at least three distinct reference readings per affected channel in each group to claim support. A nomination must also clear every holdout pulse where the declared mapping is tested, with at least one declared miss in that group. The holdout cannot choose another alternative. Missing or misaligned evidence suppresses this diagnostic.

Check the specification and wiring independently. A matching scale could reflect a gain error. Both loggers could share the same fault. A pass only establishes agreement on this exercise. **No hypothesis edits the catalogue or releases a held recording.** The reviewed mapping is a separate, supplied synthetic fixture.

### Evidence and verification

`audit.json` records all five input digests, the plan, both mappings, source lines, normalised values, residuals, hypotheses and distance totals. A pass also produces `session.csv`, a copy of the candidate with trigger metadata removed, and the usual export manifest for that stripped copy. Additional channels such as coolant do not determine replay equivalence. Keep recordings and reports private under `local-data/`.

```sh
python shadow.py fixtures/plan.json release-a.json fixtures/legacy.csv fixtures/reviewed.json fixtures/candidate.csv local-data/reviewed --verify
python -m unittest -v
```

Verification regenerates the complete folder and checks the file list and bytes. It cannot authenticate the recorder. The original single-file exporter below remains available for ordinary conversions and does not perform this comparison.

### Check the consumers

The [workflow](.github/workflows/qualification.yml) pins the dashboard, live server and onboard index to independent main revisions. To reproduce with trusted checkouts in sibling folders and a C++17 compiler, run

```sh
python check_consumers.py ../-Motorsport-telemetry-dashboard ../Live-telemetry-system ../f1-20261221-10-onboard-frame-index
```

The local suite passes 26 tests including 250 seeded drop patterns. The integration check feeds the same range-only and reviewed CSVs to the dashboard’s Python and C++ readers. It also tests the onboard brake marker and the live server over loopback. A client carrying the old recording ID gets a change event. With the reviewed ID and cursor 12 it receives exactly events 13 through 24.

**Interview walkthrough.** Start with the 77 reading. Explain why two legal values can disagree and why row numbers stop working after one missed pulse. Show the distance recovery, then explain why the pedal fault still blocks export. Be ready to justify the independent reference, the holdout split and the one-second gap rule.

## Single-file tools

A sensor can keep its identity while the logger changes both its name and scale. The synthetic example follows speed from release A to release B. The new limit cuts off the top 32 km/h of the old range.

![The old speed range reaches 432 km/h after conversion. Release B stops at 400.](speed.svg)

### Compare a release

Use Python 3.10+ from this directory. All processing is offline and uses the standard library.

```sh
python catalog.py diff release-a.json release-b.json
python catalog.py audit release-a.json synthetic.csv
python -m unittest -v
```

Each JSON key is a stable sensor ID. Its value is `[column, unit, inclusive_min, inclusive_max]`. CSV order is free, but each declared column must occur exactly once. Keep names to ASCII letters, digits and underscores with a leading letter. The audit reports missing, malformed and out-of-range readings separately, including the first affected line and valid extrema in source units. The example has one missing coolant reading.

| Quantity | Accepted units |
| --- | --- |
| Speed | km/h, m/s, mph |
| Time | s, ms |
| Pedal travel | %, fraction |
| Pressure | Pa, kPa, bar |
| Temperature | C, F, K |
| Discrete counters | lap, gear |

Use matching physical quantities and reference points. The tool cannot infer gauge versus absolute pressure or distinguish a brake switch from measured brake pressure. A declared change across dimensions blocks conversion. The comparison checks limits after unit conversion, so 32–248 °F and 0–120 °C agree.

### Replay a recording

```sh
mkdir local-data
python catalog.py export release-a.json synthetic.csv local-data/run
python catalog.py verify release-a.json synthetic.csv local-data/run
```

Open `local-data/run/session.csv` in the [dashboard](https://github.com/YukiShinobi/-Motorsport-telemetry-dashboard) or pass it to the [replay server](https://github.com/YukiShinobi/Live-telemetry-system). The built-in profile requires IDs lap, time, speed, throttle, brake and gear. It validates session clock order, lap order, ranges and the 2 MiB upload limit. At 500 ms, the 45 m/s sample becomes **162 km/h at 0.5 s**. [Explore the portfolio's separate synthetic replay](https://yuki-motorsport-lab.vercel.app/).

For a custom CSV, append `--target other.json` to both export and verify. Target order determines output order. Every target sensor needs a valid source reading on every row. Release B deliberately adds oil pressure, so translating A to B fails until that sensor is supplied or removed from the target. Extra source channels remain in the audit. Export never fills missing data or replaces an existing folder.

The manifest records the channel mapping, profile and SHA-256 digests of input and output bytes. Verify regenerates both files and compares bytes. Preserve the original exports and catalogue versions. This check establishes reproducibility only. Keep permitted recordings and outputs private under `local-data/`. All bundled readings are invented.
