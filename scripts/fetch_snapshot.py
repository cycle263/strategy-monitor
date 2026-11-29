import json, datetime, requests, akshare as ak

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
            "pe_pct": it.get("pe_percentile"),   # 0–1，0 表示缺失
            "pb_pct": it.get("pb_percentile"),
            "dividend_yield": it.get("yeild"),
            "date": it.get("date"),
        }
    return result

def fetch_fund_nav(fund_code):
    """用 AKShare 获取基金近期净值，返回 [(date, nav), ...]"""
    df = ak.fund_open_fund_info_em(symbol=fund_code, indicator="单位净值走势")
    df = df.tail(80)  # 约 4 个月交易日，足够算 60 日动量
    return [(str(r["净值日期"]), float(r["单位净值"])) for _, r in df.iterrows()]

def compute_momentum(prices, lookback=60):
    """简单动量：最新价 / N日前价格 - 1"""
    if len(prices) < lookback + 1:
        return None
    return prices[-1] / prices[-lookback - 1] - 1

def main():
    valuations = fetch_danjuan_valuations()

    # 中证红利低波 CSIH30269
    CSIH30269 = valuations.get("CSIH30269", {})

    # 标普红利低波50：先尝试蛋卷，取不到就降级
    spcl = valuations.get("SPCLLHCP.SPI") or valuations.get("SPCLLHCP") or {}
    spcl_covered = bool(spcl.get("pe_pct") or spcl.get("pb_pct"))

    # 易方达增强回报A 净值动量
    nav_pairs = fetch_fund_nav("110017")
    navs = [p[1] for p in nav_pairs]
    nav_momentum_20 = compute_momentum(navs, 20)
    nav_momentum_60 = compute_momentum(navs, 60)

    snapshot = {
        "generated_at": datetime.datetime.utcnow().isoformat() + "Z",
        "CSIH30269": {
            "pe_pct": CSIH30269.get("pe_pct"),
            "pb_pct": CSIH30269.get("pb_pct"),
            "dividend_yield": CSIH30269.get("dividend_yield"),
        },
        "spcl": {
            "covered": spcl_covered,
            "pe_pct": spcl.get("pe_pct") if spcl_covered else None,
            "pb_pct": spcl.get("pb_pct") if spcl_covered else None,
            "dividend_yield": spcl.get("dividend_yield"),
        },
        "efund": {
            "latest_nav": navs[-1] if navs else None,
            "nav_date": nav_pairs[-1][0] if nav_pairs else None,
            "momentum_20d": nav_momentum_20,
            "momentum_60d": nav_momentum_60,
        },
    }

    with open("snapshot.json", "w", encoding="utf-8") as f:
        json.dump(snapshot, f, ensure_ascii=False, indent=2)

if __name__ == "__main__":
    main()
