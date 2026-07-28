"""
analysis.py — Exploratory analysis of your exported WHOOP data.

Reads the CSV files produced by whoop_export.py (in the whoop_data/ folder)
and prints a series of summaries: strain/recovery relationships, sleep
quality, workout patterns, physiological anomalies, and long-term trends.

Usage:
    python whoop_export.py   # first, to download your data
    python analysis.py       # then, to analyze it
"""

import io
import sys
from collections import Counter
from itertools import combinations
from pathlib import Path

# WHOOP sport names and some printed output contain non-ASCII characters;
# force UTF-8 so the script prints cleanly on Windows terminals too.
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

import numpy as np
import pandas as pd

DATA_DIR = Path("whoop_data")

# What counts as a "late" vs "early" workout, measured in local start hour.
LATE_HOUR = 22
EARLY_HOUR = 20

# ---------------------------------------------------------------------------
# Load data
# ---------------------------------------------------------------------------

required = ["cycles.csv", "recovery.csv", "sleep.csv", "workouts.csv"]
missing = [name for name in required if not (DATA_DIR / name).exists()]
if missing:
    print("Missing data files:", ", ".join(missing))
    print(f"Expected them in the '{DATA_DIR}/' folder.")
    print("Run  python whoop_export.py  first to download your WHOOP data.")
    sys.exit(1)

recovery = pd.read_csv(DATA_DIR / "recovery.csv")
sleep    = pd.read_csv(DATA_DIR / "sleep.csv")
cycles   = pd.read_csv(DATA_DIR / "cycles.csv")
workouts = pd.read_csv(DATA_DIR / "workouts.csv")

# Parse timestamps (UTC) and derive a plain date column on each frame.
recovery["created_at"] = pd.to_datetime(recovery["created_at"], utc=True)
recovery["date"] = recovery["created_at"].dt.tz_convert(None).dt.date

for _df in (cycles, sleep):
    _df["start"] = pd.to_datetime(_df["start"], utc=True)
    _df["end"]   = pd.to_datetime(_df["end"], utc=True)
    _df["start_dt"] = _df["start"].dt.tz_convert(None)
    _df["end_dt"]   = _df["end"].dt.tz_convert(None)
    _df["date"] = _df["start_dt"].dt.date

workouts["start"] = pd.to_datetime(workouts["start"], utc=True)
workouts["start_dt"] = workouts["start"].dt.tz_convert(None)
workouts["date"] = workouts["start_dt"].dt.date


def parse_offset_minutes(offset_str):
    """Convert a '+HH:MM' / '-HH:MM' timezone offset string to total minutes."""
    if pd.isna(offset_str):
        return 0
    s = str(offset_str).strip()
    sign = 1 if s.startswith("+") else -1
    parts = s.replace("+", "").replace("-", "").split(":")
    h = int(parts[0])
    m = int(parts[1]) if len(parts) > 1 else 0
    return sign * (h * 60 + m)


def infer_home_offset(offsets):
    """
    Infer your home timezone offset (in minutes) from your own data.

    The offset you record most often is home. Somewhere that observes DST
    reports two offsets an hour apart across the year — standard time and
    summer time — so anything within 60 minutes of the mode also counts as
    home; see the caller. Returns None if there are no usable offsets.
    """
    clean = offsets.dropna()
    if clean.empty:
        return None
    return int(clean.mode().iloc[0])


def format_offset(minutes):
    """Render an offset in minutes as '+HH:MM' / '-HH:MM'."""
    sign = "+" if minutes >= 0 else "-"
    h, m = divmod(abs(int(minutes)), 60)
    return f"{sign}{h:02d}:{m:02d}"


print("=" * 60)
print("  WHOOP DATA ANALYSIS")
print("=" * 60)

# ---------------------------------------------------------------------------
# Strain -> next-day recovery
# ---------------------------------------------------------------------------
print("\n=== STRAIN -> NEXT DAY RECOVERY ===")
cycles_r = cycles[["id", "start", "score_strain"]].copy().dropna(subset=["score_strain"])
recovery_r = recovery[["cycle_id", "score_recovery_score"]].dropna()
merged = cycles_r.merge(recovery_r, left_on="id", right_on="cycle_id")
merged = merged.sort_values("start").reset_index(drop=True)
merged["next_day_recovery"] = merged["score_recovery_score"].shift(-1)
merged = merged.dropna(subset=["next_day_recovery"])
corr = merged["score_strain"].corr(merged["next_day_recovery"])
print(f"Strain -> next-day recovery correlation: {corr:.3f}")
high_strain = merged[merged["score_strain"] >= 14]["next_day_recovery"].mean()
low_strain = merged[merged["score_strain"] <= 7]["next_day_recovery"].mean()
print(f"Mean next-day recovery after high strain (>=14): {high_strain:.1f}%")
print(f"Mean next-day recovery after low strain (<=7): {low_strain:.1f}%")

# ---------------------------------------------------------------------------
# Top sport timing + next-day recovery
# ---------------------------------------------------------------------------
# The sport analyzed here is whichever one you log most often — it's read from
# your data rather than assumed.
print("\n=== TOP SPORT TIMING ===")
sport_counts = workouts["sport_name"].value_counts()

if sport_counts.empty:
    print("No workouts with a sport name — skipping.")
else:
    top_sport = sport_counts.idxmax()
    focus = workouts[workouts["sport_name"] == top_sport].copy()
    focus["offset_min"] = focus["timezone_offset"].apply(parse_offset_minutes)
    focus["local_start"] = focus["start"] + pd.to_timedelta(focus["offset_min"], unit="m")
    focus["local_hour"] = focus["local_start"].dt.hour
    focus["date"] = focus["local_start"].dt.date

    print(f"Most-logged sport: {top_sport} ({len(focus)} sessions)")
    print("Hour distribution:")
    print(focus["local_hour"].value_counts().sort_index())
    late = (focus["local_hour"] >= LATE_HOUR).sum()
    print(f"Starting {LATE_HOUR}:00 or later: {late} ({100 * late / len(focus):.1f}%)")

    cycles_r2 = cycles[["id", "date", "score_strain"]].copy()
    cycles_r2 = cycles_r2.merge(recovery_r, left_on="id", right_on="cycle_id", how="left")
    cycles_r2 = cycles_r2.sort_values("date").reset_index(drop=True)
    cycles_r2["next_day_recovery"] = cycles_r2["score_recovery_score"].shift(-1)

    focus_merged = focus[["date", "local_hour"]].merge(
        cycles_r2[["date", "next_day_recovery"]], on="date", how="left"
    )
    late_rec = focus_merged[focus_merged["local_hour"] >= LATE_HOUR]["next_day_recovery"].dropna()
    early_rec = focus_merged[focus_merged["local_hour"] < EARLY_HOUR]["next_day_recovery"].dropna()
    print(f"Next-day recovery after late {top_sport} (>={LATE_HOUR}:00, n={len(late_rec)}): {late_rec.mean():.1f}%")
    print(f"Next-day recovery after early {top_sport} (<{EARLY_HOUR}:00, n={len(early_rec)}): {early_rec.mean():.1f}%")

# ---------------------------------------------------------------------------
# Sleep debt
# ---------------------------------------------------------------------------
print("\n=== SLEEP DEBT ===")
main_sleep = sleep[sleep["nap"] == False].copy()
cap_val = 7668000
at_cap = (main_sleep["score_sleep_needed_need_from_sleep_debt_milli"] >= cap_val).sum()
total_scored = main_sleep["score_sleep_needed_need_from_sleep_debt_milli"].notna().sum()
print(f"Nights hitting sleep debt cap: {at_cap} out of {total_scored} ({100 * at_cap / total_scored:.1f}%)")
avg_debt = main_sleep["score_sleep_needed_need_from_sleep_debt_milli"].mean() / 3600000
print(f"Avg sleep debt: {avg_debt:.2f} hrs")

# ---------------------------------------------------------------------------
# Timezone / travel
# ---------------------------------------------------------------------------
# Home is inferred from your most common sleep timezone offset. Anything more
# than an hour away from it counts as travel; the one-hour window keeps a DST
# change at home from being reported as a trip.
print("\n=== TIMEZONE / TRAVEL ===")
sleep["offset_min"] = sleep["timezone_offset"].apply(parse_offset_minutes)
home_offset = infer_home_offset(sleep["offset_min"])

if home_offset is None:
    print("No timezone offsets in the sleep data — skipping.")
else:
    away = sleep[
        ((sleep["offset_min"] - home_offset).abs() > 60) & (sleep["nap"] == False)
    ]
    print(f"Home timezone offset: UTC{format_offset(home_offset)}")
    print("Sessions away from home:")
    print(away["timezone_offset"].value_counts())
    print(f"Total main sleep sessions away from home: {len(away)}")
    print(f"Away timezone offsets (minutes): {sorted(int(x) for x in away['offset_min'].unique())}")

# ---------------------------------------------------------------------------
# Same-day sport pairings
# ---------------------------------------------------------------------------
# Which two activities do you tend to stack on the same day? Counted from the
# data — no particular pair is assumed.
print("\n=== SAME-DAY SPORT PAIRINGS ===")
pair_days = Counter()
for _, day_sports in workouts.dropna(subset=["sport_name"]).groupby("date")["sport_name"]:
    for pair in combinations(sorted(set(day_sports)), 2):
        pair_days[pair] += 1

if not pair_days:
    print("No days with two or more different sports.")
else:
    print("Top pairs by number of shared days:")
    for (first, second), days in pair_days.most_common(5):
        print(f"  {first} + {second}: {days} days")

# ---------------------------------------------------------------------------
# Sleep efficiency distribution
# ---------------------------------------------------------------------------
print("\n=== SLEEP EFFICIENCY ===")
eff = main_sleep["score_sleep_efficiency_percentage"].dropna()
print(f"Mean: {eff.mean():.1f}%, Median: {eff.median():.1f}%")
print(f"Nights > 97%: {(eff > 97).sum()}")
print(f"Nights < 80%: {(eff < 80).sum()}")
print(f"Min: {eff.min():.1f}%, Max: {eff.max():.1f}%")

# ---------------------------------------------------------------------------
# Workout day of week
# ---------------------------------------------------------------------------
print("\n=== WORKOUT DOW ===")
workouts["offset_min"] = workouts["timezone_offset"].apply(parse_offset_minutes)
workouts["local_start"] = workouts["start"] + pd.to_timedelta(workouts["offset_min"], unit="m")
workouts["dow"] = workouts["local_start"].dt.day_name()
print(workouts["dow"].value_counts())

# ---------------------------------------------------------------------------
# HRV anomalies (high HRV but low recovery)
# ---------------------------------------------------------------------------
print("\n=== HRV ANOMALIES ===")
rec_anom = recovery[["cycle_id", "score_recovery_score", "score_hrv_rmssd_milli", "created_at"]].copy().dropna()
anomalies = rec_anom[(rec_anom["score_hrv_rmssd_milli"] > 100) & (rec_anom["score_recovery_score"] < 40)]
print(f"High HRV (>100ms) + Low recovery (<40%): {len(anomalies)} cases")
print(anomalies.sort_values("score_hrv_rmssd_milli", ascending=False).to_string())

# ---------------------------------------------------------------------------
# Resting heart rate extremes
# ---------------------------------------------------------------------------
print("\n=== RHR EXTREMES ===")
print(f"Max RHR: {recovery['score_resting_heart_rate'].max()}")
print(f"Min RHR: {recovery['score_resting_heart_rate'].min()}")
max_idx = recovery["score_resting_heart_rate"].idxmax()
print("Max RHR day:", recovery.loc[max_idx, ["created_at", "score_resting_heart_rate", "score_recovery_score", "score_hrv_rmssd_milli"]].to_string())

# ---------------------------------------------------------------------------
# Recovery by season
# ---------------------------------------------------------------------------
print("\n=== RECOVERY BY SEASON ===")
rec_month = recovery["created_at"].dt.month
summer = recovery[rec_month.isin([6, 7, 8])]["score_recovery_score"].dropna()
winter = recovery[rec_month.isin([12, 1, 2])]["score_recovery_score"].dropna()
print(f"Summer (Jun-Aug) mean recovery: {summer.mean():.1f}%")
print(f"Winter (Dec-Feb) mean recovery: {winter.mean():.1f}%")

# ---------------------------------------------------------------------------
# Sleep consistency
# ---------------------------------------------------------------------------
print("\n=== SLEEP CONSISTENCY ===")
cons = main_sleep["score_sleep_consistency_percentage"].dropna()
print(f"Mean consistency: {cons.mean():.1f}%")
print(f"Nights < 50% consistency: {(cons < 50).sum()} ({100 * (cons < 50).mean():.1f}%)")
print(f"Nights > 90% consistency: {(cons > 90).sum()} ({100 * (cons > 90).mean():.1f}%)")
print(f"Min: {cons.min():.1f}%, Max: {cons.max():.1f}%")

# ---------------------------------------------------------------------------
# Naps
# ---------------------------------------------------------------------------
print("\n=== NAPS ===")
naps = sleep[sleep["nap"] == True]
print(f"Total nap sessions: {len(naps)}")
nap_dur = (naps["score_stage_summary_total_in_bed_time_milli"] / 3600000).dropna()
print(f"Avg nap duration: {nap_dur.mean() * 60:.0f} min, Max: {nap_dur.max() * 60:.0f} min")

# ---------------------------------------------------------------------------
# Sport distribution
# ---------------------------------------------------------------------------
print("\n=== SPORT DISTRIBUTION ===")
total = len(workouts)
print(sport_counts.head(15))
if total:
    print("Top 3 as % of total:")
    for name, count in sport_counts.head(3).items():
        print(f"  {name}: {100 * count / total:.1f}%")

# ---------------------------------------------------------------------------
# Sleep needed vs actual
# ---------------------------------------------------------------------------
print("\n=== SLEEP NEEDED vs ACTUAL ===")
main_sleep["total_sleep_hrs"] = main_sleep["score_stage_summary_total_in_bed_time_milli"].apply(
    lambda x: x / 3600000 if pd.notna(x) else np.nan
) - main_sleep["score_stage_summary_total_awake_time_milli"].apply(
    lambda x: x / 3600000 if pd.notna(x) else np.nan
)
main_sleep["baseline_needed_hrs"] = main_sleep["score_sleep_needed_baseline_milli"] / 3600000
print(f"Avg baseline sleep needed: {main_sleep['baseline_needed_hrs'].mean():.2f} hrs")
print(f"Avg actual sleep: {main_sleep['total_sleep_hrs'].mean():.2f} hrs")

# ---------------------------------------------------------------------------
# Skin temperature spike vs future recovery
# ---------------------------------------------------------------------------
print("\n=== Skin temp SPIKE vs future recovery ===")
rs = recovery.sort_values("date").reset_index(drop=True)
rs["skin_baseline"] = rs["score_skin_temp_celsius"].rolling(14, min_periods=3).median()
rs["skin_dev"] = rs["score_skin_temp_celsius"] - rs["skin_baseline"]
for lag in [0, 1, 2, 3]:
    rs[f"rec_lag_{lag}"] = rs["score_recovery_score"].shift(-lag)
spikes = rs[rs["skin_dev"] > 0.5].dropna(subset=["rec_lag_3"])
normal = rs[rs["skin_dev"].abs() <= 0.3].dropna(subset=["rec_lag_3"])
print(f"After skin-temp spike (>0.5C above 14d baseline), n={len(spikes)}")
for lag in [0, 1, 2, 3]:
    print(f"  T+{lag}: {spikes[f'rec_lag_{lag}'].mean():.1f}  (baseline {normal[f'rec_lag_{lag}'].mean():.1f})")

# ---------------------------------------------------------------------------
# Respiratory rate spike vs future recovery
# ---------------------------------------------------------------------------
print("\n=== Resp rate SPIKE vs future recovery ===")
sl_main = sleep[sleep["nap"] == False][["date", "score_respiratory_rate"]]
m = recovery.merge(sl_main, on="date").sort_values("date").reset_index(drop=True)
m["rr_baseline"] = m["score_respiratory_rate"].rolling(14, min_periods=3).median()
m["rr_dev"] = m["score_respiratory_rate"] - m["rr_baseline"]
for lag in [0, 1, 2, 3]:
    m[f"rec_lag_{lag}"] = m["score_recovery_score"].shift(-lag)
rr_high = m[m["rr_dev"] > 0.5].dropna(subset=["rec_lag_2"])
rr_norm = m[m["rr_dev"].abs() <= 0.2].dropna(subset=["rec_lag_2"])
print(f"After RR spike (>0.5/min above baseline), n={len(rr_high)}")
for lag in [0, 1, 2, 3]:
    print(f"  T+{lag}: {rr_high[f'rec_lag_{lag}'].mean():.1f}  (baseline {rr_norm[f'rec_lag_{lag}'].mean():.1f})")

# ---------------------------------------------------------------------------
# Recovery crashes (<30%) — what predicts them?
# ---------------------------------------------------------------------------
m2 = recovery.merge(sleep[sleep["nap"] == False][["date", "score_respiratory_rate"]], on="date").sort_values("date").reset_index(drop=True)
m2 = m2.merge(cycles[["date", "score_strain"]], on="date", how="left")
crashes = m2[m2["score_recovery_score"] < 30].index.tolist()
print(f"\n=== Recovery CRASHES (<30%): {len(crashes)} ===")
if crashes:
    prior = m2.iloc[[i - 1 for i in crashes if i > 0]]
    baseline = m2[m2["score_recovery_score"] >= 50]
    print("Day BEFORE crash vs baseline:")
    print(f"  Strain: {prior['score_strain'].mean():.1f}  vs {baseline['score_strain'].mean():.1f}")
    print(f"  Recovery: {prior['score_recovery_score'].mean():.1f}  vs {baseline['score_recovery_score'].mean():.1f}")
    print(f"  Skin temp: {prior['score_skin_temp_celsius'].mean():.2f}  vs {baseline['score_skin_temp_celsius'].mean():.2f}")
    print(f"  Resp rate: {prior['score_respiratory_rate'].mean():.2f}  vs {baseline['score_respiratory_rate'].mean():.2f}")
    print(f"  RHR: {prior['score_resting_heart_rate'].mean():.1f}  vs {baseline['score_resting_heart_rate'].mean():.1f}")

# ---------------------------------------------------------------------------
# Days since last real workout (strain>=8) vs recovery
# ---------------------------------------------------------------------------
print("\n=== Days since last real workout (strain>=8) vs recovery ===")
wo_real = workouts[workouts["score_strain"] >= 8]
wo_dates = sorted(set(wo_real["date"]))


def days_since(d):
    past = [x for x in wo_dates if x < d]
    if not past:
        return None
    return (d - past[-1]).days


rs["days_since_wo"] = rs["date"].map(days_since)
print(rs.groupby("days_since_wo")["score_recovery_score"].agg(["mean", "count"]).round(1).head(12))

# ---------------------------------------------------------------------------
# All-time extremes
# ---------------------------------------------------------------------------
print("\n=== Hottest 5 nights ===")
print(recovery.nlargest(5, "score_skin_temp_celsius")[["date", "score_skin_temp_celsius", "score_recovery_score", "score_hrv_rmssd_milli"]].to_string(index=False))
print("\n=== Coldest 5 nights ===")
print(recovery.nsmallest(5, "score_skin_temp_celsius")[["date", "score_skin_temp_celsius", "score_recovery_score", "score_hrv_rmssd_milli"]].to_string(index=False))

# ---------------------------------------------------------------------------
# Sleep efficiency (binned) vs recovery
# ---------------------------------------------------------------------------
nightly = sleep[sleep["nap"] == False].copy()
nm2 = nightly.merge(recovery[["date", "score_recovery_score"]], on="date")
nm2["eff_b"] = pd.cut(nm2["score_sleep_efficiency_percentage"], bins=[0, 80, 85, 90, 95, 100])
print("\n=== Sleep efficiency vs recovery ===")
print(nm2.groupby("eff_b", observed=True)["score_recovery_score"].agg(["mean", "count"]).round(1))

# ---------------------------------------------------------------------------
# Best / worst recovery days
# ---------------------------------------------------------------------------
print("\n=== Best 3 recovery days ever ===")
print(recovery.nlargest(3, "score_recovery_score")[["date", "score_recovery_score", "score_hrv_rmssd_milli", "score_resting_heart_rate", "score_skin_temp_celsius"]].to_string(index=False))
print("\n=== Worst 3 recovery days ever ===")
print(recovery.nsmallest(3, "score_recovery_score")[["date", "score_recovery_score", "score_hrv_rmssd_milli", "score_resting_heart_rate", "score_skin_temp_celsius"]].to_string(index=False))

# ---------------------------------------------------------------------------
# Recovery autocorrelation — is there a hidden cycle?
# ---------------------------------------------------------------------------
print("\n=== Recovery autocorrelation ===")
rs3 = recovery.sort_values("date")["score_recovery_score"]
for lag in [1, 2, 3, 4, 5, 6, 7, 8, 14, 21, 28]:
    print(f"  lag {lag:>2}d: r={rs3.autocorr(lag=lag):.3f}")

# ---------------------------------------------------------------------------
# Bedtime precision vs recovery
# ---------------------------------------------------------------------------
nightly["bt_norm"] = nightly["start_dt"].apply(lambda dt: dt.hour + dt.minute / 60 + (24 if dt.hour < 12 else 0))
nm4 = nightly.merge(recovery[["date", "score_recovery_score"]], on="date")
nm4["bt_30"] = (nm4["bt_norm"] * 2).round() / 2
print("\n=== Bedtime (30-min) vs recovery (n>=8) ===")
print(nm4.groupby("bt_30")["score_recovery_score"].agg(["mean", "count"]).query("count>=8").round(1).sort_index())

# ---------------------------------------------------------------------------
# Best / worst day of month
# ---------------------------------------------------------------------------
recovery["dom"] = pd.to_datetime(recovery["date"]).dt.day
print("\n=== Best/Worst day of month ===")
dm = recovery.groupby("dom")["score_recovery_score"].agg(["mean", "count"]).round(1)
print("Top 5:")
print(dm.nlargest(5, "mean"))
print("Bottom 5:")
print(dm.nsmallest(5, "mean"))

# ---------------------------------------------------------------------------
# Monthly recovery trend
# ---------------------------------------------------------------------------
recovery["month"] = pd.to_datetime(recovery["date"]).dt.to_period("M")
print("\n=== Monthly recovery trend ===")
print(recovery.groupby("month")["score_recovery_score"].agg(["mean", "count"]).round(1).tail(20))

# ---------------------------------------------------------------------------
# REM % of total time-in-bed vs recovery + HRV
# ---------------------------------------------------------------------------
nightly["rem_pct"] = nightly["score_stage_summary_total_rem_sleep_time_milli"] / nightly["score_stage_summary_total_in_bed_time_milli"] * 100
nm5 = nightly.merge(recovery[["date", "score_recovery_score", "score_hrv_rmssd_milli"]], on="date")
nm5["rem_b"] = pd.cut(nm5["rem_pct"], bins=[0, 15, 20, 23, 26, 40])
print("\n=== REM % of total time-in-bed vs recovery + HRV ===")
print(nm5.groupby("rem_b", observed=True)[["score_recovery_score", "score_hrv_rmssd_milli"]].agg(["mean", "count"]).round(1))

# ---------------------------------------------------------------------------
# Slow-wave (deep) sleep % vs recovery + HRV
# ---------------------------------------------------------------------------
nightly["sws_pct"] = nightly["score_stage_summary_total_slow_wave_sleep_time_milli"] / nightly["score_stage_summary_total_in_bed_time_milli"] * 100
nm6 = nightly.merge(recovery[["date", "score_recovery_score", "score_hrv_rmssd_milli"]], on="date")
nm6["sws_b"] = pd.cut(nm6["sws_pct"], bins=[0, 10, 15, 20, 25, 40])
print("\n=== SWS (deep) % of total vs recovery ===")
print(nm6.groupby("sws_b", observed=True)[["score_recovery_score", "score_hrv_rmssd_milli"]].agg(["mean", "count"]).round(1))

# ---------------------------------------------------------------------------
# Sleep cycle count vs recovery
# ---------------------------------------------------------------------------
nightly["cyc_count"] = nightly["score_stage_summary_sleep_cycle_count"]
nm7 = nightly.merge(recovery[["date", "score_recovery_score"]], on="date")
print("\n=== Sleep cycle count vs recovery ===")
print(nm7.groupby("cyc_count")["score_recovery_score"].agg(["mean", "count"]).round(1))
