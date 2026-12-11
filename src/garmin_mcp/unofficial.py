"""The community-built garminconnect API: per-second dive data the official API doesn't offer.

Logs in with tokens saved by scripts/login_garminconnect.py, never a password.
Garmin can change this API without notice, so all of it stays in this one file.

Results are cached per dive in ~/.cache/garmin-mcp/dives/ (outside the repo): a finished
dive never changes, so each one is downloaded once. Bump CACHE_VERSION whenever the maths
below changes, so old cached answers are recomputed instead of silently reused.
"""
import json
import statistics
from pathlib import Path

from garminconnect import Garmin

TOKEN_DIR = "~/.garminconnect"
CACHE_DIR = Path("~/.cache/garmin-mcp/dives").expanduser()
CACHE_VERSION = 3  # 2: fast_ascent_s, longest_fast_ascent_s; 3: fast_ascent_episodes

TRACE_STEP_SECONDS = 15  # one depth point per 15 s keeps an hour-long dive to ~240 points
STOP_BAND_M = (3.0, 6.5)  # a safety stop is held around 5 m
STOP_MIN_SECONDS = 60  # shorter than this is just passing through
STOP_MAX_EXCURSION_SECONDS = 15  # brief drifts out of the band don't end the stop
STOP_MIN_DIVE_DEPTH_M = 10.0  # on shallow dives the whole dive sits in the band
ASCENT_WINDOW_SECONDS = 10  # ascent rate is measured over 10 s, so sensor noise doesn't spike it
FAST_ASCENT_M_MIN = 9.0  # the usual recreational ascent-rate limit
FAST_ASCENT_SMOOTH_SECONDS = 5  # rate over a rolling 5 s window, so one noisy sample doesn't count
FAST_ASCENT_EPISODE_SECONDS = 5  # a run this long counts as one episode (roughly one watch warning)
MAX_SAMPLE_GAP_SECONDS = 5  # a gap longer than this in the trace counts as 5 s at most


def _samples(activity_id: str) -> list[dict]:
    """The raw ~1 s samples: t (s), depth (m), temp (°C or None), ndl (s or None)."""
    garmin = Garmin()
    garmin.login(TOKEN_DIR)
    details = garmin.get_activity_details(activity_id, maxchart=5000)
    # Garmin sends a table: metricDescriptors names the columns, each row holds a list of numbers.
    col = {m["key"]: m["metricsIndex"] for m in details.get("metricDescriptors", [])}
    if "directDepth" not in col or "sumDuration" not in col:
        return []
    out = []
    for row in details.get("activityDetailMetrics", []):
        m = row["metrics"]
        t, depth = m[col["sumDuration"]], m[col["directDepth"]]
        if t is None or depth is None:
            continue
        out.append({
            "t": t,
            "depth": depth,
            "temp": m[col["directAirTemperature"]] if "directAirTemperature" in col else None,
            "ndl": m[col["directNdlTime"]] if "directNdlTime" in col else None,
        })
    return out


def _profile(samples: list[dict]) -> list[list[float]]:
    """Average depth in each TRACE_STEP_SECONDS bucket: [[seconds, depth_m], ...]."""
    buckets: dict[int, list[float]] = {}
    for s in samples:
        buckets.setdefault(int(s["t"] // TRACE_STEP_SECONDS), []).append(s["depth"])
    return [[b * TRACE_STEP_SECONDS, round(sum(v) / len(v), 1)] for b, v in sorted(buckets.items())]


def _safety_stop(samples: list[dict]) -> dict | None:
    """The longest stretch held in STOP_BAND_M after the deepest point, or None if there wasn't one."""
    if not samples or max(s["depth"] for s in samples) < STOP_MIN_DIVE_DEPTH_M:
        return None
    deepest = max(range(len(samples)), key=lambda i: samples[i]["depth"])
    low, high = STOP_BAND_M
    best, run, last_in = None, [], None
    for s in samples[deepest:]:
        if low <= s["depth"] <= high:
            if run and s["t"] - last_in > STOP_MAX_EXCURSION_SECONDS:
                run = []  # out of the band too long: that stop ended
            run.append(s)
            last_in = s["t"]
            if best is None or run[-1]["t"] - run[0]["t"] > best[-1]["t"] - best[0]["t"]:
                best = list(run)
    if not best or best[-1]["t"] - best[0]["t"] < STOP_MIN_SECONDS:
        return None
    depths = [s["depth"] for s in best]
    return {
        "start_s": round(best[0]["t"]),
        "duration_s": round(best[-1]["t"] - best[0]["t"]),
        "mean_depth_m": round(statistics.fmean(depths), 2),
        "fluctuation_sd_m": round(statistics.pstdev(depths), 2),  # how steady: lower is steadier
    }


def _max_ascent_rate(samples: list[dict]) -> float | None:
    """Fastest ascent in metres per minute, over ASCENT_WINDOW_SECONDS windows."""
    best, j = None, 0
    for i, s in enumerate(samples):
        j = max(j, i)
        while j < len(samples) and samples[j]["t"] - s["t"] < ASCENT_WINDOW_SECONDS:
            j += 1
        if j == len(samples):
            break
        rate = (s["depth"] - samples[j]["depth"]) / (samples[j]["t"] - s["t"]) * 60
        best = rate if best is None else max(best, rate)
    return round(best, 1) if best is not None else None


def _fast_ascent(samples: list[dict]) -> tuple[int | None, int | None, int | None]:
    """(total seconds, longest unbroken seconds, episodes) spent ascending faster than FAST_ASCENT_M_MIN.

    An episode is an unbroken run of at least FAST_ASCENT_EPISODE_SECONDS.

    The rate at each sample is measured over the previous FAST_ASCENT_SMOOTH_SECONDS,
    so a single jumpy reading doesn't count as a fast ascent.
    """
    if len(samples) < 2:
        return None, None, None
    total = longest = run = 0.0
    episodes = 0
    j = 0
    for i in range(1, len(samples)):
        while samples[i]["t"] - samples[j + 1]["t"] >= FAST_ASCENT_SMOOTH_SECONDS:
            j += 1  # j = latest sample at least the window's length before i
        span = samples[i]["t"] - samples[j]["t"]
        rate = (samples[j]["depth"] - samples[i]["depth"]) / span * 60 if span > 0 else 0.0
        dt = min(samples[i]["t"] - samples[i - 1]["t"], MAX_SAMPLE_GAP_SECONDS)
        if rate > FAST_ASCENT_M_MIN:
            run += dt
            total += dt
            longest = max(longest, run)
        else:
            if run >= FAST_ASCENT_EPISODE_SECONDS:
                episodes += 1
            run = 0.0
    if run >= FAST_ASCENT_EPISODE_SECONDS:
        episodes += 1
    return round(total), round(longest), episodes


def dive_metrics(activity_id: str) -> dict:
    """Depth profile and derived stats for one dive, from the cache when we have it."""
    cache_file = CACHE_DIR / f"{activity_id}.json"
    if cache_file.exists():
        cached = json.loads(cache_file.read_text())
        if cached.get("cache_version") == CACHE_VERSION:
            return cached

    samples = _samples(activity_id)
    temps = [s["temp"] for s in samples if s["temp"] is not None and s["depth"] > 3]  # below 3 m it reads the water
    ndls = [s["ndl"] for s in samples if s["ndl"] is not None]
    metrics = {
        "cache_version": CACHE_VERSION,
        "depth_profile": _profile(samples),
        "coldest_water_c": min(temps) if temps else None,
        "safety_stop": _safety_stop(samples),
        "max_ascent_rate_m_min": _max_ascent_rate(samples),
        "fast_ascent_s": None,  # total seconds ascending faster than FAST_ASCENT_M_MIN
        "longest_fast_ascent_s": None,  # longest unbroken stretch of that
        "fast_ascent_episodes": None,  # runs of 5 s or more: roughly how often the watch warned
        "min_ndl_min": round(min(ndls) / 60, 1) if ndls else None,
    }
    metrics["fast_ascent_s"], metrics["longest_fast_ascent_s"], metrics["fast_ascent_episodes"] = _fast_ascent(samples)
    if samples:  # don't cache an empty answer: it may just be Garmin having a bad moment
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(metrics))
    return metrics
