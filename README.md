# spfragmentbot — Fragment 双拼用户名拍卖播报 Telegram 机器人

> **Telegram bot that watches Fragment double-pinyin username auctions in real time and broadcasts them with a 16:9 poster card.**
> 实时监控 fragment.com 上的双拼用户名拍卖，有新拍卖 / 出价 / 成交就在群或频道里带海报播报。

[![Offline checks](https://github.com/danielburtonn844-ai/spfragmentbot/actions/workflows/checks.yml/badge.svg)](https://github.com/danielburtonn844-ai/spfragmentbot/actions/workflows/checks.yml)
`python-telegram-bot 22.8` · `SQLite WAL` · `Pillow` · `Python 3.10+` · `158 offline tests`

**关键词 Keywords**：Telegram bot · Fragment · fragment.com · username auction · 用户名拍卖 · 双拼用户名 · 双拼 · pinyin · 拼音 · 拍卖播报 · 监控机器人 · auction watcher · username sniper · TON · Telegram channel broadcaster · 17:9 poster card

---

## 中文

### 这是什么

一个只干一件事的 Telegram 机器人：**盯住 fragment.com 上的双拼（两个汉字拼音拼成，如 `shuiyuan` = 水源）用户名拍卖**，一有动静就带 16:9 海报卡片播报到你的群/频道。

- 🔥 **实时监听**：一轮扫完歇几秒就接着扫（默认 20 秒），有新拍卖/出价立刻播，不攒着
- 🖼 **16:9 海报**：1080×594 黑底暗纹海报，只放 `@用户名` + `Collectible Username`
- 📣 **播报事件**：新开拍卖 · 出价新高（旧价 → 新价 + 涨幅）· 成交 · 下架/结束 · 转买断 · 新加一口价 · 真词新拍卖 · 快结束提醒（3h/2h/30m/10m）
- 💰 **价格区间**：默认只播 10–100 TON，后台可调
- 🅰 **真词识别**：54140 个拼音→真词映射（jieba 词典 + pypinyin），能自动标出「涮洗」「分葱」这类词
- 🏆 **定时榜单**：每天 09:00 / 21:00 各一轮「拍卖最低出价榜」「真词拍卖榜」，每条单独一条消息并置顶
- 🎛 **私聊按钮面板**：当前拍卖 / 真词拍卖 / 榜单 / 快结束，全部按钮翻页，不做打字查询
- 🚪 **私聊强制关注**：关注频道/群后才能用（频道、群通用，机器人需在群里）
- 🛠 **管理后台**：概览 · 设置 · 播报目标 · 榜单 · 强制关注 · 用户管理（封禁）· 管理员 · 操作日志 · 数据备份 · 扫描日志
- 🎨 **电报原生排版**：粗体 / 斜体 / 下划线 / 删除线 / 引用框 `<blockquote>` / 等宽 `<code>` + 90 个高级会员自定义表情 `<tg-emoji>`
- 🚦 **不乱发**：全局 30 条/分钟、单目标 20 条/分钟；429 自动按 `retry_after` 等待；同事件指纹去重

### 快速开始

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.lock      # 或 requirements.txt
cp .env.example .env && chmod 600 .env          # 填 BOT_TOKEN 和 ADMIN_ID
.venv/bin/python -m spb.preflight --require-config
.venv/bin/python main.py
```

跑测试（不联网，socket 层阻断）：

```bash
.venv/bin/python tests/run_offline.py
```

### 部署（systemd）

`deploy/spfragmentbot.service` 是样板，按实际路径改 `WorkingDirectory` / `ExecStart` 后：

```bash
systemctl daemon-reload && systemctl enable --now spfragmentbot
```

### 目录

```
main.py            入口（组装 DB / Fragment / Scanner / Broadcaster / Jobs）
spb/
  config.py        路径、token、默认设置、设置校验
  db.py            SQLite WAL，names / events / event_deliveries / users / targets / …
  fragment.py      fragment.com 站内 API 客户端（cookie+hash、限流冷却、共享节流）
  scanner.py       快扫 / 预加载 / 补漏 / 事件生成 / 快结束提醒
  notify.py        播报：限速、海报+文案、重试与按目标投递记录
  poster.py        1080×594 海报渲染
  text.py          HTML caption + 会员表情 + 排版
  jobs.py          扫描 / 预加载 / 补漏 / 榜单 / 提醒 / 心跳 后台循环
  pages_user.py pages_admin.py cb_user.py cb_admin.py ui.py …
  force_join.py auth.py pagination.py input_state.py backup.py maintenance.py
assets/            words.json · subset57.json · emoji.json
tests/             149 项离线回归
```

### fragment.com 接口要点

- `POST https://fragment.com/api?hash=<首页 hash>`，带 cookie `stel_ssid`
- `method=searchAuctions&type=usernames&sort=&filter=&query=`
  `filter`: `''`=Available、`auction`=On auction、`sale`=For sale、`sold`=Sold
- 限流时接口回 `[]`，页面 302 回首页；冷却后恢复
- 详情页价格：`js-place-bid-btn data-bid-amount`（最低出价）/ `js-buy-now-btn data-bid-amount`（买断价）

---

## English

### What is this

A single-purpose Telegram bot: **watch Fragment username auctions made of two Chinese pinyin syllables** (e.g. `shuiyuan` = 水源) and **broadcast every change to your group/channel with a 16:9 poster card**.

- 🔥 **Live monitoring** — scans continuously (20 s gap between rounds by default); new auctions / bids are pushed immediately
- 🖼 **Poster card** — 1080×594 dark card with `@username` and `Collectible Username`
- 📣 **Events** — new auction, new high bid (old → new + delta), sold, ended, re-listed for sale, buy-price added, word-auction, ends-soon reminders (3h/2h/30m/10m)
- 💰 **Price band** — 10–100 TON by default, configurable in admin
- 🅰 **Real-word detection** — 54 140 pinyin→word entries (jieba + pypinyin)
- 🏆 **Scheduled leaderboards** — 09:00 / 21:00 daily, two boards, one message per entry, auto-pinned
- 🎛 **Private button panel** — current auctions / word auctions / leaderboards / ending soon
- 🚪 **Force-join gate** for private chat (works for channels and groups)
- 🛠 **Admin panel** — dashboard, settings, broadcast targets, leaderboards, force-join, user management (ban), admins, audit log, backup, scan log
- 🎨 **Telegram rich text** — bold / italic / underline / strikethrough / blockquote / code + 90 premium custom emoji
- 🚦 **Rate-safe** — 30 msg/min global, 20/min per chat, 429 `retry_after` backoff, event dedupe

### Quick start

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.lock
cp .env.example .env && chmod 600 .env          # BOT_TOKEN + ADMIN_ID
.venv/bin/python -m spb.preflight --require-config
.venv/bin/python main.py
```

Offline tests (no network; sockets are blocked):

```bash
.venv/bin/python tests/run_offline.py           # 149 tests
```

### License

MIT
