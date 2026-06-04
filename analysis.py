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
from pathlib import Path

# WHOOP sport names and some printed output contain non-ASCII characters;
# force UTF-8 so the script prints cleanly on Windows terminals too.
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

import numpy as np
import pandas as pd

DATA_DIR = Path("whoop_data")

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
# Padel timing + next-day recovery
# ---------------------------------------------------------------------------
print("\n=== PADEL TIMING ===")
padel = workouts[workouts["sport_name"] == "padel"].copy()
padel["offset_min"] = padel["timezone_offset"].apply(parse_offset_minutes)
padel["local_start"] = padel["start"] + pd.to_timedelta(padel["offset_min"], unit="m")
padel["local_hour"] = padel["local_start"].dt.hour
padel["date"] = padel["local_start"].dt.date

print(f"Padel sessions: {len(padel)}")
print("Hour distribution:")
print(padel["local_hour"].value_counts().sort_index())
after_10pm = (padel["local_hour"] >= 22).sum()
if len(padel):
    print(f"After 10pm: {after_10pm} ({100 * after_10pm / len(padel):.1f}%)")

cycles["date"] = cycles["start"].dt.date
cycles_r2 = cycles[["id", "date", "score_strain"]].copy()
cycles_r2 = cycles_r2.merge(recovery_r, left_on="id", right_on="cycle_id", how="left")
cycles_r2 = cycles_r2.sort_values("date").reset_index(drop=True)
cycles_r2["next_day_recovery"] = cycles_r2["score_recovery_score"].shift(-1)

padel_merged = padel[["date", "local_hour"]].merge(
    cycles_r2[["date", "next_day_recovery"]], on="date", how="left"
)
late_padel_rec = padel_merged[padel_merged["local_hour"] >= 22]["next_day_recovery"].dropna()
early_padel_rec = padel_merged[padel_merged["local_hour"] < 20]["next_day_recovery"].dropna()
print(f"Next-day recovery after late padel (>=10pm, n={len(late_padel_rec)}): {late_padel_rec.mean():.1f}%")
print(f"Next-day recovery after early padel (<8pm, n={len(early_padel_rec)}): {early_padel_rec.mean():.1f}%")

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
# Travel periods (non-Montreal timezones)
# ---------------------------------------------------------------------------
print("\n=== TRAVEL PERIODS ===")
sleep["offset_min"] = sleep["timezone_offset"].apply(parse_offset_minutes)
non_montreal = sleep[~sleep["offset_min"].isin([-240, -300]) & (sleep["nap"] == False)]
print("Non-Montreal timezone sessions:")
print(non_montreal["timezone_offset"].value_counts())
print(f"Total non-Montreal main sleep sessions: {len(non_montreal)}")
travel_offsets = non_montreal["offset_min"].unique()
print(f"Travel timezone offsets (minutes): {sorted(travel_offsets)}")

# ---------------------------------------------------------------------------
# Sauna & ice-bath
# ---------------------------------------------------------------------------
print("\n=== SAUNA & ICE-BATH ===")
sauna = workouts[workouts["sport_name"] == "sauna"].copy()
ice_bath = workouts[workouts["sport_name"] == "ice-bath"].copy()
print(f"Sauna sessions: {len(sauna)}")
print(f"Ice-bath sessions: {len(ice_bath)}")
sauna["date"] = sauna["start"].dt.date
ice_bath["date"] = ice_bath["start"].dt.date
combo_days = len(set(sauna["date"]) & set(ice_bath["date"]))
print(f"Days with both sauna and ice-bath: {combo_days}")
if len(sauna):
    print(f"Ice-bath per sauna ratio: {len(ice_bath) / len(sauna):.2f}")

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
sports = workouts["sport_name"].value_counts()
total = len(workouts)
print(sports.head(15))
print(f"Top 3 as % of total: padel {100 * sports.get('padel', 0) / total:.1f}%, "
      f"weightlifting {100 * sports.get('weightlifting_msk', 0) / total:.1f}%, "
      f"sauna {100 * sports.get('sauna', 0) / total:.1f}%")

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
