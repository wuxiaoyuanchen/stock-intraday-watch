#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""开盘前参考：隔夜外围 + A股昨日大盘 + 个股昨日量价与公告新闻 → 偏多/中性/偏空的方向参考（非预测）。"""
import argparse
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import watch

US = ["usDJI", "usIXIC", "usINX"]
HK = ["hkHSI"]
CN = ["sh000001", "sz399001", "sz399006"]
A50_URL = "https://hq.sinajs.cn/list=hf_CHA50CFD"


def fetch_list(codes):
    quotes, _ = watch.fetch_quotes(codes)
    out = []
    for c in codes:
        q = quotes.get(c)
        if q:
            out.append({"symbol": c, "name": q["name"], "price": q["price"], "pct": q["pct"]})
    return out


def fetch_a50():
    try:
        req = urllib.request.Request(A50_URL, headers={"User-Agent": watch.UA,
                                                       "Referer": "https://finance.sina.com.cn/"})
        raw = urllib.request.urlopen(req, timeout=6).read().decode("gbk", errors="replace")
        body = raw.split('"')[1].split(",")
        price = float(body[0])
        prev = float(body[7])
        if prev <= 0:
            return None
        return {"name": "富时中国A50期货", "price": price, "pct": (price - prev) / prev * 100}
    except Exception as exc:
        print(f"[warn] A50 抓取失败：{type(exc).__name__} {exc}", flush=True)
        return None


def sign(v, th):
    if v >= th:
        return 1
    if v <= -th:
        return -1
    return 0


def limit_prices(code, prev_close):
    if code.startswith(("30", "68")):
        r = 0.20
    elif code.startswith(("4", "8", "9")):
        r = 0.30
    else:
        r = 0.10
    return round(prev_close * (1 + r) + 1e-9, 2), round(prev_close * (1 - r) + 1e-9, 2)


def pct_str(v):
    return f"{v:+.2f}%"


def main():
    ap = argparse.ArgumentParser(description="开盘前参考")
    ap.add_argument("--watchlist", default="stock-watch/watchlist.csv")
    ap.add_argument("--out", default="stock-watch")
    args = ap.parse_args()

    entries = watch.load_watchlist(args.watchlist)
    if not entries:
        print("[error] 清单里没有可用的股票代码", flush=True)
        return 2

    us = fetch_list(US)
    hk = fetch_list(HK)
    cn = fetch_list(CN)
    a50 = fetch_a50()

    outer = sum(sign(x["pct"], 0.3) for x in us) + sum(sign(x["pct"], 0.3) for x in hk)
    if a50:
        outer += sign(a50["pct"], 0.3)
    outer = max(-2, min(2, outer))
    idx = max(-2, min(2, sum(sign(x["pct"], 0.5) for x in cn)))

    now = watch.now_cn()
    quotes, _ = watch.fetch_quotes([e["symbol"] for e in entries])
    lines = []
    data = {"ts": now.strftime("%Y-%m-%d %H:%M:%S"), "outer": outer, "index": idx,
            "us": us, "hk": hk, "cn": cn, "a50": a50, "stocks": []}

    lines.append(f"[盘前参考] {data['ts']}  规则化参考，非预测，不构成投资建议")
    lines.append("隔夜外围：" + " | ".join(f"{x['name']} {pct_str(x['pct'])}" for x in us + hk)
                 + (f" | {a50['name']} {pct_str(a50['pct'])}" if a50 else ""))
    lines.append("A股昨收（或最近）：" + " | ".join(f"{x['name']} {x['price']:.2f} {pct_str(x['pct'])}" for x in cn))
    bias = "偏多" if outer + idx >= 2 else ("偏空" if outer + idx <= -2 else "中性")
    lines.append(f"外围分 {outer:+d} · 大盘分 {idx:+d} → 大盘环境倾向：{bias}")
    lines.append("=" * 60)

    for e in entries:
        q = quotes.get(e["symbol"])
        code = e["symbol"][2:]
        if q is None:
            lines.append(f"{e['name'] or code} {code}：无行情数据")
            continue
        name = q["name"] or e["name"]
        news = watch.fetch_news(code, name)
        f = watch.build_forecast(q, news, now)
        total = f["score"] + outer + idx
        verdict = "偏多" if total >= 2 else ("偏空" if total <= -2 else "中性")
        conf = "中" if abs(total) >= 4 and abs(q["pct"]) >= 1 else "低"
        up, dn = limit_prices(code, q["price"])
        recent = [x for x in news if x["time"] >= (now - watch.timedelta(hours=72)).strftime("%Y-%m-%d %H:%M")][:3]
        if not recent:
            recent = news[:3]
        lines.append(f"{name} {code}")
        lines.append(f"  最近收盘 {q['price']:.2f}（{pct_str(q['pct'])}），高 {q['high']:.2f} / 低 {q['low']:.2f}，"
                     f"量比 {q['vol_ratio']:.2f}，换手 {q['turnover']:.2f}%，振幅 {q['amplitude']:.2f}%")
        lines.append(f"  今日涨跌停估算：{up:.2f} / {dn:.2f}（按板块涨跌幅规则估算，未考虑 ST）")
        lines.append(f"  {f['window']}公告/新闻（情绪分 {f['newsScore']:+d}）：")
        for it in recent:
            tag = "利好" if it["sentiment"] > 0 else ("利空" if it["sentiment"] < 0 else "中性")
            lines.append(f"    {it['time']} [{it['kind']}·{tag}] {it['title'][:50]}")
        lines.append(f"  盘前参考：{verdict}（置信度 {conf}；综合分 {total:+d} = 个股 {f['score']:+d} + 外围 {outer:+d} + 大盘 {idx:+d}）")
        for r in f["reasons"]:
            lines.append(f"    - {r}")
        lines.append("")
        data["stocks"].append({"symbol": e["symbol"], "code": code, "name": name, "price": q["price"],
                               "pct": q["pct"], "high": q["high"], "low": q["low"],
                               "limit_up": up, "limit_down": dn, "verdict": verdict,
                               "confidence": conf, "score": total, "reasons": f["reasons"],
                               "news": recent})

    text = "\n".join(lines)
    os.makedirs(args.out, exist_ok=True)
    watch.atomic_write(os.path.join(args.out, "preopen.txt"), text + "\n")
    watch.atomic_write(os.path.join(args.out, "preopen.json"), json.dumps(data, ensure_ascii=False, indent=1))
    print(text, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
