import json
from datetime import datetime, timedelta, timezone

import requests

SNAPSHOT_PATH = "snapshot.json"
DANJUAN_URL = "https://danjuanfunds.com/djapi/index_eva/dj"
EASTMONEY_NAV_URL = "https://api.fund.eastmoney.com/f10/lsjz"
SHANGHAI = timezone(timedelta(hours=8))

FUNDS = [
    ("110017", "efund"),
    ("008163", "spcl_etf"),
    ("007466", "h30269_etf"),
]
NAV_HISTORY_FUNDS = [
    ("110017", "efund", "易方达增强回报A"),
    ("512890", "h30269", "中证红利低波ETF"),
    ("515450", "spcl", "标普红利低波50ETF"),
]
HISTORY_LABELS = [
    ("110017", "efund_m60"),
    ("008163", "spcl_m60"),
    ("007466", "h30269_etf_m60"),
]

HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Referer": "https://fund.eastmoney.com/",
}


def fetch_danjuan_valuations():
    resp = requests.get(
        DANJUAN_URL,
        headers={"User-Agent": HEADERS["User-Agent"], "Referer": "https://danjuanfunds.com/"},
        timeout=20,
    )
    resp.raise_for_status()
    items = resp.json().get("data", {}).get("items", [])
    result = {}
    for item in items:
        code = item.get("index_code", "")
        ts = item.get("ts")
        valuation_date = None
        if ts:
            valuation_date = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).astimezone(SHANGHAI).date().isoformat()
        result[code] = {
            "pe": item.get("pe"),
            "pe_pct": item.get("pe_percentile"),
            "pb": item.get("pb"),
            "pb_pct": item.get("pb_percentile"),
            "dividend_yield": item.get("yeild"),
            "date": valuation_date,
        }
    return result


def fetch_fund_nav(fund_code, min_records=100, max_pages=6):
    nav_pairs = []
    for page in range(1, max_pages + 1):
        resp = requests.get(
            EASTMONEY_NAV_URL,
            params={"fundCode": fund_code, "pageIndex": page, "pageSize": 20},
            headers=HEADERS,
            timeout=20,
        )
        resp.raise_for_status()
        payload = resp.json()
        if str(payload.get("ErrCode")) != "0":
            raise RuntimeError(f"Eastmoney NAV error for {fund_code}: {payload.get('ErrMsg')}")
        rows = payload.get("Data", {}).get("LSJZList", [])
        if not rows:
            break
        for row in rows:
            date = row.get("FSRQ")
            nav = row.get("DWJZ")
            if date and nav not in (None, ""):
                nav_pairs.append((str(date), float(nav)))
        if len(nav_pairs) >= min_records:
            break
    nav_pairs.sort(key=lambda pair: pair[0])
    return nav_pairs


def compute_momentum(prices, lookback=60):
    if len(prices) < lookback + 1:
        return None
    return prices[-1] / prices[-lookback - 1] - 1


def build_fund_block(nav_pairs):
    navs = [value for _, value in nav_pairs]
    return {
        "latest_nav": navs[-1] if navs else None,
        "nav_date": nav_pairs[-1][0] if nav_pairs else None,
        "momentum_20d": compute_momentum(navs, 20),
        "momentum_60d": compute_momentum(navs, 60),
    }


def build_nav_history_24m(nav_pairs, days=730):
    if not nav_pairs:
        return []
    end_date = datetime.strptime(nav_pairs[-1][0], "%Y-%m-%d").date()
    start_date = end_date - timedelta(days=days)
    return [
        {"date": date, "nav": nav}
        for date, nav in nav_pairs
        if date >= start_date.isoformat()
    ]


def backfill_history(navs_by_code, weeks=104):
    records = []
    nav_dates = [date for pairs in navs_by_code.values() for date, _ in pairs]
    if not nav_dates:
        return records
    latest = datetime.strptime(max(nav_dates), "%Y-%m-%d").date()
    latest -= timedelta(days=(latest.weekday() - 4) % 7)
    for i in range(weeks, -1, -1):
        target = latest - timedelta(weeks=i)
        date_str = target.strftime("%Y-%m-%d")
        rec = {"date": date_str}
        for code, label in HISTORY_LABELS:
            pairs = navs_by_code.get(code, [])
            idx = next((j for j, (d, _) in enumerate(pairs) if d >= date_str), None)
            rec[label] = pairs[idx][1] / pairs[idx - 60][1] - 1 if idx is not None and idx >= 60 else None
        records.append(rec)
    return records


def upsert_history(history, records, limit=105):
    by_date = {}
    for rec in history:
        if rec.get("date"):
            by_date[rec["date"]] = dict(rec)
    for rec in records:
        if rec.get("date"):
            by_date.setdefault(rec["date"], {}).update(rec)
    return [by_date[date] for date in sorted(by_date)][-limit:]


def load_previous_snapshot():
    try:
        with open(SNAPSHOT_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}


def main():
    previous = load_previous_snapshot()
    warnings = []

    try:
        valuations = fetch_danjuan_valuations()
        csi = valuations.get("CSIH30269")
        if not csi:
            raise ValueError("Danjuan response does not contain CSIH30269")
        valuation_status = "ok"
    except Exception as exc:
        csi = previous.get("h30269", {})
        valuation_status = "cache"
        warnings.append(f"蛋卷估值获取失败，使用旧快照：{exc}")

    navs_by_code = {}
    fund_blocks = {}
    nav_status = {}
    for code, key in FUNDS:
        try:
            navs_by_code[code] = fetch_fund_nav(code, min_records=600, max_pages=32)
            nav_status[code] = {"status": "ok", "records": len(navs_by_code[code])}
        except Exception as exc:
            navs_by_code[code] = []
            nav_status[code] = {"status": "error", "records": 0}
            warnings.append(f"{code} 净值获取失败：{exc}")
        block = build_fund_block(navs_by_code[code])
        if block["latest_nav"] is None and previous.get(key):
            block = previous[key]
            nav_status[code]["status"] = "cache"
            warnings.append(f"{code} 净值使用旧快照")
        fund_blocks[key] = block

    nav_history = {}
    for code, key, name in NAV_HISTORY_FUNDS:
        try:
            nav_pairs = navs_by_code.get(code) or fetch_fund_nav(code, min_records=600, max_pages=32)
            navs_by_code[code] = nav_pairs
            nav_status[code] = {"status": "ok", "records": len(nav_pairs)}
            series = build_nav_history_24m(nav_pairs)
            if len(series) < 2:
                raise ValueError("NAV history has fewer than two valid records")
        except Exception as exc:
            nav_status[code] = {"status": "error", "records": 0}
            series = previous.get("etf_nav_history", {}).get(key, {}).get("series", [])
            if series:
                nav_status[code]["status"] = "cache"
            warnings.append(f"{code} 净值历史获取失败：{exc}")
        nav_history[key] = {"code": code, "name": name, "series": series}

    generated_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    snapshot = {
        "generated_at": generated_at,
        "h30269": {
            "pe_pct": csi.get("pe_pct"),
            "pb_pct": csi.get("pb_pct"),
            "dividend_yield": csi.get("dividend_yield"),
            "valuation_date": csi.get("date"),
        },
        "asset_valuations": {
            "efund": {
                "covered": False,
                "pe_pct": None,
                "pb_pct": None,
                "dividend_yield": None,
            },
            "spcl": {
                "covered": False,
                "pe_pct": None,
                "pb_pct": None,
                "dividend_yield": None,
            },
            "h30269": {
                "covered": True,
                "pe_pct": csi.get("pe_pct"),
                "pb_pct": csi.get("pb_pct"),
                "dividend_yield": csi.get("dividend_yield"),
                "valuation_date": csi.get("date"),
            },
        },
        "spcl": {
            "covered": False,
            "pe_pct": None,
            "pb_pct": None,
            "dividend_yield": None,
            "proxy_momentum_60d": fund_blocks["spcl_etf"].get("momentum_60d"),
        },
        "efund": fund_blocks["efund"],
        "spcl_etf": fund_blocks["spcl_etf"],
        "h30269_etf": fund_blocks["h30269_etf"],
        "etf_nav_history": nav_history,
        "data_sources": {
            "valuation": {
                "provider": "danjuan",
                "status": valuation_status,
                "date": csi.get("date"),
            },
            "nav": {
                "provider": "eastmoney",
                "funds": nav_status,
            },
        },
        "warnings": warnings,
    }

    history = previous.get("history", [])
    backfill = backfill_history(navs_by_code, weeks=104)
    current = {
        "date": datetime.now(SHANGHAI).date().isoformat(),
        "h30269_pe_pct": snapshot["h30269"]["pe_pct"],
        "h30269_pb_pct": snapshot["h30269"]["pb_pct"],
        "h30269_dividend_yield": snapshot["h30269"]["dividend_yield"],
        "efund_pe_pct": None,
        "efund_pb_pct": None,
        "spcl_pe_pct": None,
        "spcl_pb_pct": None,
        "efund_m60": snapshot["efund"]["momentum_60d"],
        "spcl_m60": snapshot["spcl_etf"]["momentum_60d"],
        "h30269_etf_m60": snapshot["h30269_etf"]["momentum_60d"],
    }
    snapshot["history"] = upsert_history(history, backfill + [current])

    with open(SNAPSHOT_PATH, "w", encoding="utf-8") as f:
        json.dump(snapshot, f, ensure_ascii=False, indent=2)

    print(f"snapshot updated: {generated_at}; history={len(snapshot['history'])}; warnings={len(warnings)}")


if __name__ == "__main__":
    main()
