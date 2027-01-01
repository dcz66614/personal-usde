# 交付验收记录

2026-12-27 UTC。验收范围是公开研究、只读 MVP、离线模拟和证据复算。所有平台资格、费率、保证金档、行情和结算数据均为外部研究输入。没有接入个人账户、私有仓位、公告模型、正式撮合或真实交易。研究通过不表示允许交易。

## 数据采集与结果

工作目录为 Downloads 下独立的 Personal-USDe。直接使用 Python 3.14.4 标准库 HTTPS GET，无交易 SDK、令牌或自定义跳转，访问的市场数据主机限 www.okx.com、api.bybit.com、api.binance.com、fapi.binance.com。网页研究采用公开官方资料，出处见研究报告中的段内链接，页面抓取与原始 API 数据分开。没有发送项目文件或密钥。

| 已运行命令 | 退出 | 观察 |
|---|---:|---|
| py -3.14 -m research.tape data/tape --rounds 24 --spacing 75 | 0 | 02:15:44–02:44:33 UTC，24 批，576 组，原始请求错误 0 |
| py -3.14 -u -m research.panel data/panel 2026-12-27 | 0 | 75 / 78 组有覆盖，19,420 条；TON 三个缺口原样保留 |
| py -3.14 -u -m research.snapshot data/catalog | 0 | 同名交易对 217 / 270 / 344，保证金示例与 2025-10-10 事件 |
| py -3.14 -u -m research.wide data/wide | 0 | 829 / 831 组，120,701 条；STRN 与 FET 的覆盖不足 |
| py -3.14 -u -m research.paths data/paths | 0 | 25 个币，三类 4h K 线，逐条核对结算 |
| py -3.14 -u -m research.tail data/tail | 0 | 62 个场所币种、248 份额外双腿快照和 46 个次周样本 |
| py -3 -X utf8 -m lab scan --coins SOL,DOGE,ENA | 0 | 02:29:58 UTC，9 个 BLOCK，未开任何交易 |
| py -3 -X utf8 -m lab leaders --limit 5 | 0 | 02:30:09 UTC，Bybit 270 组初筛、5 组复核，均 BLOCK |

以上采集命令记录原始过程。采集目录不可覆盖，市场现况也在变化。复算同一结果请用下方离线命令。

## 可执行验证

| 命令 | 退出 | 观察 |
|---|---:|---|
| py -3 -X utf8 -m lab paper | 0 | 七组确定性场景，完整退出 −0.443150 USDT，真空残余 +0.6，ADL 复平后仍锁定 |
| py -3 -X utf8 -m lab shock | 0 | 最低现金边界 141.7526，现金 150 时余量 +8.00 |
| py -3 -X utf8 -m lab replay | 0 | 默认 SOL 反事实重放 −0.553031 USDT，净 Delta 0 |
| py -3 -X utf8 -m lab replay --move 15 | 0 | 保护限价触发，HALTED，损益空缺 |
| py -3 -X utf8 -m lab replay --delay 300 | 0 | 超时，RECONCILE，损益空缺 |
| py -3 -X utf8 -m research.analyze evidence | 0 | 24 轮全量复算，长尾条件组中位 16.9745 bp |
| py -3 -X utf8 -m research.dashboard | 0 | 单文件页面，全部数据内嵌，不加载外部脚本和字体 |
| py -3 -m compileall -q lab research tests | 0 | 编译成功 |
| py -3 -X utf8 -m unittest discover -s tests | 0 | Python 3.14.4，48 项通过，含 96 组金额/场所/币种回放 |
| Python 3.11.15 同参数 unittest | 0 | 48 项通过 |
| py -3 -X utf8 -m research.reproduce | 0 | 两个 Python 版本均复算 15 份结果及完整 HTML，逐字节一致 |
| playwright-cli.cmd -s=usdelocal --raw run-code --filename=../tests/ui-check.js | 0 | Edge 隔离预览，1440 与 390 像素，7 节全文、筛选、翻页、压力及阶梯，控制台 0 错误 0 警告 |

本机 Python 3.11.15 的实际可执行文件为 C:\Users\Du200\AppData\Roaming\uv\python\cpython-3.11.15-windows-x86_64-none\python.exe。界面测试采用 127.0.0.1 的临时预览，仅提供生成的 HTML。测试浏览器及预览均已关闭。开发预览和早期局部输出不属于分发物。

## 错误记录和仍有的限制

- py -3.11 -V 和早期 py -3.11 -c 探针退出 1。Windows 启动器未匹配单独的 3.11 运行时，改用安装目录中的解释器绝对路径。py -3 对应 3.14.4。
- 首次批量回放未捕获 Binance BTC 50 USDT 的最小下单量或金额错误，探针退出 1。保留拒绝并将此分支写成显式回归测试。默认测试不需要网络。
- 第一版断网复算过早拦截 Windows asyncio 创建本地事件循环的连接，退出 1。改为先启动事件循环再阻止重建阶段联网。随后检查发现直接调用与 CLI 对预算 200 的 JSON 类型不一致，退出 1。已统一序列化并通过跨版本逐字节重建。
- Playwright CLI 首次访问 file URL 报协议受限，CLI 自身退出 0。改为仅本机预览同一 HTML 后验证成功。未声称通过该工具直接验证 file 协议。
- 原 TON 代码在 OKX 返回 51001，其余两家无结算，未补零。搜索引擎个别精确词条无结果，改查 Ethena 官方文档索引与具体页面。透明度数据来自带时标的公开网页快照，动态重开未稳定返回数值。
- 不把现有产品的幸存者样本、小时或四小时成交代理和短时盘口，推断为连续可成交回测。人工注入事件验证逻辑，真实账户、队列、手续费、跨币保证金、断线时延、成交与 ADL 均未实测。研究状态拒绝自动转入实盘。

两个任务及依赖见 scope.md。离线独立复核入口为 py -3 -X utf8 -m research.verify 和 py -3 -X utf8 -m research.reproduce。进一步的研究应在固定新样本窗口先留存当时的规格、折价变更和成交队列，再比较净收益与未对冲持续时间，不应据现有结果开仓。
