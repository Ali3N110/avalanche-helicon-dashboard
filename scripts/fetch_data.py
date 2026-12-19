#!/usr/bin/env python3
"""Fetch Avalanche data for the Helicon dashboard and write data/data.json.

Sources (all public, no API key):
  - Avalanche Builder Hub stats API (build.avax.network/api/...): daily C-Chain and
    Primary Network series, and the validator-voted gas price floor.
  - Avalanche P-Chain RPC (api.avax.network/ext/bc/P): live validator snapshot.
  - Avalanche C-Chain RPC (api.avax.network/ext/bc/C/rpc): current gas price.

If a source fails, the previous data.json is kept and the script exits non-zero,
so the published page never shows a half-built file.
"""
import csv
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")
OUT = os.path.join(DATA_DIR, "data.json")
SNAP_CSV = os.path.join(DATA_DIR, "validator_snapshots.csv")

HUB = "https://build.avax.network/api"
P_RPC = "https://api.avax.network/ext/bc/P"
C_RPC = "https://api.avax.network/ext/bc/C/rpc"
PRIMARY_SUBNET = "11111111111111111111111111111111LpoYY"

HELICON = datetime(2026, 9, 22, 15, 0, tzinfo=timezone.utc)
ACP285_DAYS = 90
ACP285_START, ACP285_END = 10.0, 7.5
SERIES_START = "2026-06-01"
NAVAX = 1e9
UA = "Mozilla/5.0 (compatible; avalanche-helicon-dashboard; +https://github.com/Ali3N110)"


def http(url, body=None, tries=4):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"User-Agent": UA, "Accept": "application/json"}
    if data:
        headers["Content-Type"] = "application/json"
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode())
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(3 * (i + 1))
    raise RuntimeError(f"request failed: {url}: {last}")


def rpc(url, method, params=None):
    j = http(url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params if params is not None else {}})
    if "error" in j:
        raise RuntimeError(f"{method}: {j['error']}")
    return j["result"]


def to_map(series):
    """Builder Hub returns {'data': [{'date','value','timestamp'}]} newest first."""
    rows = series["data"] if isinstance(series, dict) else series
    return {r["date"]: float(r["value"]) for r in rows if r.get("value") is not None}


def day_range(a, b):
    d = datetime.strptime(a, "%Y-%m-%d")
    e = datetime.strptime(b, "%Y-%m-%d")
    while d <= e:
        yield d.strftime("%Y-%m-%d")
        d += timedelta(days=1)


def window(m, a, b):
    vals = [m[d] for d in day_range(a, b) if d in m]
    return {"from": a, "to": b, "days": len(vals), "sum": sum(vals), "avg": (sum(vals) / len(vals)) if vals else None}


def last_full_window(m, n=30):
    end = max(m)
    start = (datetime.strptime(end, "%Y-%m-%d") - timedelta(days=n - 1)).strftime("%Y-%m-%d")
    return start, end


def main():
    now = datetime.now(timezone.utc)

    # 1. Daily series from Avalanche Builder Hub
    cs = http(f"{HUB}/chain-stats/43114?metrics=txCount,feesPaid,activeAddresses,gasUsed&timeRange=1y")
    pn = http(f"{HUB}/primary-network-stats?timeRange=all")
    gh = http(f"{HUB}/gas-history/43114?days=120")

    S = {
        "tx": to_map(cs["txCount"]),
        "fees": to_map(cs["feesPaid"]),
        "active": to_map(cs["activeAddresses"]),
        "gas": to_map(cs["gasUsed"]),
        "vc": to_map(pn["validator_count"]),
        "vw": {k: v / NAVAX for k, v in to_map(pn["validator_weight"]).items()},
        "dc": to_map(pn["delegator_count"]),
        "dw": {k: v / NAVAX for k, v in to_map(pn["delegator_weight"]).items()},
        "rewards": to_map(pn["daily_rewards"]),
    }
    for k, m in S.items():
        if len(m) < 60:
            raise RuntimeError(f"series {k} too short ({len(m)} days)")

    def series(keys, start=SERIES_START):
        end = max(max(S[k]) for k in keys)
        dates = list(day_range(start, end))
        return dates, {k: [S[k].get(d) for d in dates] for k in keys}

    c_dates, c_vals = series(["tx", "fees", "active", "gas"])
    p_dates, p_vals = series(["vc", "vw", "dc", "dw", "rewards"])

    floor_rows = sorted(gh["daily"], key=lambda r: r["d"])
    gas_floor = {
        "dates": [r["d"] for r in floor_rows],
        "floor": [r.get("floor", {}).get("floor") for r in floor_rows],
        "p50": [r.get("p50") for r in floor_rows],
        "p95": [r.get("p95") for r in floor_rows],
    }

    # 2. Before / after windows. Activation day (Sep 22) is split, so it is excluded.
    pre30, post30 = ("2026-08-23", "2026-09-21"), ("2026-09-23", "2026-10-22")
    pre7, post7 = ("2026-09-15", "2026-09-21"), ("2026-09-23", "2026-09-29")
    windows = {}
    for k in ["tx", "fees", "active", "vc", "vw", "dc", "dw"]:
        la, lb = last_full_window(S[k])
        windows[k] = {
            "pre7": window(S[k], *pre7), "post7": window(S[k], *post7),
            "pre30": window(S[k], *pre30), "post30": window(S[k], *post30),
            "latest30": window(S[k], la, lb),
        }
    fee_per_tx = {}
    for w in ["pre7", "post7", "pre30", "post30", "latest30"]:
        f, t = windows["fees"][w], windows["tx"][w]
        fee_per_tx[w] = (f["sum"] / t["sum"]) if t["sum"] and f["days"] == t["days"] else None

    # 3. Live validator snapshot from the P-Chain
    # The validator list and the total stake come from two calls, and the P-Chain can
    # move (or a different backend node can answer) between them. Retry until both
    # describe the same state; give up only if they never agree.
    for attempt in range(6):
        t_before = rpc(P_RPC, "platform.getTotalStake", {"subnetID": PRIMARY_SUBNET})
        vals = rpc(P_RPC, "platform.getCurrentValidators")["validators"]
        t_after = rpc(P_RPC, "platform.getTotalStake", {"subnetID": PRIMARY_SUBNET})
        summed = sum(int(v["weight"]) + int(v["delegatorWeight"]) for v in vals)
        if summed in (int(t_before["weight"]), int(t_after["weight"])):
            total = {"weight": str(summed)}
            break
        print(f"stake mismatch on attempt {attempt + 1} (diff {(summed - int(t_after['weight'])) / NAVAX:.2f} AVAX), retrying")
        time.sleep(15)
    else:
        raise RuntimeError("validator + delegated stake never matched platform.getTotalStake after 6 attempts")
    supply = rpc(P_RPC, "platform.getCurrentSupply")
    gas_price = int(rpc(C_RPC, "eth_gasPrice", []), 16) / 1e9

    def w(v):
        return int(v["weight"]) / NAVAX

    ar = [v for v in vals if "nextPeriod" in v]
    dur_days = lambda v: (int(v["endTime"]) - int(v["startTime"])) / 86400  # noqa: E731
    short = [v for v in vals if dur_days(v) < 14]
    uptimes = sorted(float(v["uptime"]) for v in vals)
    cycle = {"Exiting (period 0)": 0, "2-3 days": 0, "4-7 days": 0, "8-31 days": 0,
             "32-91 days": 0, "92-180 days": 0, "181-365 days": 0}
    for v in ar:
        d = int(v["nextPeriod"]) / 86400
        key = ("Exiting (period 0)" if d == 0 else "2-3 days" if d <= 3 else "4-7 days" if d <= 7 else
               "8-31 days" if d <= 31 else "32-91 days" if d <= 91 else "92-180 days" if d <= 180 else "181-365 days")
        cycle[key] += 1
    compound = {"0% (withdraw all)": 0, "1-99%": 0, "100% (restake all)": 0}
    for v in ar:
        p = int(v["autoCompoundRewardShares"]) / 1e4
        compound["0% (withdraw all)" if p == 0 else "100% (restake all)" if p >= 100 else "1-99%"] += 1
    terms = {"2-13 days": 0, "14-29 days": 0, "30-89 days": 0, "90-364 days": 0, "1 year (max)": 0}
    for v in vals:
        d = dur_days(v)
        terms["2-13 days" if d < 14 else "14-29 days" if d < 30 else "30-89 days" if d < 90 else
              "90-364 days" if d < 364.5 else "1 year (max)"] += 1

    elapsed = (now - HELICON).total_seconds() / 86400
    acp285_now = ACP285_END if elapsed >= ACP285_DAYS else ACP285_START - (ACP285_START - ACP285_END) * max(elapsed, 0) / ACP285_DAYS

    val_stake = sum(w(v) for v in vals)
    del_stake = sum(int(v["delegatorWeight"]) for v in vals) / NAVAX
    snapshot = {
        "taken_at": now.isoformat(timespec="seconds"),
        "validators": len(vals),
        "validator_stake": val_stake,
        "delegated_stake": del_stake,
        "delegations": sum(int(v["delegatorCount"]) for v in vals),
        "total_stake_rpc": int(total["weight"]) / NAVAX,
        "current_supply": int(supply["supply"]) / NAVAX,
        "autorenew": {
            "count": len(ar), "stake": sum(w(v) for v in ar),
            "cycle_buckets": cycle, "compound_buckets": compound,
        },
        "short_terms": {"count": len(short), "stake": sum(w(v) for v in short),
                        "autorenew": sum(1 for v in short if "nextPeriod" in v)},
        "term_buckets": terms,
        "min_term_hours": min(dur_days(v) for v in vals) * 24,
        "uptime": {"below_90": sum(1 for u in uptimes if u < 90), "below_80": sum(1 for u in uptimes if u < 80),
                   "median": uptimes[len(uptimes) // 2], "disconnected": sum(1 for v in vals if v.get("connected") is False)},
        "gas_price_now_navax": gas_price,
    }
    # Sanity checks before anything is written
    if abs(val_stake + del_stake - snapshot["total_stake_rpc"]) > 1:
        raise RuntimeError("validator + delegated stake does not match platform.getTotalStake")
    if not 300 < len(vals) < 3000:
        raise RuntimeError(f"unexpected validator count {len(vals)}")

    out = {
        "generated_at": now.isoformat(timespec="seconds"),
        "helicon": {"activation": HELICON.isoformat(), "acp285_end": (HELICON + timedelta(days=ACP285_DAYS)).isoformat(),
                    "acp285_rate_now": acp285_now},
        "cchain": {"dates": c_dates, **c_vals},
        "staking": {"dates": p_dates, **p_vals},
        "gas_floor": gas_floor,
        "windows": windows, "fee_per_tx": fee_per_tx,
        "snapshot": snapshot,
        "last_data_day": {"cchain": max(S["tx"]), "staking": max(S["vc"]), "rewards": max(S["rewards"]),
                          "gas_floor": gas_floor["dates"][-1]},
    }

    # Daily snapshot archive: one row per UTC day (re-runs on the same day overwrite it)
    row = {"date": now.strftime("%Y-%m-%d"), "validators": len(vals), "validator_stake": round(val_stake, 2),
           "delegated_stake": round(del_stake, 2), "autorenew_validators": len(ar),
           "autorenew_stake": round(snapshot["autorenew"]["stake"], 2), "terms_under_14d": len(short),
           "uptime_below_90": snapshot["uptime"]["below_90"], "gas_price_navax": round(gas_price, 4)}
    os.makedirs(DATA_DIR, exist_ok=True)
    rows = []
    if os.path.exists(SNAP_CSV):
        with open(SNAP_CSV) as f:
            rows = [r for r in csv.DictReader(f) if r["date"] != row["date"]]
    rows.append(row)
    with open(SNAP_CSV, "w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=list(row))
        wr.writeheader()
        wr.writerows(rows)
    out["snapshot_history"] = rows

    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = OUT + ".tmp"
    with open(tmp, "w") as f:
        json.dump(out, f, separators=(",", ":"))
    os.replace(tmp, OUT)

    print(f"ok: {len(vals)} validators, C-Chain data to {out['last_data_day']['cchain']}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
