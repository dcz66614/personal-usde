# Personal USDe

独立的 Python 3.11+ 研究工具。只使用标准库，离线部分不需安装依赖、API Key、交易所账户或本地服务。程序没有下单、改杠杆、资金划转或调用大模型的接口。原项目、路由和机器关机设置均无需改动。

## 先看结果

- 解压整个目录，双击 [先看这里.html](先看这里.html)。首屏是摘要，往下可调整保证金、摩擦和名义额，搜索币种、查看各档折算率，继续下滑即为报告全文。页面静态，不联网更新，外部引用仅在点击后打开。
- [研究报告.md](研究报告.md) 解释 USDe、三家规则、资金费和极端行情。所有时间按 UTC。链接到外部站点的值可能变化，结果以打包这次的时间戳为准。
- 双击 paper.cmd 跑七个离线场景。双击 scan.cmd 会向三家交易所请求公开产品、盘口和历史费率。成功时打开本次结果。无需提供账户信息。网络被限制时，保留错误，不更换地区或绕开访问控制。
- 原始公开数值压缩保存在 data/，含来源 URL、采集起止时间和接口原响应的 SHA-256。为了缩小体积只保留模型用到的字段，原响应哈希属于采集收据，不能用整理后的数据逆推。evidence/ 下是可用 Excel 打开的 UTF-8 CSV 和静态快照。output/ 由命令按需创建，可以重算。

## 运行命令

以下在本目录 PowerShell 中执行。Windows 用 py -3，其他环境可换成 python3。使用项目目录外的 Python 时也无需安装本项目。

```powershell
py -3 -X utf8 -m lab
py -3 -X utf8 -m lab shock --notional 100 --cash 150 --spot 2 --mark 2.2 --mm 0.03
py -3 -X utf8 -m lab replay --venue OKX --coin SOL --budget 200 --retained 0.2 --child 100
py -3 -X utf8 -m lab replay --venue OKX --coin SOL --move 15
py -3 -X utf8 -m lab replay --venue OKX --coin SOL --delay 300
```

paper 将七条事件账本写到 output/paper.json。shock 的 cash 是买完现货和扣掉入场费后真正可用的自由现金，spot 和 mark 是相对初始价的倍数。replay 用第一轮和最后一轮匹配盘口，支持 BTC、SOL、DOGE、SUI、ENA、ARB、APT、LINK。每次情景覆盖 output/replay.json。

replay 是成交敏感性试验，没有入场授权含义。显式假定开仓挂在现货买一、平仓挂在卖一且给定子单全部成交，第二腿按相应历史可见盘口模拟限价 IOC，同一快照内消耗过的深度不复用。retained 表示剩余深度比例，move 是不利位移 bp，delay 是虚拟对冲延迟 ms。未计资金费、排队、借息和跨快照的动态变化。未成交对照的损益为零。HALTED 或 RECONCILE 时要看 delta 和 journal，net 为空代表尚未确认，不能当成零。盘口标志会原样附带，故意施加成交假设的路径绝不会向扫描器回写通过结论。

### 公开只读扫描

```powershell
py -3 -X utf8 -m lab scan --coins SOL,DOGE,ENA --venue all --budget 200 --equity 2000
py -3 -X utf8 -m lab scan --venue OKX --coins SOL --fees 8 10 2 5
py -3 -X utf8 -m lab leaders --limit 5
```

- scan 接受 1–25 个币名，分别传 OKX、Bybit、Binance 或 all。budget 为每个独立情景的目标现货本金，equity 为该情景总权益。fees 依次是现货挂单、现货吃单、永续挂单、永续吃单的 bp 数值；用于当次所有所选场所，覆盖时宜单独指定场所。筛选仍以四腿吃单为门槛。
- leaders 获取 Bybit 同名 USDT 线性永续与现货交集，对展示费率按返回的实际周期换算成仅用于排序的日等效数，再对前 1–15 个核查已结算历史和双腿深度。排序不是收益预测。三家扩展扫描的全表是独立的一次性研究脚本 research.wide。
- 每个命令运行一轮后退出，没有计划任务。输出 output/scan.html、scan.json 或 leaders.html、leaders.json。不要用旧快照替代当前状态。正常拒绝机会时返回 0，网络、参数或数据错误返回非零，已取得的部分结果仍可核查。没有给出当前账户认证和可执行指令的选项。
- 审查结果可选参数 --notes 文件路径。格式见 [review.example.json](review.example.json)。样例已经过期并故意带风险，不能放行。键为场所加冒号加币名，at、expires 为 UTC 毫秒，窗口不超过 15 分钟，证据不能为空，flags 非空即阻断。不要填密码、钱包地址或 API Key。模型只能提供审查文本，程序不会验证证据真实性和署名，不能靠一份 JSON 开通交易。

### 看懂拒绝原因

| 标记 | 含义 |
|---|---|
| NET_HURDLE / HISTORY_GAP | 四周保守收益不足或数据覆盖不全 |
| SHALLOW / WIDE / NO_STRESSED_EXIT | 20 bp 四向深度不足、点差宽，或撤量后无法完整往返 |
| DEPTH_SHOCK / SIZE_LIMIT | 压力滑点上升过多或币数超过现金、集中度、深度之一 |
| NO_EXCHANGE_TIME / STALE_OR_CLOCK / SKEW | 时间戳缺失、过期、时钟异常或两腿偏时过大 |
| MARK_GAP / INDEX_GAP / BASIS_DISLOCATION | 标记、指数、期现中价关系异常 |
| UNVERIFIED_MAINTENANCE / COLLATERAL_UNKNOWN_OR_RESTRICTED | 维持档或可用质押未确认 |
| BUFFER_* / INSUFFICIENT_CAPITAL | 一个或多个压力场景不满足，或现货本金不足 |
| REVIEW_MISSING / REVIEW_EXPIRED / VETO | 缺少有效审查或上游提出否决 |
| BLOCK / REVIEW_ONLY | 拒绝或仅供下一步审核，二者均不产生订单 |

## 离线复核

```powershell
py -3 -X utf8 -m unittest discover -s tests
py -3 -X utf8 -m research.analyze output/rebuild
py -3 -X utf8 -m research.dashboard output/rebuild output/report.html
py -3 -X utf8 -m research.verify
py -3 -X utf8 -m research.reproduce
```

研究模板与正文针对本次日期和预设样本，不能直接替换新日期数据后沿用原有叙述。verify 检验分发清单、数据范围、时间和关键统计。reproduce 禁用常见联网入口，在临时目录重建并逐字节比对 CSV、结果 JSON、事件账本和 HTML。单元测试使用本地快照与固定事件，不会发出网络请求。UI 检查脚本是开发期附加项，阅读不需要 Playwright。

| 文件 | 可以复核什么 |
|---|---|
| evidence/panel_weekly.csv、wide_weekly.csv | 每个场所每个币每周的资金费 bp，空白代表缺失 |
| evidence/panel_lookback.csv、wide_lookback.csv | 上周第一名下一周的新开一轮成本，非连续持仓 |
| evidence/binance_hold.csv | 持币数固定的 7/28/84 天代理收益、成本和标记峰值 |
| evidence/tail_forward.csv | 超费周筛选后的下一周，含实际基差变化和结算价代理 |
| evidence/core_depth.csv、tail_depth.csv | 目标金额 50/200/500/2000 的四腿逐档成本、压力和通过次数 |
| evidence/collateral_bands.csv、margin_examples.csv | 公开折算阶梯、维持率、张数换算和抓取时间 |
| evidence/stress.csv、incident_minutes.csv | 零质押压力和 2025-10-10 分钟事件 |
| evidence/results.json、scan.html、leaders.html、paper.json、replay.json | 汇总、两次公开扫描样张和离线事件回放 |
| evidence/acceptance.md、scope.md、manifest.sha256 | 验收、边界和分发文件校验 |

## 可复现实验的界限

在线采集脚本只用于有意重新做公开研究。每次写入新目录，拒绝覆盖已有目录。历史接口有回溯上限，未来重跑不能保证取得相同数据。research.panel 是结算与折算表，research.snapshot 是产品、保证金与事件，research.paths 是固定面板价格，research.wide 是当前产品交集，research.tail 是条件样本，research.tape 是有次数上限的盘口采集。分析脚本默认读取本包固定目录，不会自动调用采集。详见验收记录中的命令。

所有输入均为外部公开研究数据或注明的测试事件。没有点时完整的下架历史、私有订单回报、真实账户保证金和真实成交记录。无盈利、安全或交易可行性保证。
