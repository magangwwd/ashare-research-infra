# OKX BTC-USDT-SWAP paper trading v1

独立研究项目，初始虚拟资金 1000 USDT。仅 OKX 公共行情 GET；没有下单功能、真实交易密钥或交易账户访问。与现有 btc-quant 和 A 股项目独立。

- 固定起点 2026-11-30 11:00 SGT，每次重放已收盘 1H K 线。属于规则回放，不是实时成交，缺失或过期行情时失败，不伪造数据。
- MA5/20 交叉，下一根开盘模拟进入，同小时止损1%、止盈2%或收盘退出，双触发止损优先。费用假设：单边手续费0.05%、滑点0.02%、每笔资金费缓冲0.03%。
- 单笔风险预算1%，每日2%，已实现回撤8%，杠杆上限3倍。连续 BTC 数量近似，不模拟交易所最小张数、强平、实际资金费或盘中净值；风险预算并非硬性保证。
- 本地自检：python okx-btc-paper-trading/paper.py --fixture --out /tmp/paper-test 。人工测试不计入交易账户。
- 工作流：.github/workflows/okx-btc-paper-trading.yml ，main 每小时17分（UTC）及手动运行，PR 仅运行无密钥自检。
- 复用现有 GDRIVE_RCLONE_CONFIG_B64 Secret 和 gdrive remote。目标 gdrive:BTC_Quant_System_OKX/okx-btc-paper-trading/runs/run_<id>_<attempt> 。每次完整快照，immutable copy + download check；不使用 sync/delete，不提交交易记录到公有仓库。不要将不同快照重复累加。
- 产物：trades.csv、journal.csv、summary.json、review.json。Google Sheets 账本为独立查看入口，暂未自动写回原生表格；Drive CSV/JSON 为运行记录。
- 至少12周和100笔，独立样本及成本敏感性测试后评估。禁止自动调参或转实盘，稳定盈利无法保证。
- OKX API：https://www.okx.com/docs-v5/en/
