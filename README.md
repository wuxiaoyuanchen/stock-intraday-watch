# stock-intraday-watch

A股盘中盯盘与盘前参考的 Agent Skill：按一份固定自选股清单，在交易时段每 10 秒抓一次实时行情，生成自动刷新的盯盘面板、高亮异动，抓个股公告/新闻给短线参考，并在开盘前汇总隔夜外围与大盘给盘前参考。

> 规则化参考，非预测，不构成投资建议。

## 功能

- **盘中每 10 秒轮询**：午休自动放慢到 30 秒，15:00 收盘自动退出；`--wait-open` 可在 9:15 前启动、等开盘自动进入轮询
- **盯盘面板** `panel.html`：行情表、异动行高亮、顶部异动条、新闻与短线参考（浏览器打开，自动刷新）
- **分时图**：主图分时价 + 均价线（昨收虚线，右侧价格/涨跌幅刻度，标注最高最低），副图每分钟成交量柱（红涨绿跌）；鼠标悬停/触摸出现十字光标并显示时间、价、涨跌幅、均价、成交量
- **五档盘口 / 逐笔成交 / MACD·KDJ**：盘口（卖五→买五，价 + 量）随行情 10 秒刷新；逐笔成交取最近 30 笔（时间/价/量/买卖方向）；MACD(12,26,9)、KDJ(9,3,3) 基于前复权日线，每 5 分钟刷新
- **页面加自选**：面板顶部「加自选」表单直接写进 `stock-watch/watchlist.csv`（File System Access API，首次选一次文件授权，之后记住）；watch.py 热加载清单，约 10 秒生效
- **异动口径**：涨跌幅超阈值、1 分钟急拉/急跌、量比 ≥ 2、触及涨跌停；同类异动冷却 5 分钟
- **新闻短线参考**：东财公告 + 东财搜索（按时间）+ 行业关键词新闻 + 新浪 7x24 快讯（国内外），关键词情绪打分叠加当日量价 → 偏多 / 中性 / 偏空（带置信度）
- **盘前参考**：隔夜美股三大指数 / 恒指 / 富时中国 A50 期货 + A股三大指数 + 个股昨日量价与新闻

## 目录

```
SKILL.md                 技能说明（触发词、步骤、口径）
scripts/watch.py         盘中轮询：抓行情 → 异动 → 快照 → 面板
scripts/preopen.py       盘前参考：隔夜外围 + A股大盘 + 个股 → preopen.txt
assets/panel.html        盯盘面板模板
references/quote-fields.md     行情字段、异动口径与参数
references/news-forecast.md    新闻打分与短线参考算法
```

## 用法

```bash
# 盘中盯盘（每 10 秒一轮）
python3 scripts/watch.py --watchlist stock-watch/watchlist.csv --out stock-watch

# 9:15 前启动：先盘前等待，开盘自动进入轮询
python3 scripts/watch.py --watchlist stock-watch/watchlist.csv --out stock-watch --wait-open

# 盘前参考（9:00-9:25 运行一次）
python3 scripts/preopen.py --watchlist stock-watch/watchlist.csv --out stock-watch

# 只看一眼：抓一轮就退出
python3 scripts/watch.py --watchlist stock-watch/watchlist.csv --out stock-watch --once
```

自选股清单 `stock-watch/watchlist.csv`（UTF-8，`#` 开头为注释）：

```
代码,名称,涨跌幅提醒%,急变提醒%,关键词
600520,三佳科技,3,1,先进封装/半导体设备/费城半导体/芯片/半导体
```

关键词（可选，用 `/` 分隔）会当作行业/概念新闻的搜索词，也用于快讯过滤。

## 参数（watch.py）

| 参数 | 默认 | 说明 |
|---|---|---|
| `--interval` | 10 | 轮询间隔秒数（午休 ×3，未开盘等待时 ×3） |
| `--pct` | 3.0 | 涨跌幅提醒阈值 %（清单里单只的阈值优先） |
| `--fast` | 1.0 | 1 分钟急变阈值 % |
| `--volratio` | 2.0 | 量比提醒阈值 |
| `--cooldown` | 300 | 同类异动冷却秒数 |
| `--once` | 关 | 只抓一轮就退出 |
| `--wait-open` | 关 | 未开盘时等待，开盘自动进入轮询 |
| `--stay` | 关 | 收盘后也不退出 |

## 产出

- `stock-watch/panel.html`、`stock-watch/snapshot.js`、`stock-watch/alerts.json`
- `stock-watch/preopen.txt`、`stock-watch/preopen.json`

## 数据源与限制

- 行情：腾讯行情接口（主）、新浪行情（A50 期货）；公告/新闻：东方财富接口
- 情绪打分是词表匹配，不理解语义（如「终止减持」可能被误判），回答前需看标题原文
- 时钟以行情服务器响应时间为准，避免本机时钟偏差
- 涨跌停估算按板块规则（主板 10% / 创业板科创板 20% / 北交所 30%），未考虑 ST 的 5%

## 免责声明

本项目仅提供数据整理与规则化参考，不构成任何投资建议。股市有风险，投资需谨慎。
