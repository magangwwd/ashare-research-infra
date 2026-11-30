"""Offline descriptive review; never changes the frozen strategy."""
import csv, json, sys, os
from pathlib import Path
from collections import defaultdict
p=Path(sys.argv[1])
s=json.loads((p/'summary.json').read_text())
assert s['mode']=='PAPER_REPLAY'
with (p/'trades.csv').open(encoding='utf-8-sig',newline='') as f:
    trades=list(csv.DictReader(f))
groups=defaultdict(list)
for t in trades:
    groups['方向 '+t['side']].append(float(t['net']))
    groups['退出 '+t['reason']].append(float(t['net']))
    groups['月份 '+t['time'][:7]].append(float(t['net']))
stats={k:dict(count=len(v),net=sum(v),losses=sum(x<0 for x in v)) for k,v in sorted(groups.items())}
report=dict(strategy=s['strategy'],start=s['start'],last_bar=s['last_bar'],summary=s,breakdown=stats,
    lessons=['统计仅描述样本，不代表因果或未来收益','重点复核亏损集中方向、退出原因和时期','至少12周及100笔后才进行初步考核；另需独立样本、成本敏感性和盘中风险检验','不得根据本轮结果自动修改策略或提高杠杆'],
    commit=os.environ.get('GITHUB_SHA'),run_id=os.environ.get('GITHUB_RUN_ID'))
(p/'review.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
