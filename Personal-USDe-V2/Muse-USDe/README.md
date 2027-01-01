# Muse · 行情与账户风险观察器 2.1

**先读 [交接单](先交给Muse.md)。** Muse 可以读取持有人已配置的账户。行情进程与账户进程独立。前者跟踪标记价、价差、市场清算、稳定币、数据延迟和公告。后者核对真实可见的余额、仓位、清算价、ADL 排位、对冲偏差和同币储备。实际字段因平台和账户模式而异，详见 [只读账户](只读账户.md) 和 [风险复核](风险复核.md)。没有交易或资金划转接口。合并观察含 survey 时可加 `--split-basis`，参见 [价差拆分](价差拆分.md)。数据说明按 UTC。未在目标 VM 部署，未使用私人账户验证。

**常用入口**　安装完成后先执行 `python -X utf8 -u -m muse_watch.session --demo`。按 [合并观察](合并观察.md) 用一条命令选用市场、账户、深度和公告。币安新增 [逐秒标记和账户对照](币安标记.md)。Bybit、OKX 可加 [两家标记对照](两家标记对照.md)。[风险预算](风险预算.md) 可用 `python -m muse_watch.budget --demo` 离线演练。`--receipt` 在合并观察中为一次前台会话生成带序号的交班摘要，只留在虚拟机。下面各模块的命令供单独使用或排查，已加入会话的来源不用重复启动。

**Bybit、OKX 账户可启用变动通知。** `python -m muse_watch.account_stream --demo` 可先做离线演练。运行方式、推送与快照的区别、只读标记对照及连通性检查见 [只读账户](只读账户.md)。其他平台继续用 `muse_watch.account`。

[韩国公告](韩国公告.md) 支持单独查看韩元交易对变化、Bithumb 最新公告和可选的 Upbit 实时推送。可以先运行 `python -m muse_watch.listing --demo`。

## 1　收到 ZIP 后

先在原始压缩包外校验发布者提供的 SHA-256，再解压到空目录。进入带有本说明文件的目录。Python 3.11 或以上，带 SQLite 与 venv，解压后可离线安装。务必使用自己的虚拟环境。交接验收在 Windows Python 3.11.15、3.14.4 上进行，未登录目标 VM。

Linux / macOS

```bash
python3 -I -X utf8 verify_pack.py
python3 -m venv .venv
.venv/bin/python -m pip install --no-index --find-links vendor --require-hashes --only-binary=:all: -r requirements.txt
.venv/bin/python -X utf8 -m unittest discover -s tests
.venv/bin/python -X utf8 -m muse_watch doctor
.venv/bin/python -X utf8 -m muse_watch demo
```

Windows PowerShell

```powershell
py -3 -I -X utf8 verify_pack.py
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --no-index --find-links vendor --require-hashes --only-binary=:all: -r requirements.txt
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests
.\.venv\Scripts\python.exe -X utf8 -m muse_watch doctor
.\.venv\Scripts\python.exe -X utf8 -m muse_watch demo
```

发布清单校验要求原始代码、配置、测试、资料与依赖内容未改。自定义配置请复制到 `local/my-watch.json`，不要覆盖原版。`verify_pack.py` 用于传输检查，外部 ZIP 摘要用于核对来源。公开行情的唯一第三方依赖为 [websockets 17.4](https://pypi.org/project/websockets/17.4/)，附纯 Python wheel、BSD-3-Clause 许可证与 PyPI 发布摘要。离线自测无需任何网络访问。`doctor` 显示 ready 只说明本地环境满足要求，不代表网络可用。`demo` 依次产生 OPEN、ESCALATE、CLEARED_SIGNAL。

## 2　运行

以下用 `python` 代表刚才创建的虚拟环境里的程序。默认公开行情支持的重点标的是 BTC、ETH、SOL 的 Bybit 现货、USDT 线性永续和 USD 币本位永续，OKX 三个 USDT 现货作第二参考，另看 Bybit USDE/USDT 和 USDC/USDT。一档报价不能证明实际成交深度。平台或地区不支持时请停止使用相应来源。

| 命令 | 作用 |
|---|---|
| `python -X utf8 -m muse_watch.account --demo` | 离线核对账户风险输出。用 `python -m muse_watch.account --help` 看账户读取选项。无需把凭据放进程序目录 |
| `python -X utf8 -u -m muse_watch watch --root local/day --seconds 86400` | 保持前台运行 24 小时。每次 10 至 604800 秒。可选 --quiet 仅打印心跳，事件仍入库 |
| `python -X utf8 -m muse_watch brief --root local/day` | 快速查看状态、上次采样时间、待复核级别和断流 |
| `python -X utf8 -m muse_watch status --root local/day` | 查看未解除事件、最新报价、估算费率、保险池来源与心跳 |
| `python -X utf8 -m muse_watch events --root local/day --after 0 --limit 80` | 分页读取，下一次使用返回的 next，限制 1–500 条 |
| `python -X utf8 -m muse_watch audit --root local/day --hours 24` | 统计 1–168 小时内的分钟样本、最大样本间隔、状态和事件 |
| `python -X utf8 -u -m muse_watch survey --root local/day --rounds 96 --minutes 15` | 另一个终端运行宽表，可用 --venues 指定 Bybit、OKX、Binance 的子集 |
| `python -X utf8 -m muse_watch history --root local/day --hours 24 --face 100 --cost-bp 72` | 检查宽表连续快照。金额和成本只是筛查参数 |

只运行 watch 即可做重点观察。survey 独立进行，单次默认 1 轮，最短间隔 5 分钟，最多 288 轮且总预算不超过 7 日。每轮会更新公开产品目录。不要用多个实例重复采集同一来源。其一中断不代表另一部分也已中断。两者都需检查。

- 同一目录只允许一个 watch 写者，停机重启时保留本地库。心跳仍在 30 秒内时拒绝抢占。切换标的或纸面情景时先保留旧库，用新的 --root。宽表两轮启动至少相隔 270 秒。
- 输出是逐行 UTF-8 JSON。正常完成返回 0，停止后 status / brief 仍会返回 2。失去数据、版本不符、读取失败或部分来源未取得时查看 JSON、标准错误和实际退出码。Ctrl+C 为中断，终端强行断电时依赖心跳失效。不要只看退出码。
- `local/day/observations.sqlite` 为重点行情，`local/day/basis_observations.sqlite` 为宽表。均为本地文件，明确使用本机磁盘。不要把运行中的数据库放进云同步目录。未设置清理任务，停止后定期备份并检查可用空间。观察日志可能暴露关注列表，请私下保管。

### 用上个完整小时给复核排队

```bash
.venv/bin/python -X utf8 -m muse_watch.early --coins BTC ETH SOL
```

一次查询 1–12 币，逐币取 Bybit 的 24 根 USDT 永续标记、25 根现货成交小时线和最近可用的两组四小时未平仓量。数据截止时刻为当前时间减 1 分钟再向下取整点，注意 time_since_close_seconds。观察到的用户名下仓位不会发送给此命令。请优先输入实际有敞口的币种，使用相同代码时先确认现货和永续合约的币单位。缺失返回 PARTIAL 或 DATA_GAP，平台限制时不继续请求。

本包 early.json 固定使用 2024 年选定 33 个 Bybit 标的中具有完整输入的记录。只验证了这份选择中的数据，其他币、场所和未来时段没有这种证据。以历史上留出至少一整小时的剧烈冲高为目标，按 7 个指标的分组频率估分。报告各分项贡献、独立的双条件标志与排序。分数高可优先观察，不是涨幅或概率。低分不得撤销其他来源的风险事件。观察器的高频市场与账户判断不依赖分数。口径和时间顺序详见主报告第 09 节。

- [Bybit 分时成交价](https://bybit-exchange.github.io/docs/v5/market/kline)
- [Bybit 标记价线](https://bybit-exchange.github.io/docs/v5/market/mark-kline)
- [Bybit 未平仓量](https://bybit-exchange.github.io/docs/v5/market/open-interest)

### 先检查到期合约

季度合约没有下一笔永续资金费要预测。对 BTC、ETH，先看 [到期合约](到期合约.md)。`python -X utf8 -m muse_watch.term --demo --bill-pct 4.45` 可离线演练，去掉 --demo 会对四家平台作一次公开查询。4.45 仅为示例。根据资格用 --venues 选取平台，未核实的参考利率可省略。每份合约分别重算第一腿风险、名义单位、时间差和退出压力。没有符合条件的组合也属于有效结论。

### 同币反向永续的深度复核

只用 Bybit 的公开盘口与标记。无需账户。命令里的 100 美元是研究面值，与本金和真实限额无关。先看离线示例，再在单独的终端开一个有限会话。Linux 示例如下。不要向同一文件追加第二个会话。

```bash
mkdir -p local
python -X utf8 -m muse_watch.depth --demo
python -X utf8 -u -m muse_watch.depth --coins ALL --face 100 --seconds 86400 > local/depth-day1.jsonl
```

运行时从另一个终端执行第一行，退出后用第二行。

```bash
python -X utf8 -m muse_watch.depth_status local/depth-day1.jsonl --running
python -X utf8 -m muse_watch.depth_status local/depth-day1.jsonl
```

- 默认 BTC、ETH、SOL。可用 `--coins BTC,ETH` 缩小，或用 ALL 覆盖发布时固定的 18 个符号。产品变更会造成缺口，ALL 不代表全部市场。每 15 秒一个样本，24 小时约 5,760 个样本。先检查网络、CPU、可用磁盘和 UTC 校时。持续查看新行，汇总命令会重读整个文件，适合复盘。首次独立建档，避免与账户输出混在一起。
- 按 200 档订阅，逐笔应用更新，取每侧最前 12 档。现货按币数量，反向合约按美元面值走盘，折算使用 USDC/USDT 两侧，USDC 仅作美元代理。费率假设为现货和换汇每边 10 bp、合约每边 5.5 bp。另加 `--slip-bp 5` 每腿每次滑点，开空前预留开仓费、3% 原币缓冲和现货买入费。未核实真实费率、当地产品资格、面值步长、限额、抵押折扣或入账时间。
- `entry_bp` 是按量的毛升水。`round_trip_bp` 是此时按可见反向价格立即退回 USDT 的情景，`round_fx_bp` 计入进出 USDC。假设合约价格回到现货参考且其余不变，才有 `flat_fx_scenario_bp`。它不包含未来资金费、真实市场变动或账户约束。`unhedged_cost_at_risk` 按第一腿全部无法收回计算。可加 `--leg-budget 50` 把假设首腿全损上限设为 50 USDT，面值大于该预算通常不会产生复核事件。未设置代表没有这项限制，不能解读成满足个人预算。
- 缺盘口、深度不足、读数超过 5 秒、超前超过 750 毫秒或四路时间跨度大于 3 秒给 UNVERIFIED。OBSERVE 表示价格可算但未通过全部条件。例如 USDC 偏差超过 30 bp、缺撮合时钟、价差过宽、标记或现货偏离指数超过 100 bp、距所报结算不超过 120 秒、估算费率低于 −10 bp。只有全部条件满足、换汇前后升水都至少达到 `--edge-bp 65`、回归情景扣费后还留 10 bp 才进入 CHECK_AGAIN。三个连续样本间隔各在 13.5 至 16.5 秒才进入 MANUAL_REVIEW。重连、延迟或任何一项不达标重置。只供人工复核。
- `depth_status` 校验样本顺序、完整名单、连续计数和结束汇总。运行中 RECENT 只说明最后一条在 30 秒内，仍须查看每币 UNVERIFIED 和 issues。超过时限、进程退出或文件异常，一律清空 current_reviews，保留可核实的历史记录。STOPPED_CLEAN 仅说明完整退出，另看每币缺口、最长连续失效和任务本身的退出码。详情见 [深度验收记录](depth_validation.json)。

## 3　信号怎么解释

| 值 | 解释及人工复核 |
|---|---|
| UNAVAILABLE / STARTING / STOPPED | 尚无有效心跳、进程停止或时间异常。不要引用最后一帧当成当前市场 |
| DATA_GAP | 字段缺失、价格时钟错开或刚恢复。先检查 current_gaps，再看未关闭的 DATA 事件；即使缺口列表为空，也可能还在等待足够新帧 |
| URGENT | brief 汇总出现未消除的三级压力。尽快独立核对标记价、可用抵押物和两腿真实数量 |
| REVIEW | 需要复核，包括公告。二级是警戒，一级是信息。若主状态更严重，仍检查 urgent_unresolved |
| OBSERVING | 仅表示观察正常且当前没有已定义的活动事件。与账户安全无关 |

**若单针先于告警发生**，隔离抵押已经不足时，后补资金、止损排队、异地现货盈利或另一处的期权浮盈都可能来不及。禁止把告警速度计入可用保证金。若盈利空头在暴跌中被自动减仓，剩余现货可能转为裸多。需由持有人在交易所独立复核空头数量、币本位合约乘数、可卖出现货净额、借款、手续费和最近结算。

### 时效与事件

- WebSocket 监听 Bybit 一档、合约快照与增量、公开清算和 ADL，以及 OKX 现货。观察循环约 0.5 秒一次，期间保留收到的合约标记价高低值。服务器可能先聚合行情，断流或两次推送之间仍可能漏掉尖峰。
- 接收时拒绝时间向前异常超过 2 秒的报价。合约 10 秒、现货 12 秒、OKX 参考 20 秒到期。重点现货与合约相差超过 5 秒时不再算收益边际，稳定币双腿上限 6.5 秒。缺现货时仍报告能核实的标记价压力。异常时钟跳变会停止本轮进程。
- 心跳最长约每 5 秒写一次，有变更时提前写。过 20 秒读取层按不可用处理。连接断开会丢弃过期快照和局部增量，恢复以新快照为准。连接尝试有上限，不能借重连绕过限制。公告只查最新 20 条英文标题中的最近 7 天，每 10 分钟刷新，有遗漏风险。--no-news 会保留公告缺失状态。
- OPEN 首发，ESCALATE 升级，持续的非公告二级及以上事件一小时提醒一次。信号消失后需要至少 3 个不同的新时钟且持续至少 10 秒才会 CLEARED_SIGNAL。断流不解除风险。新闻需人工检查后才把对应 20 位标识加入配置 acknowledged_news 并重启，随后记录 REVIEWED。旧公告滚出首页也不自动确认。
- 保险池优先看 ADL 推送，缺少或过旧时使用约 65 秒查询一次的公开分钟级数据。共享池余额可能每日更新，不能反推个人 ADL 排队位置。池余额非正或符合页面阈值时三级提醒，逼近阈值时二级提醒；具体规则按平台当时说明。分钟审计只取每分钟第一份入库样本，不能据此断言全程在线或某次成交发生。

## 4　参数与公式

默认配置 `watch.json` 没有任何纸面持仓。`examples/wide.json` 包含 10 个币，低活动时段更容易出现错时。`examples/paper.json` 加入两条**虚构**的 BTC 计量示例。试用时显式给 watch、doctor 指定 `--config examples/paper.json`。配置白名单拒绝密钥、外部地址、命令字段和重复键。任何数字都不能代表真实账户，脚本不会自动结转应付资金费或复原成交。

| 风险检查 | 默认界限 |
|---|---|
| 标记价急涨或急跌 | 5 秒变动达到 2%，60 秒达到 5%；同轮区间突变也检查 |
| 标记偏离指数 / 两腿基差 / 跨平台现货中间价偏差 | 0.6% / 1% / 0.6% |
| 未平仓量 | 单边口径可用时，5 分钟绝对变动达到 12% |
| 资金费 | 距结算 30 分钟内，单次估算不高于 −0.05%；另标记符号、周期或异常时钟变化 |
| 稳定币 | 本地 USDe 换 USDC 交叉价，或 USDC 对 USDT 买价偏离 0.5% |
| 退出摩擦 | 现货和合约合计一档价差超过 20 bp |
| 清算记录 | 60 秒同侧至少 10 条或估算总额至少 25 万美元。消息里的破产价只用于严重程度估算 |

1 bp 等于 0.01%。所有阈值为人定的观察条件。最近 5 秒、60 秒和 5 分钟的统计需要完整预热。OI 或公开强平消息可能缺失，空事件不等于零风险。不同标的的合约数量单位需重新核对。

**纸面压力**以合约入价 E、当前标记价 M、现货价 S 计算 x=M/E，y=S/E。p 是已扣开仓费后的假设保证金比例，d 是已发生的非负净扣款，m 是情景维持率，c 是退出预留。币本位的 p 与 d 按初始所需币量 F/E 为单位，F 是美元面值。线性按开仓名义美元为单位。脚本不会把活期资产、借贷额、备用金或外部钱包加入账户。

- 线性空单每单位当前名义权益为 `(0.97p+1−x−d)/x`。钱包参考值另加不抵押的现货 y。0.97 为稳定币折价假设。价格上涨后，空单需要增加的抵押绝不能用跨所现货盈利抵消。
- 反向空单每单位权益为 `1+(p−1−d)x`，钱包按可兑换现货计值再乘 y/x。同一份币只入账一次。假设下一次出现负资金费 r，额外原币余量为 `p−1−d+min(0,r)/x`。另模拟连续两笔 50 bp 负费率在当前标记价的一半支付，剩余量为 `p−1−d−0.02/x`。两种压力独立计算，任一不足触发复核。低价结算时扣掉的币，在快速反弹时尤其危险。
- 从权益减 `2m+c` 得到压力缓冲，减 `m+c` 得到单倍情景余量。若使用示例的冲高/低点，展示最差压力，不代表最新时点盈亏。纸面模式不会得到交易所逐档维持额、强平费、其他仓位、组合抵免或实时可转出余额。

**宽表筛查**采用同场所、同代码、USDT 现货与线性或反向永续。取合约买一 / 现货卖一 − 1，反向合约另假设 USD≈USDT。只看最小可见一档金额，不把买一价当深度均价。异常品种、代码和过时数据会被排除。OKX 使用逐条行情时间，Bybit 宽表只有页面时间，币安现货使用接收时间；三者均不能证明同步成交。表里无 OKX 资金费时保留 null。其他 visible_rate 也须按对应交易所含义复核，不作为结算回执。

- 默认门槛 72 bp 仅作压力预算。例如两次现货 15 bp、两次合约 6 bp、四次滑点各 7.5 bp。默认最小一档金额 100 美元。重算参数可用 `history --cost-bp 95 --face 500`，不改变历史采集数据。
- 只有连续三次样本都高于预算才进入 successive_crossings。间隔偏离原采样周期或观察缺口会断开计数。超过 1.35 个周期的旧数据不产生有效列表。historical_top 仅作追溯，不因被列出就值得操作。
- 正价差只有在后续收敛、收费有利且同时退出时才可能转化为利润。三次快照之间的路径未知。对有兴趣的样本应独立核验下单档位、四次费用、资金费时钟、退出深度、提现与退市公告和跳价压力。每项均打上 MANUAL_CHECK。当日附带的少量历史提示用于识别下面 R26、R27、B28 至 B30 对应的风险，没有标记也需要查看最新公告。

## 5　故障处理

| 观察 | 处理 |
|---|---|
| 校验或版本不对 | 在干净目录重新核对 ZIP 和清单，保留错误，停止使用旧输出 |
| PUBLIC_UNAVAILABLE、RESTRICTED、配额或拒绝访问 | 停用对应来源，检查官方可用性与地域限制 |
| 盘口数据不更新 | 查 UTC 时钟、连接状态、腿间毫秒差、产品停牌和合约是否还存在。禁止回填“最后一个好价” |
| 库被占用 | 先核对是否已有观察进程，保留原数据库和游标。异常退出后等待旧心跳租期过完再恢复 |
| RESTART_AFTER_GAP | 复核从最后心跳到第一份新快照之间的空窗，核对未解除事件 |
| 交易所异常、稳定币偏离、大量强平 | 比对独立价格、抵押折算、交易或提现公告、真实两腿和未结算费用。不得据单一标题下结论 |

## 6　公开资料

- R04 [Bybit 反向合约](https://www.bybit.com/en/help-center/article/Inverse-Contract-FAQ)　币本位交割规则及永续差异
- R23 [Bybit 风险档位](https://www.bybit.com/en/help-center/article/Risk-Limit-Perpetual-and-Expiry-Contracts)　仓位和挂单对应的风险限额随名义价值变化
- D03 [Bybit Tickers](https://bybit-exchange.github.io/docs/v5/market/tickers)　买卖一档、标记、指数与预测费率
- D04 [Bybit 合约目录](https://bybit-exchange.github.io/docs/v5/market/instrument)　合约状态、结算币、最小量和步长
- D09 [OKX 接口](https://www.okx.com/docs-v5/en/)　合约面值、乘数、现货及衍生品公开接口
- D15 [Bybit 公告接口](https://bybit-exchange.github.io/docs/v5/announcement)　分页公告的发布日期和类别，标题筛查不完整
- D16 [Bybit 访问限制](https://bybit-exchange.github.io/docs/v5/rate-limit)　区分接口限流、网络和空结果
- M01 [Bybit 公共 WebSocket](https://bybit-exchange.github.io/docs/v5/ws/connect)　公共地址、订阅限制与文本心跳
- M02 [Bybit 行情消息](https://bybit-exchange.github.io/docs/v5/websocket/public/ticker)　合约先取快照，再按增量补值，空字段和未提供字段不同
- M03 [Bybit ADL 推送](https://bybit-exchange.github.io/docs/v5/websocket/public/adl-alert)　按结算池推送，不能推出个人排队位置
- M04 [Bybit ADL 条件](https://bybit-exchange.github.io/docs/v5/market/adl-alert)　池余额、回撤比率、触发与停止阈值及其比较方向
- M05 [Bybit 订单簿](https://bybit-exchange.github.io/docs/v5/websocket/public/orderbook)　一档起点、无变化时重复快照，重连必须重新同步
- M06 [Bybit 全市场强平消息](https://bybit-exchange.github.io/docs/v5/websocket/public/all-liquidation)　Buy 对应多头被清算，公开事件不能证明个人仓位状态
- M07 [websockets 异步客户端](https://websockets.readthedocs.io/en/stable/reference/asyncio/client.html)　公共 TLS 行情连接和连接超时；交接包运行时固定版本并实测
- M08 [websockets 发布页](https://pypi.org/project/websockets/)　Python 可选行情依赖，独立安装，不接入账户
- M09 [Bybit 保险池](https://bybit-exchange.github.io/docs/v5/market/insurance)　隔离池与共享池更新频率不同，不能把共享余额当实时数据
- M10 [Bybit 保险池推送](https://bybit-exchange.github.io/docs/v5/websocket/public/insurance-pool)　共用池不推送保险池余额，ADL 频道与保险池余额频道需区分
- R62 [Bybit 破产价](https://www.bybit.com/en/help-center/article/Bankruptcy-Price-Perpetual-and-Expiry-Contracts)　破产价与强平触发阈值区分，币本位按倒数价格变化
- M11 [币安币本位标记价](https://developers.binance.com/docs/derivatives/coin-margined-futures/market-data/rest-api/Get-Funding-Info)　premiumIndex 的 markPrice、lastFundingRate、nextFundingTime 属于不同字段
- M12 [币安公开行情端点](https://github.com/binance/binance-spot-api-docs/blob/master/faqs/market_data_only.md)　现货 bookTicker 与交易对资料的只读入口
- M13 [币安现货市场数据](https://developers.binance.com/en/docs/binance-spot-api-docs/rest-api/market-data-endpoints)　显示的一档报价不等于逐笔成交或跨腿同时性
- R26 [Bybit 抵押品资格变动](https://announcements.bybit.com/en/article/discontinuation-of-movr-init-slx-core-as-collateral-and-lending-asset--art1989e3d7be28/)　2026-12-25 公告，12-28 停借贷，12-31 取消相关 UTA 借贷抵押品支持，不等同永续下架
- R27 [Bybit SONIC 调整](https://announcements.bybit.com/en/article/sonic-discontinued-as-a-collateral-and-lending-asset--art4d0577718526/)　SONIC 相关抵押及借贷资格变动，不能假设现货可抵空头
- B28 [币安 INIT 杠杆交易调整](https://www.binance.com/en/support/announcement/detail/90398ab833ac40a19203b2f75474c107)　12 月 22 日移除两种杠杆模式的 INIT 交易对，区别于现货或永续下架
- B29 [Coinone 终止 INIT 支持公告](https://coinone.co.kr/info/notice/6082)　12 月 24 日公告称网络异常期间暂停提币，韩国平台退出计划
- B30 [Bitget INIT 网络充提暂停](https://www.bitget.com/zh-CN/support/articles/12560603903440)　12 月 16 日开始暂停，不能据此推断其他平台状态或断定尚未恢复
- A25 [Python 3.11 异步任务](https://docs.python.org/3.11/library/asyncio-task.html)　超时上下文和任务取消行为
- A26 [CPython 取消竞态记录](https://github.com/python/cpython/issues/86296)　wait_for 在特定时序可能吞掉取消，不能独立证明一次退出故障的原因

## 验收记录

随包的 [validation.json](validation.json) 记录了交付前公开行情测试、断流与退出记录。2.0 的一次 90 分钟测试在结束时未能正常退出。2.1 先将会话标成停止，再检查所有连接是否如期回收。运行结束还应确认退出码、日志最后一行的 shutdown_clean 和对应进程。若心跳到期、无退出记录、最后状态异常或进程仍存在，均需标明中断。重启时先确认上一进程状态。任何 24 小时连续运行结论需由所在 VM 实测。

长测版结尾的 coverage 给出各来源缺口与缺口并集。对相邻检查不超过 1,500 毫秒的间隔用前一检查结果近似，超过则单列 unobserved_ms。包含首次订阅，源间缺口相互重叠。分钟摘要和 coverage 均无法证明中间每笔报价完整。宽表同时保留进出方向的盘口四价、数量、时间和可得的步长、金额约束。history 只筛选报价，不判断交易资格。

账户请看 [只读账户](只读账户.md)。币安默认独立钱包。标准组合模式使用 --binance-pm。Bybit 和 OKX 公开抵押分档可直接用 `python -m muse_watch.collateral Bybit BTC --amount 0.1` 和 `python -m muse_watch.collateral OKX BTC --amount 0.1` 单独查阅。

### 区分三份公开复核

| 记录 | 应核实的内容 | 能力边界 |
|---|---|---|
| [depth_validation.json](depth_validation.json) | 两次反向盘口测量分开记录。八小时一段有 1,920 个采样点，18 币合计 34,560 条，其中 11,582 条因时间等因素无法估价 | 进程按时采样也可能无法给持仓估价，优先关注自己的持仓是否在缺口里 |
| [session_validation.json](session_validation.json) | 公开联测分别记录计划时长、实际退出与各路回执。先核收尾和缺路，再核紧急提示 | 运行结束返回 0 仍可能有待复核事件。公开测试没有开启账户通道 |
| [basis_validation.json](basis_validation.json) | 检查本地现货、合约与指数可分解的记录，以及宽表可见的四边数量。字段规则见 [价差拆分](价差拆分.md) | 指数缺失、时钟不同或币种不一致都可能使解释失效。程序不判定被盗、违约或真实流动性 |

这些文件只回答交付前的运行情况。到 VM 后先记下当前 UTC、软件版本和本轮计划，再检查每条启用的通道。记录最近一次有效账户读数、交易所标记、空单数量、可用抵押、双方时差及数据缺口。若只读账户没有覆盖某产品，不把它当作零仓位。按 [交接单](先交给Muse.md) 逐项验收一次 24 小时运行。任何未发送的提示都明确标注“未送达”。

### 本地接续演练

第一次七路公开联测在结束前遇到 SOLUSD 的两腿时间差，watch 和总会话都返回 2，关闭资源成功。第二次只续看 watch，使用同一个测试数据库、新日志编号。数据库保留上一次末尾序号 7，下次从 8 开始。两次记录间隔 43.032 秒没有观察，不能算成正常在线或持续错价。第二次开始后约 15 秒出现第一次信号消退，稍后又发生了一次报价错时并再次消退。

第二轮子进程返回 0，总会话仍返回 2，因为过程里有数据缺口。请把三件事分开汇报。

1. 进程和资源是否正常结束，核对每一路的退出码和结束行。
2. 哪些时间没有可用的行情、账户或双腿配对，哪些信号曾消退或再次出现。
3. 账户状态是否实际可见，告警是否确实送达。信号消退不等于持仓已处理。

[接续核验](restart_validation.json) 可核对这两次的记录。跟踪游标时，日志内的 `receipt_seq` 每轮从头起算，市场数据库的事件序号跨轮延续。不要拿上一份 receipt 的序号去跳过新日志开头。
