import json, datetime, requests, akshare as ak
from datetime import datetime, timezone

def fetch_danjuan_valuations():
    """从蛋卷公开接口抓取所有指数估值，返回 {code: {...}}"""
    url = "https://danjuanfunds.com/djapi/index_eva/dj"
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Referer": "https://danjuanfunds.com/",
    }
    resp = requests.get(url, headers=headers, timeout=15)
    items = resp.json().get("data", {}).get("items", [])
    result = {}
    for it in items:
        code = it.get("index_code", "")
        result[code] = {
            "pe": it.get("pe"),
            "pe_pct": it.get("pe_percentile"),   # 0–1
            "pb_pct": it.get("pb_percentile"),
            "dividend_yield": it.get("yeild"),
            "date": it.get("date"),
        }
    return result
    
def fetch_fund_nav(fund_code):
    df = None
    for args in [(fund_code, "单位净值走势"), (fund_code, "单位净值走势")]:
        try:
            df = ak.fund_open_fund_info_em(*args) if len(args) == 2 else ak.fund_open_fund_info_em(symbol=args[0], indicator=args[1])
            if df is not None and not df.empty:
                break
        except Exception:
            continue
    if df is None or df.empty:
        return []
    df = df.tail(80)
    return [(str(r["净值日期"]), float(r["单位净值"])) for _, r in df.iterrows()]

def nav_on_or_before(nav_pairs, target_date):
    """在净值序列中找到 target_date 当天或之前最近的一条"""
    candidates = [(d, v) for d, v in nav_pairs if d <= target_date]
    return candidates[-1] if candidates else (None, None)

def backfill_history(fund_codes, weeks=2):
    """拉取三只基金净值，按周五对齐，补出最近 N 周的历史动量记录"""
    from datetime import datetime, timedelta
    
    all_navs = {code: fetch_fund_nav(code) for code in fund_codes}
    records = []
    today = datetime.utcnow().date()
    
    for i in range(weeks, 0, -1):
        target = today - timedelta(weeks=i)
        # 对齐到最近的周五
        target -= timedelta(days=(target.weekday() - 4) % 7)
        date_str = target.strftime("%Y-%m-%d")
        
        rec = {"date": date_str}
        for code, label in [("110017", "efund_m60"), ("008163", "spcl_m60"), ("007466", "h30269_etf_m60")]:
            pairs = all_navs.get(code, [])
            _, nav_at = nav_on_or_before(pairs, date_str)
            # 找 target 之前第 60 个交易日的净值
            idx = next((j for j, (d, _) in enumerate(pairs) if d >= date_str), None)
            if idx is not None and idx >= 60:
                rec[label] = pairs[idx][1] / pairs[idx - 60][1] - 1
            else:
                rec[label] = None
        
        # 估值分位历史：蛋卷接口不提供时间序列，留 None
        rec["h30269_pe_pct"] = None
        rec["h30269_pb_pct"] = None
        rec["h30269_dividend_yield"] = None
        records.append(rec)
    
    return records

def compute_momentum(prices, lookback=60):
    """简单动量：最新价 / N日前价格 - 1"""
    if len(prices) < lookback + 1:
        return None
    return prices[-1] / prices[-lookback - 1] - 1

def fund_block(fund_code):
    """取单只基金净值并计算 20/60 日动量"""
    nav_pairs = fetch_fund_nav(fund_code)
    navs = [p[1] for p in nav_pairs]
    return {
        "latest_nav": navs[-1] if navs else None,
        "nav_date": nav_pairs[-1][0] if nav_pairs else None,
        "momentum_20d": compute_momentum(navs, 20),
        "momentum_60d": compute_momentum(navs, 60),
    }

def main():
    valuations = fetch_danjuan_valuations()

    # 中证红利低波：蛋卷代码 CSIH30269
    csi = valuations.get("CSIH30269", {})

    # 标普红利低波50：蛋卷不覆盖，用 008163 净值动量做趋势代理
    spcl_fund = fund_block("008163")

    # 易方达增强回报A + 中证红利低波联接基金净值
    efund = fund_block("110017")
    h30269_etf = fund_block("007466")

    snapshot = {
        "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        # 键名与 index.html 保持一致：h30269
        "h30269": {
            "pe_pct": csi.get("pe_pct"),
            "pb_pct": csi.get("pb_pct"),
            "dividend_yield": csi.get("dividend_yield"),
        },
        "spcl": {
            "covered": False,   # 免费估值源不覆盖标普指数
            "pe_pct": None,
            "pb_pct": None,
            "dividend_yield": None,
            "proxy_momentum_60d": spcl_fund.get("momentum_60d"),
        },
        "efund": efund,
        # 两只联接基金净值数据，方便页面后续扩展
        "spcl_etf": spcl_fund,
        "h30269_etf": h30269_etf,
    }

    # 读取旧快照的 history，追加本周，保留最近12周
    history = []
    try:
        with open("snapshot.json", "r", encoding="utf-8") as f:
            old = json.load(f)
            history = old.get("history", [])
    except Exception:
        pass

    # 回填上上周、上周（如果历史里还没有这两周）
    existing_dates = {h["date"] for h in history}
    backfill = backfill_history(["110017", "008163", "007466"], weeks=2)
    for rec in backfill:
        if rec["date"] not in existing_dates:
            history.insert(0, rec)
            
    history.append({
        "date": snapshot["generated_at"][:10],
        "h30269_pe_pct": snapshot["h30269"]["pe_pct"],
        "h30269_pb_pct": snapshot["h30269"]["pb_pct"],
        "h30269_dividend_yield": snapshot["h30269"]["dividend_yield"],
        "efund_m60": snapshot["efund"]["momentum_60d"],
        "spcl_m60": snapshot["spcl_etf"]["momentum_60d"],
        "h30269_etf_m60": snapshot["h30269_etf"]["momentum_60d"],
    })
    snapshot["history"] = history[-12:]

    with open("snapshot.json", "w", encoding="utf-8") as f:
        json.dump(snapshot, f, ensure_ascii=False, indent=2)

if __name__ == "__main__":
    main()
