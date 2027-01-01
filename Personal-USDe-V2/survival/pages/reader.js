// Only static, local data are read. Untrusted fields are inserted as text.
const el=id=>document.getElementById(id);
const num=(v,d=2)=>v==null||!Number.isFinite(v)?"未知":v.toLocaleString("en-US",{minimumFractionDigits:d,maximumFractionDigits:d});
const pct=(x,d=2)=>x==null?"未知":num(x*100,d)+"%";
const money=(x,d=2)=>x==null?"未知":(x<0?"−":"")+"$"+num(Math.abs(x),d);
const tone=x=>x<0?"negative":x>0?"positive":"";
function node(tag,value,klass){
 const n=document.createElement(tag);
 if(value!==undefined)n.textContent=value;
 if(klass)n.className=klass;
 return n;
}
function readings(id,rows){
 const target=el(id);target.replaceChildren();
 for(const [k,v,c] of rows){
  const d=node("dl");d.append(node("dt",k),node("dd",v,c));target.append(d);
 }
}
function table(id,keys,rows,highlight=-1){
 const box=el(id),t=node("table"),h=t.createTHead().insertRow(),b=t.createTBody();
 for(const k of keys){const z=node("th",k);z.scope="col";h.append(z)}
 rows.forEach((r,j)=>{
  const tr=b.insertRow();if(j===highlight)tr.className="highlight";
  r.forEach((v,i)=>{const td=node(i?"td":"th",v);if(!i)td.scope="row";tr.append(td)});
 });
 box.replaceChildren(t);
 if(rows.length===0)box.append(node("p","没有匹配记录。可清空关键词或取消完全匹配。","note"));
}
function svg(tag,attrs,parent,label){
 const e=document.createElementNS("http://www.w3.org/2000/svg",tag);
 for(const [k,v] of Object.entries(attrs))e.setAttribute(k,v);
 if(label!==undefined)e.textContent=label;
 parent.append(e);return e;
}
function axis(id,n,top,bottom,ticks,label,unit,extra=0){
 const target=el(id);target.replaceChildren();
 const w=Math.max(225,Math.round(target.getBoundingClientRect().width)),h=w<520?236:284;
 const l=unit==="%"?44:50,r=12,y0=17,y1=h-27-extra,dx=(w-l-r)/(n-1);
 const root=svg("svg",{viewBox:"0 0 "+w+" "+h,role:"img","aria-label":label},target);
 const X=j=>l+dx*j,Y=v=>y1-(v-bottom)*(y1-y0)/(top-bottom);
 const line=(x1,y1,x2,y2,stroke="#d9dfda",more={})=>svg("line",{x1,y1,x2,y2,stroke,...more},root);
 const word=(x,y,s,align="end")=>svg("text",{x,y,"text-anchor":align},root,s);
 for(const tick of ticks){
  line(l,Y(tick),w-r,Y(tick),tick===0?"#8fa4a4":"#dbe3df");
  word(l-8,Y(tick)+4,unit==="%"?num(tick,0)+"%":num(tick,2));
 }
 function path(arr,color,thick=2,dash=""){
  let p="",resume=true;
  arr.forEach((v,j)=>{
   if(v==null){resume=true;return}
   p+=(resume?"M":"L")+X(j).toFixed(2)+","+Y(v).toFixed(2);
   resume=false;
  });
  svg("path",{d:p,stroke:color,"stroke-width":thick,fill:"none","stroke-linejoin":"round","stroke-dasharray":dash},root);
 }
 function choose(index,rows){
  line(X(index),y0,X(index),h-26,"#193c3d",{"stroke-width":1.15});
  for(const [arr,color] of rows){
   if(arr[index]!=null)svg("circle",{cx:X(index),cy:Y(arr[index]),r:4.5,fill:color,stroke:"#fff","stroke-width":1.6},root);
  }
 }
 target.dataset.l=l;target.dataset.width=w-l-r;target.dataset.count=n;
 return {root,w,h,l,r,y0,y1,X,Y,line,word,path,choose};
}
function clickChart(id,range,fn){
 el(id).addEventListener("click",ev=>{
  const target=el(id),m=target.dataset,rect=target.getBoundingClientRect();
  const i=Math.round((ev.clientX-rect.left-Number(m.l))/Number(m.width)*(Number(m.count)-1));
  el(range).value=String(Math.min(Number(m.count)-1,Math.max(0,i)));fn();
 });
 el(range).addEventListener("input",fn);
}
function segment(id,attr,fn){
 for(const b of el(id).querySelectorAll("button")){
  b.addEventListener("click",()=>{
   for(const t of el(id).querySelectorAll("button"))t.setAttribute("aria-pressed",String(t===b));
   fn(b.dataset[attr]);
  });
 }
}
for(let i=0;i<173;i++)el("stripe").append(node("i",undefined,i<11?"hot":""));
const monthly=STUDY.months;
let mode="apy";
function series(field){
 let nav=1;
 return monthly.map(m=>{
  if(mode==="nav"){nav*=1+m[field];return (nav-1)*100}
  if(field==="large_carry")return m[field]*100*(mode==="apy"?1:m.days/365);
  return 100*m[mode==="apy"?(field==="bill"?"bill_apy":"holder_apy"):field];
 });
}
function monthDraw(){
 const idx=Number(el("month").value),m=monthly[idx];
 const coin=series("coin_return"),bill=series("bill"),fees=series("large_carry");
 const lines=[[coin,"#006859"],[bill,"#af4c14"]];
 if(mode!=="nav")lines.push([fees,"#4364a1"]);
 el("fundLegend").hidden=mode==="nav";
 const all=lines.flatMap(q=>q[0]),step=mode==="monthly"?1:mode==="apy"?10:5;
 const hi=Math.ceil(Math.max(...all)/step)*step,lo=Math.floor(Math.min(0,...all)/step)*step;
 const ticks=Array.from({length:1+(hi-lo)/step},(_,i)=>lo+i*step);
 const a=axis("monthChart",monthly.length,hi,lo,ticks,"逐月对比。下方滑块可以查看所选月的确切数值。","%");
 if(mode==="apy"){
  a.line(a.l,a.Y(13),a.w-a.r,a.Y(13),"#9c7950",{"stroke-dasharray":"5 5"});
  a.word(a.w-a.r,a.Y(13)-5,"13%");
 }
 if(mode==="nav"){a.path(bill,"#af4c14",2.4)}
 else{a.path(fees,"#4364a1",1.7,"4 3");a.path(bill,"#af4c14",2.3)}
 a.path(coin,"#006859",2.9);a.choose(idx,lines);
 const marks=a.w<550?[0,10,22,32]:[0,5,10,16,22,27,32];
 for(const j of marks)a.word(a.X(j),a.h-6,monthly[j].date.replace("-","."),j===0?"start":j===32?"end":"middle");
 const lbl=mode==="nav"?"累计":mode==="apy"?"折年":"当月";
 readings("monthData",[["所选月份",m.date],["份额"+lbl,num(coin[idx])+"%"],["短券"+lbl,num(bill[idx])+"%"],
  [mode==="nav"?"累计差，百分点":"费率"+lbl,mode==="nav"?num(coin[idx]-bill[idx]):num(fees[idx])+"%"],["BTC 当月涨跌",pct(m.btc),tone(m.btc)]]);
 el("month").setAttribute("aria-valuetext",m.date+" 份额"+lbl+num(coin[idx])+"%");
 el("monthlyNote").textContent=({
  apy:"把单月份额按实际区块秒差、短券按天数折成年化，资金费按单月结算之和简单折年。不代表同样收益可以持续一年。",
  monthly:"按 USDe 计量的份额回报和短券同期滚动收益。资金费只加总当月实结费率，未扣套保、交易和托管费用。",
  nav:"从 2024 年 3 月初至所选月末按月连乘，未扣交易、排队、冷却期与折价。首个点为三月底，末点为 2026 年 11 月底。"
 })[mode]+" 资金费取 Bybit BTC、ETH 线性永续等权。完整日线另见全文。";
}
segment("returnMode","mode",v=>{mode=v;monthDraw()});
clickChart("monthChart","month",monthDraw);

// Integer arithmetic for the constrained face value. Costs and returns are displayed as scenarios.
function estimate(q,x){
 const scaled=(v,m)=>BigInt(Math.round(v*m));
 const shock=scaled(x,100);
 const req=((1115n*shock-99000n)*1000000n+96999n)/97000n+scaled(q.buffer,10)*10n;
 const per=req+scaled(q.ratio,10000)*100n+1550n;
 const cents=scaled(q.capital,100),other=scaled(q.other,100)*10000n;
 const loss=cents*scaled(q.risk,100)-other;
 const available=cents*(10000n-scaled(q.reserve,100))-other;
 const left=loss<available?loss:available;
 const inc=scaled(q.lot,100);
 let faceC=left>0n?left*100n/(inc*per)*inc:0n;
 if(faceC<scaled(q.minimum,100))faceC=0n;
 const face=Number(faceC)/100,perFace=Number(per)/1e6;
 const used=face*perFace,dt=q.days/365;
 const proceeds=face*dt*q.gross/100,charge=face*q.friction/1e4;
 const basis=face*q.basis/1e4,cash=used*q.cash/100*dt;
 const hedge=proceeds+basis-charge;
 const extra=hedge-cash;
 const hurdle=q.cash*perFace+(q.friction-q.basis)/100/dt;
 const state=loss<0n?"现有风险已超过整组预算":available<0n?"现有占款已用到预留现金":!face?"不足以满足最小面值或步长":q.gross<=hurdle?"没有超过现金情景":"情景有超额，执行条件待核实";
 return {x,margin:Number(req)/1e6,perFace,face,used,hurdle,extra,proceeds,basis,charge,cash,hedge,state,
  limit:Number(left>0n?left:0n)/1e6};
}
const fields=Array.from(document.querySelectorAll(".controls input"));
function plan(){
 const q={},result=el("result");let reason="";
 for(const f of fields){
  if(!Number.isFinite(f.valueAsNumber)||!f.validity.valid){
   reason="请检查「"+f.parentNode.firstChild.textContent+"」。输入范围为 "+f.min+" 到 "+f.max+"，步长 "+f.step+"。";
   break;
  }
  q[f.id]=f.valueAsNumber;
 }
 result.replaceChildren();el("budgetTable").replaceChildren();
 if(reason||q.other>q.capital){
  result.classList.add("alert");
  result.append(node("b","暂不计算"),node("p",reason||"已有风险不能高于总本金。","notice"));
  return;
 }
 const r=estimate(q,q.shock);
 result.classList.toggle("alert",r.extra<=0);
 result.append(node("div",q.days+" 天 · 与同额现金比较"),node("strong",money(r.extra,Math.abs(r.extra)<1?3:2)),
  node("div",r.state,"status"));
 const lines=node("dl");
 for(const [key,value] of [
  ["可再占用的金额",money(r.limit)],["每 $1 空单另存保证金",money(r.margin,4)],
  ["面值上限 / 实际占款",money(r.face)+" / "+money(r.used)],
  ["毛资金费 / 基差收益",money(r.proceeds,3)+" / "+money(r.basis,3)],
  ["全程费用 / 占款利息",money(r.charge,3)+" / "+money(r.cash,3)],
  ["对冲净损益",money(r.hedge,3)],["追平现金所需毛年率",num(r.hurdle)+"%"]]){
  const row=node("div");row.append(node("dt",key),node("dd",value));lines.append(row);
 }
 result.append(lines,node("p","与现金的差额占总本金 "+pct(r.extra/q.capital,4)+"。未占用资金在两条路径上待遇相同。所需毛年率只比较每单位成本，即使不足最小量也可显示。","note"));
 const variations=Array.from(new Set([1.5,2.2,3.6,5,10,20,q.shock])).sort((a,b)=>a-b);
 table("budgetTable",["标记倍数","另存 / 名义","面值上限","总占款","所需毛年率",q.days+" 天超现金"],
  variations.map(x=>{const v=estimate(q,x);return [num(x)+"×",num(v.margin,4)+"×",money(v.face),money(v.used),num(v.hurdle)+"%",money(v.extra,3)]}),
  variations.indexOf(q.shock));
}
fields.forEach(f=>f.addEventListener("input",plan));
el("reset").addEventListener("click",()=>{fields.forEach(f=>{f.value=f.defaultValue});plan()});


// The minute containing mark high has an interval of possible valuations.
function creditStatus(d,h){
 if(!d[3])return 3;
 if(h===0||(d[5]!==null&&d[5]>=h-1e-12))return 0;
 if(d[4])return 2;
 if(d[6]===null)throw Error("missing ceiling");
 return d[6]>=h-1e-12?1:3;
}
function creditDays(key,rate,cut,exclude){
 const h=Math.max(0,rate-cut)/100,days=[],counts=[0,0,0,0];
 for(const d of STUDY.risks[key]){
  if(exclude&&d[2])continue;
  const s=creditStatus(d,h);
  counts[s]++;
  days.push({s,d});
 }
 return {h,counts,days};
}
function showCredit(){
 const key=[el("creditAsset").value,el("creditK").value,el("creditPad").value].join("/");
 const {h,counts,days}=creditDays(key,+el("creditRate").value,+el("creditCut").value,+el("creditFilter").value);
 const names=["必触线","顺序未知","缺少估值","撑过模型线"];
 readings("creditSummary",[["压力时认可",pct(h,0)],...names.map((name,i)=>[name,counts[i]+" / "+days.length,["negative","","","positive"][i]])]);
 const bar=el("creditStrip");bar.replaceChildren();
 for(const {s} of days)bar.append(node("i",undefined,"risk"+s));
 const cases=days.filter(x=>x.s!==3).sort((a,b)=>a.s-b.s||(b.d[5]??-1)-(a.d[5]??-1));
 const box=el("creditCases");box.hidden=!cases.length;
 const extract=cases.slice(0,6);
 if(extract.length)table("creditCases",["币种","日期 · UTC","模型结果","所需认可率下界","上界","下界时刻"],
  extract.map(({d,s})=>[d[0].replace(/USDT$/,""),d[1],names[s],pct(d[5]),pct(d[6]),d[7]?d[7].slice(11,16):"未知"]));
 else box.replaceChildren();
 el("creditText").textContent="一格一个币日，按日期排列。深橙为必触线，浅橙为顺序未知，灰为估值缺口，青为撑过。"+
  (extract.length?(cases.length===extract.length?"下表为需要复查的 "+extract.length+" 例。":"下表列出 "+cases.length+" 例中优先复查的 "+extract.length+" 例。"):"这一组假设下未见触线。")+
  "极端日经过筛选，不能据此推算爆仓概率。";
}
for(const n of document.querySelectorAll(".creditInputs select"))n.addEventListener("change",showCredit);
showCredit();

function clock(s){
 return "07:"+String(10+Math.floor(s/60)).padStart(2,"0")+":"+String(s%60).padStart(2,"0");
}
let count=1000;
const sec=el("second");
function tutDraw(){
 const idx=Number(sec.value),tape=STUDY.tape.slice(0,count),point=tape[idx];
 const prices=tape.map(a=>a[0]),amt=tape.map(a=>a[1]),peak=Math.max(...amt);
 const upper=Math.ceil(Math.max(...prices.filter(v=>v!=null))*10)/10;
 const ticks=Array.from({length:Math.round(upper*10)+1},(_,i)=>i/10);
 const g=axis("tutChart",count,upper,0,ticks,"TUT 现货主动卖价和卖出金额，可选择秒数。","USD",48);
 svg("rect",{x:g.X(37),width:g.X(230)-g.X(37),y:g.y0,height:g.y1-g.y0,fill:"#e9a454",opacity:.17},g.root);
 g.line(g.X(60),g.y0,g.X(60),g.h-26,"#a45422",{"stroke-dasharray":"5 4"});
 const y=g.h-27;
 const bars=amt.map((v,i)=>"M"+g.X(i).toFixed(2)+" "+y+"v-"+(Math.sqrt(v/peak)*40).toFixed(1)).join("");
 svg("path",{d:bars,stroke:"#6688be","stroke-width":Math.max(.4,(g.w-g.l-g.r)/count*.82),fill:"none"},g.root);
 g.path(prices,"#006859",1.7);
 g.choose(idx,[[prices,"#006859"]]);
 const n=g.w<500?2:5;
 for(let i=0;i<=n;i++){
  const pos=Math.round((count-1)*i/n);
  g.word(g.X(pos),g.h-5,clock(pos),i===0?"start":i===n?"end":"middle");
 }
 sec.setAttribute("aria-valuetext",clock(idx)+" UTC");
 readings("secondData",[["UTC 时间",clock(idx)],["距比较点",String(idx-60)+" 秒"],
  ["卖均价，USDT",point[0]==null?"无卖出":num(point[0],6)],["卖出额，USDT",num(point[1])],["全部成交笔数",num(point[2],0)]]);
}
function span(n){
 count=n;sec.max=String(n-1);el("lastSec").textContent=clock(n-1);
 for(const b of el("scale").querySelectorAll("button"))b.setAttribute("aria-pressed",String(Number(b.dataset.span)===n));
 if(Number(sec.value)>=n)sec.value=String(n-1);
}
function delay(i,move=true){
 const [d,v,size,hit,r]=STUDY.timings[i];
 Array.from(el("delays").children).forEach((b,j)=>b.setAttribute("aria-pressed",String(i===j)));
 readings("delayData",[["窗口起点 UTC",clock(60+d)],["卖均价，USDT",num(v,6)],
  ["组合情景回报",pct(r),tone(r)],["延迟影响，百分点",num(hit*100),tone(hit)],["1% 容量上限",money(size),size<100?"negative":""]]);
 el("delayNote").textContent=(size<100?"面值 $100 超过该容量参照。":"面值 $100 未超过容量参照，仍不保证成交。")+
  "按首段与所选段中较少的主动卖出币数 × 1% × 入场合约价格计算。延迟 1 秒时两个窗口有重叠。";
 if(move){if(d+65>count)span(1000);sec.value=String(d+60);tutDraw()}
}
STUDY.timings.forEach(([d],i)=>{
 const b=node("button",d===0?"起点":d<60?"+"+d+" 秒":"+"+d/60+" 分钟");
 b.type="button";b.addEventListener("click",()=>delay(i));el("delays").append(b);
});
segment("scale","span",v=>{span(Number(v));tutDraw()});
clickChart("tutChart","second",tutDraw);

function pages(prefix,source,pageSize,draw){
 let start=0;
 function render(){
  const entries=source();
  if(start>=entries.length)start=0;
  draw(entries.slice(start,start+pageSize));
  el(prefix+"Prev").disabled=start===0;
  el(prefix+"Next").disabled=start+pageSize>=entries.length;
  el(prefix+"Count").textContent=entries.length===0?"0 条":(start+1)+"–"+Math.min(entries.length,start+pageSize)+" / "+num(entries.length,0)+" 条";
 }
 el(prefix+"Prev").addEventListener("click",()=>{start=Math.max(0,start-pageSize);render()});
 el(prefix+"Next").addEventListener("click",()=>{start+=pageSize;render()});
 return ()=>{start=0;render()};
}
const symbol=el("symbol"),venue=el("venue"),exact=el("exact");
for(const name of new Set(STUDY.pairs.map(p=>p[1])))venue.append(new Option(name,name));
const pairs=pages("pair",()=>{
 const q=symbol.value.trim().toUpperCase();
 return STUDY.pairs.filter(([c,v])=>(!q||(exact.checked?c===q:c.includes(q)))&&(!venue.value||venue.value===v));
},12,rows=>{
 const quote=v=>v==null?"未知":String(v);
 table("pairTable",["代码","场所","计价","现货卖一","永续买一","入场毛差","响应时差"],
  rows.map(([c,v,u,s,p,b,d])=>[c,v,u,quote(s),quote(p),b==null?"未知":num(b*10000,2)+" bp",num(d/1000,3)+" 秒"]));
});
symbol.addEventListener("input",pairs);venue.addEventListener("change",pairs);exact.addEventListener("change",pairs);
el("showPairs").addEventListener("click",()=>{venue.value="";symbol.value="";pairs()});
const refs=pages("ref",()=>{
 const items=el("refQuery").value.trim().toLowerCase().split(/\s+/);
 return STUDY.refs.filter(a=>items.every(q=>a.join(" ").toLowerCase().includes(q)));
},8,rows=>{
 const box=el("refList");box.replaceChildren();
 for(const [k,title,claim,url] of rows){
  const row=node("div",undefined,"refRow"),a=node("a",k+"  "+title+" ↗");
  a.href=url;a.target="_blank";a.rel="noreferrer noopener";
  row.append(a,node("small",new URL(url).hostname),node("p",claim));box.append(row);
 }
});
el("refQuery").addEventListener("input",refs);
function current(){
 const links=Array.from(el("toc").querySelectorAll("a"));
 const sections=links.map(a=>document.getElementById(a.hash.slice(1)));
 let tick=false,last=-2;
 function refresh(){
  tick=false;let on=-1;
  for(let i=0;i<sections.length;i++)if(sections[i].getBoundingClientRect().top<135)on=i;
  if(on===last)return;last=on;
  links.forEach((a,i)=>{if(on===i)a.setAttribute("aria-current","location");else a.removeAttribute("aria-current")});
  if(on>=0&&window.innerWidth>1000){
   const host=el("toc").parentElement,r=links[on].getBoundingClientRect(),q=host.getBoundingClientRect();
   if(r.bottom>q.bottom||r.top<q.top)host.scrollTop+=r.top-q.top-q.height*.3;
  }
 }
 window.addEventListener("scroll",()=>{if(!tick){tick=true;requestAnimationFrame(refresh)}},{passive:true});
 refresh();
}
for(const td of document.querySelectorAll("article td"))if(td.textContent.length>22)td.classList.add("long");
function updateAlarms(){
 const level=el("alarmLevel").value, idx=Number(el("alarmWait").value);
 const study=STUDY.alarms[level];
 const box=el("alarmBars");
 box.replaceChildren();
 for(const [key,title] of [["height130","1.30 倍"],["height150","1.50 倍"],["height150_pace","1.50 倍 + 加速"]]){
  const d=study[key], value=d.lead[idx];
  const other=d.low===d.high?num(d.low,0):num(d.low,0)+" 至 "+num(d.high,0);
  const row=node("div",undefined,"alarmLine");
  row.setAttribute("role","listitem");
  row.setAttribute("aria-label",title+"，足够早 "+value+"，触线币日 "+d.events+"，报警后未触线 "+other);
  const ratio=node("div",undefined,"alarmRatio"), track=node("div",undefined,"alarmTrack");
  const bar=node("i");
  bar.style.width=(value*100/d.events)+"%";
  track.append(bar);
  ratio.append(track,node("strong",value+" / "+d.events));
  const cost=node("div",undefined,"alarmCost");
  cost.append(node("small","未触线"),node("span",other));
  row.append(node("b",title),ratio,cost);
  box.append(row);
 }
 const l=study.height130,h=study.height150;
 const text="把报警线从 1.50 倍降到 1.30 倍，提前超过 "+[1,5,15][idx]+" 分钟的多 "+(l.lead[idx]-h.lead[idx])+" 个，同时多出 "+num(l.low-h.low,0)+" 个当天没有触线的报警币日。";
 const gaps=h.gaps?"其中 "+h.gaps+" 个币日的分钟记录不完整。":"";
 el("alarmText").textContent=text+"按 1.50 倍提醒，仍有 "+(h.events-h.lead[idx])+" 个触线币日未证实有足够时间。"+gaps;
}
function alarmLens(){
 for(const id of ["alarmLevel","alarmWait"])el(id).addEventListener("change",updateAlarms);
 updateAlarms();
}
function drawBookRoom(){
 const amount=el("bookFace").value, bp=el("bookBp").value;
 const stats=STUDY.book[amount+"_"+bp];
 const labels=["超过毛差门槛","开仓两边量够","再看反向退出也够","四边各留两成仍够","连续三轮都符合"];
 const root=el("bookBars");
 root.replaceChildren();
 labels.forEach((text,i)=>{
  const row=node("div",undefined,"bookRow");
  row.setAttribute("role","listitem");
  const track=node("div",undefined,"bookTrack");
  track.setAttribute("aria-hidden","true");
  const bar=node("i");
  bar.style.width=(100*stats[i]/stats[0])+"%";
  track.append(bar);
  row.append(node("span",text),track,node("strong",num(stats[i],0)));
  root.append(row);
 });
 const count=stats[4], runs=stats[5];
 const msg=count?"连续三轮达标的 "+count+" 个窗口合并重叠后只有 "+runs+" 段，涉及 PORTAL 和 EDU。":
  (stats[3]?"有 "+stats[3]+" 条能承受撤去八成量，没有连续三轮都达标。":
   stats[2]?"有 "+stats[2]+" 条当时四边量够，但都经不起撤去八成量。":"超过门槛的观察里，没有一条同时满足四个方向的量。");
 const cost=bp==="10"?"10 bp 低于示例往返费用 31 bp。":bp==="31"?"31 bp 只相当于示例往返费用，另有滑点与负费风险。":"较高升水可能伴随极薄的盘口。";
 const summary=el("bookOutcome");
 summary.textContent="$"+amount+" · "+bp+" bp　"+msg+cost;
 summary.dataset.runs=String(runs);
}
function bookRoom(){
 for(const id of ["bookBp","bookFace"])el(id).addEventListener("change",drawBookRoom);
 drawBookRoom();
}
for(const init of [monthDraw,plan,tutDraw,()=>delay(5,true),pairs,bookRoom,alarmLens,refs,current]){
 try{init()}catch(error){console.error(error);const msg=node("p","一项交互功能没有加载。请阅读下方正文核对原始结果。","caution");el("main").prepend(msg)}
}
let raf=0;
window.addEventListener("resize",()=>{
 cancelAnimationFrame(raf);
 raf=requestAnimationFrame(()=>{monthDraw();tutDraw()});
});
