(()=>{

"use strict";
const id = s=>document.getElementById(s);
const esc = s=>String(s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
const catalog=[
 ["300750","宁德时代","新能源"],["002594","比亚迪","新能源"],["688981","中芯国际","半导体"],["600519","贵州茅台","食品饮料"],["600036","招商银行","银行"],["002371","北方华创","半导体"],["000858","五粮液","食品饮料"],["601398","工商银行","银行"],["300014","亿纬锂能","新能源"],["600584","长电科技","半导体"],["000333","美的集团","家电"],["601899","紫金矿业","有色金属"],
 ["601318","中国平安","保险"],
 ["600030","中信证券","证券"],
 ["300059","东方财富","证券"],
 ["601166","兴业银行","银行"],
 ["600000","浦发银行","银行"],
 ["000651","格力电器","家电"],
 ["600690","海尔智家","家电"],
 ["600887","伊利股份","食品饮料"],
 ["603288","海天味业","食品饮料"],
 ["600276","恒瑞医药","医药"],
 ["300760","迈瑞医疗","医疗器械"],
 ["603259","药明康德","医药"],
 ["601012","隆基绿能","光伏"],
 ["300274","阳光电源","光伏"],
 ["600438","通威股份","光伏"],
 ["002475","立讯精密","消费电子"],
 ["002241","歌尔股份","消费电子"],
 ["000725","京东方Ａ","显示面板"],
 ["688012","中微公司","半导体"],
 ["603501","豪威集团","半导体"],
 ["600900","长江电力","电力"],
 ["601088","中国神华","煤炭"],
 ["600028","中国石化","石油化工"],
 ["601857","中国石油","石油化工"],
 ["601919","中远海控","航运"],
 ["601766","中国中车","轨道交通"],
 ["600031","三一重工","工程机械"],
 ["000157","中联重科","工程机械"]
].map(([code,name,sector])=>({code,name,sector}));
const styleIndex=0;
const factors=[
 ["风格因子",["成长","质量","估值","动量"],[35,25,20,20],["收入与利润增长","盈利质量与稳定性","相对估值吸引力","中期价格强度"]],
 ["板块评分",["板块趋势","资金活跃度","上涨广度"],[40,35,25],["板块指数趋势","板块成交活跃程度","上涨成分股占比"]],
 ["个股技术面",["趋势强度","量价配合","波动稳定性"],[45,30,25],["均线方向与斜率","量价变化的同步性","价格波动的稳定程度"]],
 ["板块内表现",["超额收益","相对成交活跃度","涨幅分位"],[40,30,30],["相对板块的收益","换手活跃度在同行中的位置","在模拟板块全体成分中的涨幅分位"]],
 ["大盘环境",["指数趋势","市场广度","流动性"],[40,35,25],["宽基指数走势","市场上涨股票占比","全市场成交活跃度"]],
 ["短期信息",["利好推动","风险可控度"],[55,45],["近五期模拟利好强度","100 减去近五期模拟利空强度"]],
 ["长期趋势",["半年涨幅","长期均线方向","回撤控制"],[40,35,25],["近 120 个交易日累计涨幅","120 日均线较 20 个交易日前的变化","近 120 个交易日最大回撤幅度"]]
];
const totals = [
  {name:"短期总分", components:["个股技术面","板块内表现","大盘环境","短期信息"]},
  {name:"长期总分", components:["风格因子","板块评分","长期趋势"]}
];
const factorIndices = new Map(factors.map(([name], index) => [name, index]));
const dims = [...factors, ...totals.map(({name, components}) => [
  name, components, components.map(() => 1), components.map(label => `取本行「${label}」演示分。`)
])];
const names=["风格因子","板块评分","个股技术","板块内","大盘环境","短期信息","长期趋势",...totals.map(t=>t.name)];
const headlines=[["订单增长带来需求改善","原材料涨价挤压利润"],["产品验证进度提前","交付延迟影响预期"],["渠道库存回落","需求恢复慢于预期"],["产能利用率回升","竞争加剧影响定价"]];
function hash(text){let h=2166136261;for(const c of text)h=Math.imul(h^c.charCodeAt(0),16777619);return h>>>0;}

function longTrend(s) {
  const sample = (field, min, steps) => (min + hash(s.code + "/" + field) % steps) / 10;
  const gain = sample("半年涨幅", -180, 481);
  const slope = sample("长期均线方向", -55, 141);
  const drawdown = sample("回撤控制", 30, 201);
  const grade = value => Math.max(0, Math.min(100, Math.round(value)));
  return [
    {value:grade(50 + gain), explanation:`模拟半年涨幅 ${gain}%。以 50 分为基准，每上涨 1% 加 1 分，下跌则扣分。`},
    {value:grade(50 + slope * 5), explanation:`模拟均线变化 ${slope}%。以 50 分为基准，每上升 1% 加 5 分，下降则扣分。`},
    {value:grade(100 - drawdown * 3), explanation:`模拟最大回撤 ${drawdown}%。从 100 分起算，每回撤 1% 扣 3 分。`}
  ];
}
function parts(s,d){
 if(d>=factors.length)return dims[d][1].map(name=>score(s,factorIndices.get(name)));
 if(d===6)return longTrend(s).map(item=>item.value);
 if(d===4)return [78,67,74];
 if(d===0&&s.code==="300750")return [91,84,67,87];
 return dims[d][1].map(n=>31+hash((d===1?s.sector:s.code)+"/"+n)%66);
}
function divisor(d){return d>=factors.length?dims[d][1].length:100;}
function weightLabel(d,i){return d>=factors.length?`1/${divisor(d)}`:`${dims[d][2][i]}%`;}
function score(s,d){
 const weightedSum=parts(s,d).reduce((sum,v,i)=>sum+v*dims[d][2][i],0);
 return Math.round(weightedSum/divisor(d));
}
function news(s){const t=headlines[hash(s.code)%headlines.length],v=parts(s,5);return [["利好",t[0],v[0],"T−1"],["利空",t[1],100-v[1],"T−2"]];}
const key="ika-demo-pool-v1";
const initialPoolSize=40;
const expandedKey="ika-demo-expanded-to-40-v1";
function readPool(){
  let saved=[];
  try{
    const entries=JSON.parse(localStorage.getItem(key));
    if(Array.isArray(entries)){
      const seen=new Set();
      saved=entries.filter(s=>{
        if(!s || typeof s.code!=="string" || !/^\d{6}$/.test(s.code) || typeof s.name!=="string" ||
            !s.name.trim() || typeof s.sector!=="string" || seen.has(s.code))return false;
        seen.add(s.code);
        return true;
      });
      if(localStorage.getItem(expandedKey)==="1")return saved;
    }
  }catch{/* 本地存储不可用时仍可打开演示。 */}
  const existing=new Set(saved.map(s=>s.code));
  const extra=catalog.filter(s=>!existing.has(s.code)).slice(0,Math.max(0,initialPoolSize-saved.length));
  const expanded=saved.concat(extra);
  try{
    localStorage.setItem(key,JSON.stringify(expanded));
    localStorage.setItem(expandedKey,"1");
  }catch{/* 本次会话仍使用已补齐的股票池。 */}
  return expanded;
}
let pool=readPool();
const stock=code=>pool.find(s=>s.code===code);
const st = {code:pool[0]?.code, d:0, sort:"pool", manage:false, page:1, noteCode:pool[0]?.code};
const tone=v=>v>=80?"strong":v>=65?"good":v>=50?"fair":"weak";
const bar=v=>`<span class="track"><i style="width:${v}%"></i></span>`;
const opts=(list,v)=>list.map(([key,label])=>`<option value="${esc(key)}"${String(v)===String(key)?" selected":""}>${esc(label)}</option>`).join("");
let timer;
function persist(message){try{localStorage.setItem(key,JSON.stringify(pool));}catch{message+="（仅本次有效）";}id("notice").textContent=message;id("notice").hidden=false;clearTimeout(timer);timer=setTimeout(()=>id("notice").hidden=true,2400);}

const PAGE_SIZE=30;
function refreshNote(code) {
  st.noteCode=code;
  window.ikaNotes.select(stock(code));
}
function pageControls(totalPages) {
  if(totalPages<=1)return "";
  return `<nav class="pager" aria-label="股票池分页">
    <button type="button" data-page="${st.page-1}" ${st.page===1?"disabled":""}>上一页</button>
    <span>第 ${st.page} / ${totalPages} 页</span>
    <button type="button" data-page="${st.page+1}" ${st.page===totalPages?"disabled":""}>下一页</button>
  </nav>`;
}

function matrix(){
 const sorted=pool.slice();if(st.sort!=="pool")sorted.sort((a,b)=>score(b,+st.sort)-score(a,+st.sort));
 const sortChoices=[["pool","添加顺序"],...dims.map((d,i)=>[i,d[0]+" ↓"])];
 const pages=Math.max(1,Math.ceil(sorted.length/PAGE_SIZE));
 st.page=Math.max(1,Math.min(st.page,pages));
 const start=(st.page-1)*PAGE_SIZE;
 const visible=sorted.slice(start,start+PAGE_SIZE);
 if(!visible.some(s=>s.code===st.code))st.code=visible[0]?.code;
 const rows=visible.map(s=>`<tr class="${s.code===st.code?"selected-row":""}"><td><button class="stock-btn" title="打开这只股票的研究笔记" aria-controls="research-notes" data-stock="${s.code}"><strong>${esc(s.name)}</strong><span class="sub">${s.code} · <em>${esc(s.sector)}</em></span></button></td>${dims.map((d,i)=>{const v=score(s,i);return `<td><button class="score ${tone(v)}" aria-label="${esc(s.name)} ${d[0]} ${v} 分" aria-haspopup="dialog" aria-controls="score-dialog" data-active="${st.code===s.code&&st.d===i}" data-cell="${s.code}" data-dim="${i}">${v}</button></td>`;}).join("")}${st.manage?`<td><button class="plain neg" data-remove="${s.code}" aria-label="移除${esc(s.name)}">移除</button></td>`:""}</tr>`).join("");
 return `<div class="body-grid"><article class="panel"><div class="sectiontop"><h2>我的股票池 <span class="count">${pool.length}</span></h2><div class="actions"><select aria-label="矩阵排序" id="sort">${opts(sortChoices,st.sort)}</select><button class="plain" data-manage>${st.manage?"完成":"管理"}</button></div></div>${pool.length?`<div class="table-wrap"><table><thead><tr><th scope="col">股票 / 板块</th>${names.map(n=>`<th scope="col">${n}</th>`).join("")}${st.manage?"<th>操作</th>":""}</tr></thead><tbody>${rows}</tbody></table></div>`:'<div class="empty">股票池为空。点击「添加股票」开始。</div>'}${pageControls(pages)}<div class="panel-foot">悬停预览 · 点击查看计算明细 <span class="grow"></span><i class="swatch" style="background:#a6e7c4"></i> ≥80 <i class="swatch" style="background:#acd5cf"></i> 65–79 <i class="swatch" style="background:#dacb9e"></i> 50–64 <i class="swatch" style="background:#ecb0a4"></i> &lt;50</div></article><aside class="panel detail" id="detail" aria-label="评分拆解">${preview(stock(st.code),st.d)}</aside></div>`;
}

function context(s,d) {
  const scope = d===1 ? ` · ${s.sector}板块共用` : d===4 ? " · 全市场共用" : "";
  return `${esc(s.name)} · ${s.code}${esc(scope)}`;
}
function preview(s,d) {
  if(s && d===styleIndex) {
    return `<div class="detail-title"><h2>评分拆解</h2><span class="meta">最新相对值</span></div>
      <p class="context">${context(s,d)}</p><h3>风格因子</h3><div data-style-stock="${s.code}"></div>`;
  }
  const head = '<div class="detail-title"><h2>评分拆解</h2><span class="meta">构成与权重</span></div>';
  if(!s)return head+'<p class="hint">添加股票后可查看评分。</p>';
  const values=parts(s,d);
  const rows=dims[d][1].map((label,i)=>`<div class="breakdown"><div class="split"><span>${label}<small class="weight">${weightLabel(d,i)}</small></span><b>${values[i]}</b></div>${bar(values[i])}</div>`).join("");
  return `${head}<p class="context">${context(s,d)}</p><h3>${dims[d][0]}</h3><div class="detail-score">${score(s,d)}<small> / 100</small></div>${rows}`;
}
function showCalculation(s,d) {
  const dialog=id("score-dialog");
  if(d===styleIndex) {
    id("calc-name").textContent="风格因子 · 最新相对值";
    id("calc-context").innerHTML=context(s,d);
    const body=id("calc-body");
    body.innerHTML=`<div data-style-stock="${s.code}" data-style-view="detail"></div>`;
    dialog.showModal();
    window.ikaStyleLedger.mount(body);
    return;
  }
  const [name,labels,weights,notes]=dims[d], values=parts(s,d);
  const trends=d===6?longTrend(s):[];
  const contributions=values.map((v,i)=>v*weights[i]);
  const raw=contributions.reduce((a,b)=>a+b,0)/divisor(d);
  id("calc-name").textContent=`${name} · 计算明细`;
  id("calc-context").innerHTML=context(s,d);
  const rows=labels.map((label,i)=>{
    const explanation=trends[i]?.explanation||notes[i];
    return `<tr><th scope="row">${label}<small>${explanation}</small></th><td>${values[i]}</td><td>${weightLabel(d,i)}</td><td>${(contributions[i]/divisor(d)).toFixed(2)}</td></tr>`;
  }).join("");
  const formula=d>=factors.length?`(${values.join(" + ")}) ÷ ${values.length}`:values.map((v,i)=>`${v} × ${weights[i]}%`).join(" + ");
  const newsRows=d===5?`<div class="news-notes">${news(s).map(([sign,title,v])=>`<p>${sign} · ${title}（模拟强度 ${v}）</p>`).join("")}</div>`:"";
  id("calc-body").innerHTML=`<div class="calc-summary"><span>综合评分</span><strong>${score(s,d)}<small> / 100</small></strong></div><p class="hint">演示口径 · ${d>=factors.length?`${values.length} 项演示分等权平均，四舍五入取整。`:d===6?"由模拟行情指标换算子分，再按权重加总。":"子分为模拟输入，贡献分等于子评分乘以权重。"}</p><table class="calc-table"><thead><tr><th>子因子与口径</th><th>子评分</th><th>权重</th><th>贡献分</th></tr></thead><tbody>${rows}</tbody></table>${newsRows}<div class="calc-total"><b>加权合计</b><div>${formula} ${d>=factors.length && Number(raw.toFixed(2))!==raw?"≈":"="} ${raw.toFixed(2)}</div><p>四舍五入取整，最终为 <strong>${score(s,d)}</strong> 分。</p></div>`;
  dialog.showModal();
}
function render(){
  id("content").innerHTML=matrix();
  window.ikaStyleLedger.mount(id("detail"));
}
function selectCell(code,d) {
  if(code===st.code && d===st.d)return;
  st.code=code; st.d=d;
  const current=id("content").querySelector('.score[data-active="true"]');
  if(current){current.dataset.active="false";current.closest("tr").classList.remove("selected-row");}
  const next=id("content").querySelector(`[data-cell="${code}"][data-dim="${d}"]`);
  if(next){next.dataset.active="true";next.closest("tr").classList.add("selected-row");}
  const detail=id("detail");
  detail.innerHTML=preview(stock(code),d);
  window.ikaStyleLedger.mount(detail);
}
function followCell(e) {
  const button=e.target.closest("td")?.querySelector("button[data-cell]");
  if(button && !id("score-dialog").open) selectCell(button.dataset.cell,+button.dataset.dim);
}
id("content").addEventListener("pointerover",followCell);
id("content").addEventListener("focusin",followCell);
document.addEventListener("click",e=>{
  const button=e.target.closest("button");if(!button)return;
  const a=button.dataset;
  if(button.id==="add")return openAdd();
  if("close" in a)return button.closest("dialog").close();
  if(a.pick)return add(catalog.find(s=>s.code===a.pick));
  if(a.cell){
    const dimension=+a.dim;
    selectCell(a.cell,dimension);
    return showCalculation(stock(a.cell),dimension);
  }
  if(a.stock){
    selectCell(a.stock,st.d);
    refreshNote(a.stock);
    id("research-notes").open=true;
    id("note-text").focus();
    return;
  }
  if(a.page){
    st.page=Number(a.page);
    render();
    id("content").scrollIntoView({block:"start"});
    return;
  }
  if("manage" in a){st.manage=!st.manage;return render();}
  if(a.remove){
    const removed=stock(a.remove);
    pool=pool.filter(s=>s.code!==a.remove);
    if(!stock(st.code))st.code=pool[0]?.code;
    persist(`已移除 ${removed.name}`);
    render();
    if(!stock(st.noteCode))refreshNote(st.code);
  }
});
document.addEventListener("change",e=>{
  if(e.target.id==="sort"){st.sort=e.target.value;st.page=1;render();}
});
function add(s){
 if(stock(s.code))return;
 pool.push(s);st.code=s.code;
 persist(`已添加 ${s.name}`);id("add-dialog").close();render();
 if(!stock(st.noteCode))refreshNote(s.code);
}
function candidates(){
 const q=id("search").value.trim(),hits=catalog.filter(s=>s.code.includes(q)||s.name.includes(q));
 id("custom").hidden=!/^\d{6}$/.test(q)||hits.length>0||Boolean(stock(q));
 id("candidates").innerHTML=hits.map(s=>`<button type="button" class="candidate" data-pick="${s.code}" ${stock(s.code)?"disabled":""}><span>${esc(s.name)} <small class="meta">${s.code} · ${esc(s.sector)}</small></span><span>${stock(s.code)?"已在池中":"＋ 加入"}</span></button>`).join("");
 id("add-status").textContent=hits.length||!id("custom").hidden?"":stock(q)?"该代码已在池中。":"未找到样例。输入六位代码可自行添加。";
}
function openAdd(){id("add-form").reset();candidates();id("add-dialog").showModal();id("search").focus();}
id("search").addEventListener("input",candidates);
id("add-form").addEventListener("submit",e=>{
 e.preventDefault();if(id("custom").hidden)return;
 const code=id("search").value.trim(),name=id("custom-name").value.trim(),sector=id("custom-sector").value.trim()||"未分类";
 if(!name){id("add-status").textContent="请输入股票名称。";id("custom-name").focus();return;}
 if(/^\d{6}$/.test(code))add({code,name,sector});
});
render();
refreshNote(st.noteCode);
})();
