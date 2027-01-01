# 附加校验脚本

这些是交付前在 output/ 使用过的校验脚本副本，保留在这里方便复核。临时目录、虚拟环境、会话日志和旧版运行中间文件无需随包分发。常规验收从 [使用说明](../../V2-使用说明.md) 开始。

在完整解压的根目录运行。以下命令按需逐条执行。运行前先校验原始文件，若 output/ 下存在同名输出请另选一份全新解压目录。PowerShell 中的 PYTHONPATH 只为当前终端提供本项目模块的路径，所有脚本使用本地文件。

```powershell
$env:PYTHONPATH=(Get-Location).Path
py -3 -X utf8 -B v2evidence/checks/check_version.py
py -3 -X utf8 -B v2evidence/checks/check_instructions.py Muse-USDe
py -3 -X utf8 -B v2evidence/checks/format_check.py inputs
py -3 -X utf8 -B v2evidence/checks/format_check.py last
py -3 -X utf8 -B v2evidence/checks/upper71.py
```

- 日期复核核对 2,962 个记录、字段差异和所需页。程序打印差异，不会修改原表。正式全量复算采用严格相等。
- 格式检查分为两段。inputs 读取较早结束的归档，last 读取最后两组归档和全部结果表、证据 JSON。统计包括 gzip 解压字节，CSV 的列宽和表头，JSON 有限数字。它们只能核对文件结构。
- upper71 取完整的高位组和全部日标记，另写 output/upper71/sentinel_summary.csv。此处有三条规则、三条压力线，不能替代主表中用低位组估算额外提醒的部分。

## 另一解释器上的数值诊断

仅在已安装 CPython 3.11 且希望核对时使用。下面有意只取采集已先结束的 416 份结果。文件应写入一个新的 output/portFixed。大量计算可能需要十几分钟或更久。不要跳过命令中的依赖阶段。

```powershell
py -3.11 -X utf8 -B -u -m survival.reproduce --new output/portFixed --stages base hold premium micro weekly wwait ptsize venues windows curves triage needle krw queue intraday reprice capacity forward exitcheck
py -3 -X utf8 -B v2evidence/checks/compare_versions_fixed.py
```

第二条的 unequal 是字节有差异的文件数。peak 是所有可配浮点字段中，绝对差除以 1 与两端绝对值三者中最大值的最大结果。material 会指出超过 10⁻⁸ 的字段或结构与类别差异。诊断仅帮助定位，不能代替原校验清单或完整复算时的逐字节比较。Windows 参考环境与实际结果见 [执行记录](../acceptance.md)。
