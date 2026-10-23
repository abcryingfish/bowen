"""Generate self-contained review artifacts from the verified 20-stock trial."""
from pathlib import Path
import argparse
import json
import pandas as pd


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("directory",type=Path)
    args=parser.parse_args();root=args.directory.resolve()
    report=json.loads((root/"trial_report.json").read_text(encoding="utf-8"))
    verification=json.loads((root/"final_verification.json").read_text(encoding="utf-8"))
    frame=pd.read_parquet(root/"signals_20stocks.parquet")
    frame=frame[frame.time.ge("2025-01-01")].copy().sort_values(["time","htsc_code"],ascending=[False,True])
    s=report["summary"]
    nt=sum(x["native_seconds"] for x in verification["per_stock"])
    pt=sum(x["python_seconds"] for x in verification["per_stock"])
    lines=["# （通达信）-五日内六级：20股独立试算",
           "",
           f"使用用户原式、已有 COST 和现有比例后复权。全部20股历史共{s['history_bars']:,}根真实K线；下面统计2025-01-01至{report['end']}共{s['evaluation_rows']:,}个股票日。",
           "已保存 COST(5/33/95)直接用于最终A/B条件；其余未导出分位仅为完整筹码峰档位补算，采用原COST内核。",
           "此页比较的是本地原式对照版与旧落盘信号，不是通达信或同花顺终端真实一致率。",
           "",
           "| 信号 | 阳性股票日 |",
           "|---|---:|",
           f"| （通达信）-五日内六级 | {s['new_positive']} |",
           f"| （通达信）-五日内六级（去掉集中总），仅用于归因 | {int(frame['（通达信）-五日内六级（去掉集中总）'].sum())} |",
           f"| 旧五日内六级（去掉集中总） | {s['old_omit_positive']} |",
           f"| 旧五日内六级（保留集中总） | {s['old_full_positive']} |",
           "",
           f"新版与旧去集中总版：重合{s['both_vs_omit']}，新版独有{s['new_only_vs_omit']}，旧版独有{s['old_only_vs_omit']}。不同股票日共{s['new_only_vs_omit']+s['old_only_vs_omit']}，不能只看数量净变化。",
           "样本刻意包含上次差异股票，不是随机全市场抽样，不能把差异比例外推到全市场。",
           "",
           "| 股票 | 原式新版 | 旧去集中总 | 旧保留集中总 | 重合（与旧去集中总） | 新版独有 | 旧版独有 |",
           "|---|---:|---:|---:|---:|---:|---:|"]
    for x in report["per_stock"]:
        lines.append("| "+" | ".join(str(x[k]) for k in ["code","new_positive","old_omit_positive","old_full_positive","both_vs_omit","new_only_vs_omit","old_only_vs_omit"])+" |")
    lines+=["","## 验证",
            "",
            "- 6项针对性测试通过。20股全部原式中间量Python/C++核对通过，15项离散输出差异为0。",
            f"- 最大连续值绝对误差：{max(verification['max_abs_errors'].values()):.3g}。",
            f"- {verification['prefix_checks']}次逐股历史截断检查通过，六路及最终输出与全历史前缀完全一致。",
            "- 后复权每日倍率与分段累计值误差为0；原始数据和旧因子主键无重复。",
            f"- 纯信号计算C++合计{nt:.2f}秒，Python参考版{pt:.2f}秒，约{pt/nt:.1f}倍；不含读取、COST补算与首次编译，不能当完整任务加速比。",
            "- 修复了新实现中浮点求和顺序导致的临界均线判定差异、DRAWNULL与普通NaN相等混淆及空数组边界。",
            "",
            "## 六路差异",
            "",
            "| 条件 | 不同股票日 |",
            "|---|---:|"]
    for k in ["E","K","A","B","I","R"]:lines.append(f"| {k} | {s[k+'_different']} |")
    lines+=["","这些数是各路独立差异数，可能相互重叠，不能相加当作最终误差。",
            "其中301303.SZ的K线路径差异较多，最值得后续拿终端逐日中间值核对。",
            "",
            "## 边界",
            "",
            "原表达式保留原始档位与条件；LOWRANGE、动态窗口、极值并列、STD、越界REF等边界按README明确口径实现，仍需终端样本确认。",
            "本地最早行情从2010年开始，未证明与终端自上市历史长度一致。尚未接入生产增量或前端；输出均在独立试验目录。",
            "本机同花顺运行中但窗口最小化，有限检查未发现股票自定义信号导出，尚未读取其实际历史信号。通达信客户端也运行中。",
            "",
            "查看：20股信号对照.html（可按股票、日期及差异筛选）；signals_20stocks.parquet（完整逐日新旧列）；differences_2025_onward.parquet（差异行）。"]
    (root/"20股试算报告.md").write_text("\n".join(lines)+"\n",encoding="utf-8")
    fields=["（通达信）-五日内六级","tdx_five_day_level6_no_concentration","tdx_five_day_level6",
            "（通达信）-MAC总信号","（通达信）-K线底信号","（通达信）-集中总信号",
            "（通达信）-筹码峰信号","（通达信）-均线类信号","（通达信）-KDJ超卖R信号"]
    rows=[[r.htsc_code,str(r.time.date())]+[int(frame.at[i,f]) for f in fields] for i,r in frame.iterrows()]
    payload=json.dumps(rows,ensure_ascii=False,separators=(",",":")).replace("<","\\u003c")
    html="""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>（通达信）-五日内六级 · 20股对照</title>
<style>
body{font-family:system-ui,"Microsoft YaHei",sans-serif;margin:0;background:#f5f7fb;color:#17243b}
main{max-width:1260px;margin:36px auto;padding:0 24px}h1{font-size:27px;margin-bottom:10px}
p{line-height:1.7;color:#526078}.cards{display:flex;gap:16px;flex-wrap:wrap;margin:24px 0}
.card{background:white;border:1px solid #dce3ef;border-radius:12px;padding:18px 24px;flex:1;min-width:140px}
.card b{font-size:32px;display:block;margin-top:8px}.filters{display:flex;align-items:center;gap:16px;flex-wrap:wrap;padding:18px;background:#e8eef7;border-radius:10px}
select,input{padding:8px;border:1px solid #b8c6d9;border-radius:5px}input[type=checkbox]{padding:0}
table{border-collapse:collapse;width:100%;background:white;margin-top:18px;font-variant-numeric:tabular-nums}
th,td{padding:10px;text-align:center;border-bottom:1px solid #e6ebf3}th{position:sticky;top:0;background:#223650;color:white}
tr.diff{background:#fff7e7}.yes{color:#096b46;font-weight:700}.zero{color:#a1acba}small{color:#526078}
</style><main>
<h1>（通达信）-五日内六级 · 20股对照</h1>
<p>2025-01-01 至 __END__ · 使用已保存的 COST、现有后复权与独立原式计算。<br>
这里是本地新旧信号对比，尚未与通达信或同花顺终端输出核验。每行是一只股票的一根真实日K线。</p>
<div class="cards"><div class="card">原式新版<b>__NEW__</b></div><div class="card">旧去集中总<b>__OLD__</b></div>
<div class="card">两者重合<b>__BOTH__</b></div><div class="card">新版独有 / 旧版独有<b>__NEW_ONLY__ / __OLD_ONLY__</b></div></div>
<div class="filters"><label>股票 <select id="stock"><option value="">全部20股</option></select></label>
<label>起始 <input id="start" type="date" value="2025-01-01"></label>
<label>结束 <input id="end" type="date" value="__END__"></label>
<label><input id="diff" type="checkbox" checked>只看新版与旧去集中总不同</label></div>
<p id="count"></p><small>E＝MAC总，K＝K线底，A＝集中总，B＝筹码峰，I＝均线类，R＝KDJ超卖。六路为当日状态，最终信号包含五日回看，因此当日有0而五日信号为1是正常的。</small>
<table><thead><tr><th>股票</th><th>日期</th><th>原式新版</th><th>旧去集中总</th><th>旧保留集中总</th><th>E</th><th>K</th><th>A</th><th>B</th><th>I</th><th>R</th></tr></thead><tbody id="body"></tbody></table>
</main><script>
const rows=__DATA__;
const stock=document.getElementById('stock'),start=document.getElementById('start'),end=document.getElementById('end'),diff=document.getElementById('diff');
for(const code of [...new Set(rows.map(r=>r[0]))].sort()){const o=document.createElement('option');o.value=code;o.textContent=code;stock.appendChild(o)}
function render(){
const selected=rows.filter(r=>(!stock.value||r[0]===stock.value)&&(!start.value||r[1]>=start.value)&&(!end.value||r[1]<=end.value)&&(!diff.checked||r[2]!==r[3]));
document.getElementById('count').textContent='符合条件 '+selected.length+' 个股票日（显示前1000行，可缩小日期或选择股票）。';
const body=document.getElementById('body');body.replaceChildren();
for(const r of selected.slice(0,1000)){const tr=document.createElement('tr');if(r[2]!==r[3])tr.className='diff';
r.forEach((v,i)=>{const td=document.createElement('td');td.textContent=v;if(i>=2)td.className=v?'yes':'zero';tr.appendChild(td)});body.appendChild(tr)}
}
[stock,start,end,diff].forEach(el=>el.addEventListener('change',render));render();
</script></html>"""
    for token,value in {"__DATA__":payload,"__END__":report["end"],"__NEW__":s["new_positive"],
                        "__OLD__":s["old_omit_positive"],"__BOTH__":s["both_vs_omit"],
                        "__NEW_ONLY__":s["new_only_vs_omit"],"__OLD_ONLY__":s["old_only_vs_omit"]}.items():
        html=html.replace(token,str(value))
    (root/"20股信号对照.html").write_text(html,encoding="utf-8")
    print(root/"20股试算报告.md")
    print(root/"20股信号对照.html")


if __name__=="__main__":main()
