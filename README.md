# Telemetry unit catalogue

A sensor can keep its identity while the logger changes both its name and scale. The synthetic example follows speed from release A to release B. The new limit cuts off the top 32 km/h of the old range.

![The old speed range reaches 432 km/h after conversion. Release B stops at 400.](speed.svg)

## Compare a release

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

## Replay a recording

```sh
mkdir local-data
python catalog.py export release-a.json synthetic.csv local-data/run
python catalog.py verify release-a.json synthetic.csv local-data/run
```

Open `local-data/run/session.csv` in the [dashboard](https://github.com/YukiShinobi/-Motorsport-telemetry-dashboard) or pass it to the [replay server](https://github.com/YukiShinobi/Live-telemetry-system). The built-in profile requires IDs lap, time, speed, throttle, brake and gear. It validates session clock order, lap order, ranges and the 2 MiB upload limit. At 500 ms, the 45 m/s sample becomes **162 km/h at 0.5 s**. [Explore the portfolio's separate synthetic replay](https://yuki-motorsport-lab.vercel.app/).

For a custom CSV, append `--target other.json` to both export and verify. Target order determines output order. Every target sensor needs a valid source reading on every row. Release B deliberately adds oil pressure, so translating A to B fails until that sensor is supplied or removed from the target. Extra source channels remain in the audit. Export never fills missing data or replaces an existing folder.

The manifest records the channel mapping, profile and SHA-256 digests of input and output bytes. Verify regenerates both files and compares bytes. Preserve the original exports and catalogue versions. This check establishes reproducibility only. Keep permitted recordings and outputs private under `local-data/`. All bundled readings are invented.
