#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""A股盘中盯盘轮询脚本：每 N 秒抓一次实时行情，写快照与面板，判定异动。"""
import argparse
import json
import os
import re
import shutil
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

CN_TZ = timezone(timedelta(hours=8))
QUOTE_URL = "https://qt.gtimg.cn/q={}"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120 Safari/537.36")

SAMPLE_WATCHLIST = """# 自选股清单：每行一只，列：代码,名称,涨跌幅提醒%,急变提醒%
# 后三列可省略（默认：涨跌幅 ±3%、1 分钟急变 ±1%）
# 代码可写 6 位数字（600519）或带市场前缀（sh600519 / sz000001 / bj830799）
600519,贵州茅台,3,1
000001,平安银行,3,1
300750,宁德时代,5,1.5
"""

NEWS_REFRESH = 60  # 新闻/公告刷新间隔（秒）
MINUTE_URL = "https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={}"
MINUTE_REFRESH = 60  # 当日分时刷新间隔（秒）
KLINE_REFRESH = 300  # 日K / MACD、KDJ 刷新间隔（秒）
TICKS_N = 30  # 逐笔成交保留条数
BULL_WORDS = ("预增", "扭亏", "回购", "增持", "中标", "签约", "签订", "获批", "批准", "注册",
              "突破", "新高", "涨停", "上调", "增长", "盈利", "分红", "股权激励", "战略合作",
              "合资", "投产", "扩产", "交付", "订单", "专利", "补贴", "超预期", "量产", "落地",
              "反弹", "走强", "净流入", "涨超", "高开")
BEAR_WORDS = ("预亏", "预减", "亏损", "减持", "质押", "冻结", "违规", "处罚", "警示", "立案",
              "调查", "问询", "诉讼", "仲裁", "退市", "ST", "风险提示", "下调", "下降", "下滑",
              "终止", "失败", "延期", "解禁", "减值", "计提", "停产", "召回", "罚单", "监管",
              "不及预期", "利空", "管制", "制裁", "关税", "大跌", "走弱", "回落", "抛售",
              "净流出", "低开")


def now_cn():
    return datetime.now(CN_TZ)


def market_status(now, qtime=""):
    """now 为校准后的北京时间；qtime 为行情时间戳 yyyymmddHHMMSS。返回 (状态, 是否继续轮询, 说明)。"""
    hm = now.hour * 60 + now.minute
    if now.weekday() >= 5:
        return "休市", False, "今天是周末，A 股休市。"
    if hm < 9 * 60 + 15:
        return "未开盘", False, "还没到开盘时间（09:15 开始集合竞价），稍后再启动。"
    if hm >= 15 * 60:
        return "已收盘", False, "已收盘，盯盘结束。"
    if qtime and len(qtime) >= 8 and qtime[:8] != now.strftime("%Y%m%d"):
        if hm < 9 * 60 + 32:
            return "集合竞价", True, ""
        return "休市", False, "今天没有行情（节假日休市，或行情源还没更新）。"
    if hm < 9 * 60 + 30:
        return "集合竞价", True, ""
    if hm < 11 * 60 + 30:
        return "盘中", True, ""
    if hm < 13 * 60:
        return "午间休市", True, ""
    return "盘中", True, ""


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def normalize_symbol(raw):
    c = raw.strip().lower().replace(".", "")
    if len(c) == 8 and c[:2] in ("sh", "sz", "bj") and c[2:].isdigit():
        return c
    if c.isdigit() and len(c) == 6:
        if c[0] == "6":
            return "sh" + c
        if c[0] in "03":
            return "sz" + c
        if c[0] in "489":
            return "bj" + c
    raise ValueError(raw)


def _num_or_none(s):
    s = (s or "").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def load_watchlist(path):
    entries = []
    with open(path, encoding="utf-8-sig") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = [p.strip() for p in line.replace("\t", ",").split(",")]
            if parts[0].lower() in ("code", "代码", "股票代码"):
                continue
            try:
                sym = normalize_symbol(parts[0])
            except ValueError:
                print(f"[warn] 跳过无法识别的代码：{line}", flush=True)
                continue
            parts += [""] * (5 - len(parts))
            kws = [k.strip() for k in re.split(r"[/|;；、]", parts[4]) if k.strip()]
            entries.append({
                "symbol": sym,
                "name": parts[1],
                "pct": _num_or_none(parts[2]),
                "fast": _num_or_none(parts[3]),
                "keywords": kws,
            })
    return entries


def parse_quote(sym, p):
    price = _f(p[3])
    preclose = _f(p[4])
    suspended = price <= 0
    if suspended:
        price = preclose
    return {
        "symbol": sym,
        "code": p[2],
        "name": p[1],
        "price": price,
        "preclose": preclose,
        "open": _f(p[5]),
        "volume": _f(p[6]),
        "time": p[30],
        "chg": 0.0 if suspended else _f(p[31]),
        "pct": 0.0 if suspended else _f(p[32]),
        "high": _f(p[33]),
        "low": _f(p[34]),
        "amount": _f(p[37]),
        "turnover": _f(p[38]),
        "amplitude": _f(p[43]),
        "limit_up": _f(p[47]),
        "limit_down": _f(p[48]),
        "vol_ratio": _f(p[49]),
        "avg_price": _f(p[51]),
        "bids": [[_f(p[9 + i * 2]), int(_f(p[10 + i * 2]))] for i in range(5)],
        "asks": [[_f(p[19 + i * 2]), int(_f(p[20 + i * 2]))] for i in range(5)],
        "suspended": suspended,
    }


def fetch_quotes(symbols):
    """返回 (quotes, server_dt)；server_dt 来自响应头 Date，用于校准本机时钟。"""
    url = QUOTE_URL.format(",".join(symbols))
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://gu.qq.com/"})
    with urllib.request.urlopen(req, timeout=8) as resp:
        raw = resp.read().decode("gbk", errors="replace")
        server_dt = None
        d = resp.headers.get("Date")
        if d:
            try:
                server_dt = parsedate_to_datetime(d)
                if server_dt.tzinfo is None:
                    server_dt = server_dt.replace(tzinfo=timezone.utc)
                server_dt = server_dt.astimezone(CN_TZ)
            except Exception:
                server_dt = None
    quotes = {}
    for chunk in raw.split(";"):
        chunk = chunk.strip()
        if "=" not in chunk:
            continue
        key, _, val = chunk.partition("=")
        sym = key.strip().replace("v_", "")
        parts = val.strip().strip('"').split("~")
        if len(parts) < 52:
            continue
        quotes[sym] = parse_quote(sym, parts)
    return quotes, server_dt


class Alerts:
    def __init__(self, cooldown):
        self.cooldown = cooldown
        self.last = {}
        self.history = []
        self.samples = {}

    def record(self, sym, price):
        lst = self.samples.setdefault(sym, [])
        t = time.time()
        lst.append((t, price))
        while lst and t - lst[0][0] > 180:
            lst.pop(0)

    def fast_change(self, sym, price):
        t = time.time()
        ref = None
        for ts, p in self.samples.get(sym, []):
            if t - ts >= 50:
                ref = p
            else:
                break
        if not ref:
            return None
        return (price - ref) / ref * 100.0

    def fire(self, sym, name, kind, detail, now):
        t = time.time()
        key = (sym, kind)
        if t - self.last.get(key, 0) < self.cooldown:
            return None
        self.last[key] = t
        item = {"time": now.strftime("%H:%M:%S"), "symbol": sym, "name": name,
                "kind": kind, "detail": detail}
        self.history.append(item)
        if len(self.history) > 200:
            del self.history[:-200]
        return item


def detect(q, entry, alerts, args, now):
    flags = []
    sym = q["symbol"]
    name = q["name"] or entry["name"] or q["code"]
    if q["suspended"]:
        return flags
    price = q["price"]
    alerts.record(sym, price)
    pct_th = entry["pct"] if entry["pct"] is not None else args.pct
    fast_th = entry["fast"] if entry["fast"] is not None else args.fast
    pct = q["pct"]
    hits = []
    if q["limit_up"] and price >= q["limit_up"] - 0.005:
        hits.append(("涨停", f"现价 {price:.2f} 触及涨停价 {q['limit_up']:.2f}"))
    elif q["limit_down"] and price <= q["limit_down"] + 0.005:
        hits.append(("跌停", f"现价 {price:.2f} 触及跌停价 {q['limit_down']:.2f}"))
    if abs(pct) >= pct_th:
        hits.append(("涨幅" if pct > 0 else "跌幅", f"涨跌幅 {pct:+.2f}%，超过 ±{pct_th:g}%"))
    fc = alerts.fast_change(sym, price)
    if fc is not None and abs(fc) >= fast_th:
        hits.append(("急拉" if fc > 0 else "急跌", f"1 分钟 {fc:+.2f}%"))
    if q["vol_ratio"] >= args.volratio:
        hits.append(("放量", f"量比 {q['vol_ratio']:.2f}"))
    for kind, detail in hits:
        flags.append(kind)
        item = alerts.fire(sym, name, kind, detail, now)
        if item:
            print(f"[异动] {item['time']} {name}({q['code']}) {kind}：{detail}", flush=True)
    return flags


def _sentiment(text):
    s = 0
    for w in BULL_WORDS:
        if w in text:
            s += 1
    for w in BEAR_WORDS:
        if w in text:
            s -= 1
    return max(-2, min(2, s))


def _em_search(kw, n=8, sort="time"):
    """东财搜索（按时间倒序），返回条目列表。"""
    param = {"uid": "", "keyword": kw, "type": ["cmsArticleWebOld"], "client": "web",
             "clientType": "web", "clientVersion": "curr",
             "param": {"cmsArticleWebOld": {"searchScope": "default", "sort": sort,
                                            "pageIndex": 1, "pageSize": n, "preTag": "", "postTag": ""}}}
    url = ("https://search-api-web.eastmoney.com/search/jsonp?cb=cb&param="
           + urllib.parse.quote(json.dumps(param, ensure_ascii=False)))
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://so.eastmoney.com/"})
    raw = urllib.request.urlopen(req, timeout=6).read().decode("utf-8", errors="replace")
    js = json.loads(raw[raw.index("(") + 1:raw.rindex(")")])
    out = []
    for x in (js.get("result") or {}).get("cmsArticleWebOld") or []:
        title = (x.get("title") or "").replace("<em>", "").replace("</em>", "")
        out.append({"time": (x.get("date") or "")[:16], "kind": "新闻",
                    "source": x.get("mediaName") or "东方财富", "title": title,
                    "url": x.get("url") or "",
                    "sentiment": _sentiment(title + (x.get("content") or "")[:120])})
    return out


def _sina_7x24(terms, pages=2):
    """新浪 7x24 财经快讯（国内外实时），按关键词过滤。"""
    out = []
    for pg in range(1, pages + 1):
        url = ("https://zhibo.sina.com.cn/api/zhibo/feed?page=%d&page_size=100&zhibo_id=152"
               "&tag_id=0&dire=f&dpc=1" % pg)
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://finance.sina.com.cn/"})
        js = json.loads(urllib.request.urlopen(req, timeout=6).read().decode("utf-8", errors="replace"))
        feed = (((js.get("result") or {}).get("data") or {}).get("feed") or {}).get("list") or []
        for x in feed:
            text = x.get("rich_text") or ""
            if not any(t and t in text for t in terms):
                continue
            if text.startswith("【") and "】" in text:
                title = text[1:text.index("】")]
            else:
                title = text[:80]
            title = title.replace("\n", " ").strip()
            out.append({"time": (x.get("create_time") or "")[:16], "kind": "快讯", "source": "新浪7x24",
                        "title": title, "url": x.get("docurl") or "", "sentiment": _sentiment(text[:200])})
    return out


def fetch_news(code, name, keywords=()):
    """抓个股相关新闻：东财公告 + 东财搜索（按时间）+ 行业关键词新闻 + 新浪 7x24 快讯（国内外）。"""
    items = []
    try:
        url = ("https://np-anotice-stock.eastmoney.com/api/security/ann?sr=-1&page_size=8&page_index=1"
               f"&ann_type=A&client_source=web&stock_list={code}")
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://data.eastmoney.com/"})
        d = json.loads(urllib.request.urlopen(req, timeout=6).read().decode("utf-8", errors="replace"))
        for x in (d.get("data") or {}).get("list") or []:
            title = (x.get("title") or "")
            for sep in (":", "："):
                if sep in title[:len(name) + 2]:
                    title = title.split(sep, 1)[1]
                    break
            t = (x.get("notice_date") or "")[:16]
            items.append({"time": t, "kind": "公告", "source": "公告", "title": title,
                          "url": f"https://data.eastmoney.com/notices/detail/{code}/{x.get('art_code')}.html",
                          "sentiment": _sentiment(title)})
    except Exception as exc:
        print(f"[warn] 公告抓取失败：{type(exc).__name__} {exc}", flush=True)
    try:
        items += _em_search(name or code, 10)
    except Exception as exc:
        print(f"[warn] 新闻搜索失败：{type(exc).__name__} {exc}", flush=True)
    rel = list(keywords) + ["半导体", "芯片", "封装", "晶圆", "光刻", "制程"]
    for kw in list(keywords)[:4]:
        try:
            for it in _em_search(kw, 6):
                if not any(r in it["title"] for r in rel):
                    continue
                it["kind"] = "行业"
                items.append(it)
        except Exception as exc:
            print(f"[warn] 行业新闻抓取失败（{kw}）：{type(exc).__name__} {exc}", flush=True)
    try:
        terms = [t for t in [name, code, *keywords] if t]
        items += _sina_7x24(terms, 2)
    except Exception as exc:
        print(f"[warn] 快讯抓取失败：{type(exc).__name__} {exc}", flush=True)
    seen, uniq = set(), []
    for it in sorted(items, key=lambda x: x["time"], reverse=True):
        key = it["title"][:40]
        if key in seen:
            continue
        seen.add(key)
        uniq.append(it)
    return uniq[:40]


def fetch_minute(sym):
    """抓当日分时（每分钟）：返回 {'date': 'yyyymmdd', 'points': [[hhmm, price, avg, vol], ...]}，vol 为当分钟成交量（手）。"""
    url = MINUTE_URL.format(sym)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://gu.qq.com/"})
    d = json.loads(urllib.request.urlopen(req, timeout=8).read().decode("utf-8", errors="replace"))
    inner = ((d.get("data") or {}).get(sym) or {}).get("data") or {}
    rows = inner.get("data") or []
    pts = []
    prev_cum = 0.0
    for r in rows:
        p = str(r).split()
        if len(p) < 4:
            continue
        hhmm, price, cum, amt = p[0], _f(p[1]), _f(p[2]), _f(p[3])
        if price <= 0:
            continue
        avg = amt / (cum * 100.0) if cum > 0 else price
        vol = max(0.0, cum - prev_cum)
        prev_cum = cum
        pts.append([hhmm, round(price, 3), round(avg, 3), int(vol)])
    return {"date": str(inner.get("date") or ""), "points": pts}


def fetch_ticks(symbol, n=30):
    """逐笔成交（东方财富）：返回 [[time, price, vol(手), side], ...]，时间正序；side 为 "买" / "卖"。"""
    mkt = "1" if symbol.startswith("sh") else "0"
    url = ("https://push2.eastmoney.com/api/qt/stock/details/get?secid=%s.%s"
           "&fields1=f1,f2,f3,f4&fields2=f51,f52,f53,f54,f55&pos=-%d" % (mkt, symbol[2:], n))
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://quote.eastmoney.com/"})
    d = json.loads(urllib.request.urlopen(req, timeout=6).read().decode("utf-8", errors="replace"))
    out = []
    for s in ((d.get("data") or {}).get("details") or []):
        a = str(s).split(",")
        if len(a) < 5:
            continue
        out.append([a[0], _f(a[1]), int(_f(a[2])), "买" if a[4] == "2" else "卖"])
    return out


def fetch_kline(sym, n=80):
    """前复权日K（腾讯）：返回 [[date, open, close, high, low, vol], ...]，时间正序。"""
    url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,,,{n},qfq"
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://gu.qq.com/"})
    d = json.loads(urllib.request.urlopen(req, timeout=8).read().decode("utf-8", errors="replace"))
    node = (d.get("data") or {}).get(sym) or {}
    rows = node.get("qfqday") or node.get("day") or []
    out = []
    for r in rows:
        if len(r) < 6:
            continue
        out.append([r[0], _f(r[1]), _f(r[2]), _f(r[3]), _f(r[4]), _f(r[5])])
    return out


def _ema(vals, n):
    k = 2.0 / (n + 1)
    e = vals[0]
    out = []
    for v in vals:
        e = v * k + e * (1 - k)
        out.append(e)
    return out


def calc_macd(closes, fast=12, slow=26, sig=9):
    if len(closes) < slow + sig:
        return None
    ef = _ema(closes, fast)
    es = _ema(closes, slow)
    dif = [a - b for a, b in zip(ef, es)]
    dea = _ema(dif, sig)
    hist = [2 * (a - b) for a, b in zip(dif, dea)]
    return dif, dea, hist


def calc_kdj(highs, lows, closes, n=9):
    ks, ds, js = [], [], []
    k = d = 50.0
    for i in range(len(closes)):
        lo = min(lows[max(0, i - n + 1): i + 1])
        hi = max(highs[max(0, i - n + 1): i + 1])
        rsv = 50.0 if hi == lo else (closes[i] - lo) / (hi - lo) * 100.0
        k = k * 2 / 3 + rsv / 3
        d = d * 2 / 3 + k / 3
        ks.append(k)
        ds.append(d)
        js.append(3 * k - 2 * d)
    return ks, ds, js


def build_indicators(rows):
    """日K → MACD(12,26,9) + KDJ(9,3,3) 序列；不足 40 根返回 None。"""
    if len(rows) < 40:
        return None
    closes = [r[2] for r in rows]
    highs = [r[3] for r in rows]
    lows = [r[4] for r in rows]
    mc = calc_macd(closes)
    if not mc:
        return None
    dif, dea, hist = mc
    ks, ds, js = calc_kdj(highs, lows, closes)
    return {
        "date": [r[0] for r in rows],
        "macd": {"dif": [round(x, 4) for x in dif], "dea": [round(x, 4) for x in dea],
                 "hist": [round(x, 4) for x in hist]},
        "kdj": {"k": [round(x, 2) for x in ks], "d": [round(x, 2) for x in ds],
                "j": [round(x, 2) for x in js]},
    }


def build_forecast(q, news_items, now):
    """规则化短线参考：新闻情绪 + 当日量价。仅供参考，不构成投资建议。"""
    cutoff = (now - timedelta(hours=72)).strftime("%Y-%m-%d %H:%M")
    recent = [x for x in news_items if x["time"] >= cutoff]
    window = "近72小时"
    if not recent:
        recent = news_items[:5]
        window = "最新"
    news_score = sum(x["sentiment"] for x in recent)
    bull = sum(1 for x in recent if x["sentiment"] > 0)
    bear = sum(1 for x in recent if x["sentiment"] < 0)
    pct = q.get("pct", 0.0)
    tech = 0
    reasons = []
    if pct >= 3:
        tech += 2
    elif pct > 0:
        tech += 1
    elif pct <= -3:
        tech -= 2
    elif pct < 0:
        tech -= 1
    avg = q.get("avg_price") or 0
    if avg:
        if q["price"] > avg:
            tech += 1
            reasons.append(f"现价 {q['price']:.2f} 站上均价 {avg:.2f}")
        elif q["price"] < avg:
            tech -= 1
            reasons.append(f"现价 {q['price']:.2f} 低于均价 {avg:.2f}")
    vr = q.get("vol_ratio") or 0
    if vr >= 1.5:
        tech += 1 if pct >= 0 else -1
        reasons.append(f"量比 {vr:.2f}，{'放量上攻' if pct >= 0 else '放量下杀'}")
    if (q.get("amplitude") or 0) >= 6:
        reasons.append(f"振幅 {q['amplitude']:.1f}%，波动较大")
    total = news_score + tech
    verdict = "偏多" if total >= 2 else ("偏空" if total <= -2 else "中性")
    confidence = "中" if abs(total) >= 4 and abs(pct) >= 1 else "低"
    reasons.insert(0, f"{window} {len(recent)} 条公告/新闻：利好 {bull} 条、利空 {bear} 条（情绪分 {news_score:+d}）")
    reasons.append(f"当日涨跌幅 {pct:+.2f}%，量价分 {tech:+d}")
    return {"verdict": verdict, "confidence": confidence, "score": total,
            "newsScore": news_score, "techScore": tech, "window": window, "reasons": reasons,
            "support": q.get("low") or 0, "resistance": q.get("high") or 0,
            "disclaimer": "规则化参考，不构成投资建议"}


def atomic_write(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser(description="A股盘中盯盘轮询")
    ap.add_argument("--watchlist", default="stock-watch/watchlist.csv")
    ap.add_argument("--out", default="stock-watch")
    ap.add_argument("--interval", type=float, default=10)
    ap.add_argument("--pct", type=float, default=3.0)
    ap.add_argument("--fast", type=float, default=1.0)
    ap.add_argument("--volratio", type=float, default=2.0)
    ap.add_argument("--cooldown", type=int, default=300)
    ap.add_argument("--once", action="store_true", help="只抓一轮就退出（非盘中也可看最近数据）")
    ap.add_argument("--stay", action="store_true", help="休市/收盘后不自动退出")
    ap.add_argument("--wait-open", action="store_true", help="未开盘时继续等待，开盘自动进入轮询")
    ap.add_argument("--max-rounds", type=int, default=0)
    args = ap.parse_args()

    if not os.path.exists(args.watchlist):
        os.makedirs(os.path.dirname(os.path.abspath(args.watchlist)), exist_ok=True)
        with open(args.watchlist, "w", encoding="utf-8") as f:
            f.write(SAMPLE_WATCHLIST)
        print(f"[init] 未找到清单，已生成样例：{args.watchlist}（请改成你的自选股）", flush=True)
    entries = load_watchlist(args.watchlist)
    if not entries:
        print("[error] 清单里没有可用的股票代码", flush=True)
        return 2

    def _wl_sig(path):
        try:
            st = os.stat(path)
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    wl_sig = _wl_sig(args.watchlist)
    os.makedirs(args.out, exist_ok=True)
    here = os.path.dirname(os.path.abspath(__file__))
    tpl = os.path.join(here, "..", "assets", "panel.html")
    if os.path.exists(tpl):
        shutil.copyfile(tpl, os.path.join(args.out, "panel.html"))
    print(f"[启动] {len(entries)} 只 · 每 {args.interval:g} 秒一轮 · 输出 {args.out}", flush=True)

    alerts = Alerts(args.cooldown)
    news_map = {}
    news_ts = 0.0
    minute_map = {}
    minute_ts = 0.0
    ind_map = {}
    ind_ts = 0.0
    ticks_map = {}
    tick_warn_ts = 0.0
    seq = 0
    fails = 0
    clock_offset = 0.0
    wait_note = False
    while True:
        sig = _wl_sig(args.watchlist)
        if sig and sig != wl_sig:
            wl_sig = sig
            try:
                new_entries = load_watchlist(args.watchlist)
                if new_entries:
                    entries = new_entries
                    print(f"[清单] 自选股已更新：{len(entries)} 只（{' '.join(e['symbol'] for e in entries)}）", flush=True)
            except Exception as exc:
                print(f"[warn] 清单重新加载失败：{type(exc).__name__} {exc}", flush=True)
        try:
            quotes, server_dt = fetch_quotes([e["symbol"] for e in entries])
            fails = 0
            if server_dt is not None:
                clock_offset = (server_dt - now_cn()).total_seconds()
        except Exception as exc:
            fails += 1
            print(f"[warn] 抓取失败（第 {fails} 次）：{type(exc).__name__} {exc}", flush=True)
            if fails >= 5 and not args.stay:
                print("[error] 连续 5 次抓取失败，退出", flush=True)
                return 3
            time.sleep(min(args.interval, 5))
            continue
        now = now_cn() + timedelta(seconds=clock_offset)
        qtime = max((q["time"] for q in quotes.values()), default="")
        status, keep_going, note = market_status(now, qtime)
        seq += 1
        stocks = []
        for e in entries:
            q = quotes.get(e["symbol"])
            if q is None:
                stocks.append({"symbol": e["symbol"], "code": e["symbol"][2:],
                               "name": e["name"] or e["symbol"], "price": 0, "pct": 0,
                               "chg": 0, "flags": ["无数据"]})
                continue
            q["flags"] = detect(q, e, alerts, args, now)
            if not q["name"]:
                q["name"] = e["name"]
            stocks.append(q)
        if time.time() - news_ts >= NEWS_REFRESH:
            news_ts = time.time()
            for e in entries:
                q0 = quotes.get(e["symbol"]) or {}
                nm = q0.get("name") or e["name"] or e["symbol"][2:]
                news_map[e["symbol"]] = fetch_news(e["symbol"][2:], nm, e.get("keywords") or ())
        if time.time() - minute_ts >= MINUTE_REFRESH:
            minute_ts = time.time()
            for e in entries:
                try:
                    minute_map[e["symbol"]] = fetch_minute(e["symbol"])
                except Exception as exc:
                    print(f"[warn] 分时抓取失败 {e['symbol']}：{type(exc).__name__} {exc}", flush=True)
        if time.time() - ind_ts >= KLINE_REFRESH:
            ind_ts = time.time()
            for e in entries:
                try:
                    ind = build_indicators(fetch_kline(e["symbol"], 80))
                    if ind:
                        ind_map[e["symbol"]] = ind
                except Exception as exc:
                    print(f"[warn] K线/指标抓取失败 {e['symbol']}：{type(exc).__name__} {exc}", flush=True)
        for e in entries:
            try:
                ticks_map[e["symbol"]] = fetch_ticks(e["symbol"], TICKS_N)
            except Exception as exc:
                if time.time() - tick_warn_ts > 60:
                    tick_warn_ts = time.time()
                    print(f"[warn] 逐笔抓取失败 {e['symbol']}：{type(exc).__name__} {exc}", flush=True)
        forecasts = {}
        for st in stocks:
            sym0 = st.get("symbol")
            if sym0 in quotes:
                forecasts[sym0] = build_forecast(st, news_map.get(sym0) or [], now)
        snap = {
            "ts": now.strftime("%Y-%m-%d %H:%M:%S"),
            "seq": seq,
            "status": status,
            "intervalMs": int(args.interval * 1000),
            "quoteTime": qtime,
            "stocks": stocks,
            "alerts": alerts.history[-8:][::-1],
            "news": news_map,
            "forecasts": forecasts,
            "minute": {sym: {"date": md.get("date", ""),
                             "preclose": (quotes.get(sym) or {}).get("preclose", 0),
                             "points": md.get("points", [])}
                       for sym, md in minute_map.items()},
            "ticks": ticks_map,
            "indicators": ind_map,
        }
        atomic_write(os.path.join(args.out, "snapshot.js"),
                     "window.__SNAPSHOT__ = " + json.dumps(snap, ensure_ascii=False) + ";\n")
        atomic_write(os.path.join(args.out, "alerts.json"),
                     json.dumps(alerts.history[-200:], ensure_ascii=False, indent=1))
        print(f"[{now:%H:%M:%S}] 第{seq}轮 {status} {len(stocks)}只", flush=True)
        if args.once or (args.max_rounds and seq >= args.max_rounds):
            return 0
        waiting = args.wait_open and status == "未开盘"
        if not (args.stay or args.once or waiting) and not keep_going:
            print(f"[{status}] {note}", flush=True)
            if seq == 1:
                print("[提示] 已把最近一轮数据写入快照；盘中（09:30-11:30 / 13:00-15:00）启动会持续刷新。", flush=True)
            return 0
        if waiting and not wait_note:
            wait_note = True
            print("[等待] 还没开盘，保持等待；开盘后自动进入 10 秒轮询。", flush=True)
        if not waiting:
            wait_note = False
        time.sleep(args.interval * (3 if status in ("午间休市", "未开盘") else 1))


if __name__ == "__main__":
    raise SystemExit(main())
