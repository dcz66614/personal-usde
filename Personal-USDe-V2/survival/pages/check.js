async page=>{
 await page.emulateMedia({media:"screen"});
 await page.context().setOffline(true);
 const errors=[];
 page.on("pageerror",e=>errors.push(e.message.slice(0,75)));
 page.on("console",e=>{if(e.type()==="error")errors.push(e.text().slice(0,95))});
 await page.reload();
 const verify=(ok,label)=>{if(!ok)throw Error(label)};
 const parity=await page.evaluate(values=>{
  let diff=0;
  for(const [i,z] of values.entries()){
   const [capital,risk,other,reserve,ratio,buffer,friction,basis,cash,gross,days,lot,minimum,shock,...check]=z;
   const q={capital,risk,other,reserve,ratio,buffer,friction,basis,cash,gross,days,lot,minimum};
   const r=estimate(q,shock);
   const actual=[r.face,r.margin,r.used,r.hurdle,r.proceeds,r.charge,r.cash,r.hedge,r.extra];
   for(let j=0;j<actual.length;j++){
    const d=Math.abs(check[j]-actual[j]);
    if(!Number.isFinite(d)||d>1e-8||(j===0&&d!==0))
      throw Error("budget mismatch row "+i+", field "+j+" expected "+check[j]+" got "+actual[j]);
    diff=Math.max(diff,d);
   }
   if(r.limit+1e-7<r.used)throw Error("cap exceeded");
  }
  return {vectors:values.length,max_error:diff};
 },"@@VECTORS@@");
 const grid=await page.evaluate(values=>{
  for(const [key,h,cut,skip,expected] of values){
    const {counts}=creditDays(key,h,cut,skip);
    if(JSON.stringify(counts)!==JSON.stringify(expected))throw Error("grid "+[key,h,cut,skip,counts,expected].join());
  }
  return values.length;
 },"@@CREDIT@@");
 verify(grid===672,"credit parity");
 const buckets=()=>page.locator("#creditSummary dd").allTextContents();
 verify((await buckets()).join("|")==="80%|3 / 77|1 / 77|0 / 77|73 / 77","default collateral");
 await page.locator("#creditCut").selectOption("20");
 verify((await buckets()).join("|")==="60%|6 / 77|3 / 77|0 / 77|68 / 77","step credit");
 await page.locator("#creditFilter").selectOption("1");
 await page.locator("#creditRate").selectOption("0");
 verify((await buckets())[1]==="73 / 73"&&await page.locator("#creditStrip i").count()===73,"notice screen");
 await page.locator("#creditRate").selectOption("80");
 await page.locator("#creditCut").selectOption("0");
 await page.locator("#creditFilter").selectOption("0");
 const sizeTests=[[25,10,1071,626,492,120,10,5],[25,31,217,90,68,25,0,0],[25,72,55,2,0,0,0,0],[100,10,1071,336,178,3,0,0],[100,31,217,53,31,0,0,0],[100,72,55,0,0,0,0,0],[500,10,1071,23,3,0,0,0],[500,31,217,8,0,0,0,0],[500,72,55,0,0,0,0,0]];
 for(const [face,edge,...expected] of sizeTests){
  await page.locator("#bookFace").selectOption(String(face));
  await page.locator("#bookBp").selectOption(String(edge));
  const found=await page.locator("#bookRoom").evaluate(root=>[
   ...Array.from(root.querySelectorAll(".bookRow strong"),x=>Number(x.textContent.replaceAll(",",""))),
   Number(root.querySelector("#bookOutcome").dataset.runs)]);
  verify(JSON.stringify(found)===JSON.stringify(expected),"size counts "+face+" "+edge);
 }
 await page.locator("#bookFace").selectOption("100");
 await page.locator("#bookBp").selectOption("31");
 verify((await page.locator("#bookOutcome").innerText()).includes("31 条"),"book note");
 const alertChecks={"margin_100":[283,[258,253,245,2790],[254,242,218,722],[254,242,217,702]],"two":[174,[163,158,152,2899],[162,154,141,831],[162,154,141,811]],"margin_155":[92,[89,89,81,2981],[88,86,80,913],[88,86,80,893]]};
 let alarms=0;
 for(const [level,[total,...expected]] of Object.entries(alertChecks)){
  await page.locator("#alarmLevel").selectOption(level);
  for(let k=0;k<3;k++){
   await page.locator("#alarmWait").selectOption(String(k));
   const values=await page.locator("#alarmBars").evaluate(element=>
     Array.from(element.children,n=>[n.querySelector("strong").textContent,Number(n.querySelector(".alarmCost span").textContent.replaceAll(",",""))]));
   verify(values.length===3&&values.every(([ratio,n],i)=>ratio===expected[i][k]+" / "+total&&n===expected[i][3]),"warning counts");
   alarms++;
  }
 }
 await page.locator("#alarmLevel").selectOption("margin_100");
 await page.locator("#alarmWait").selectOption("1");
 verify((await page.locator("#alarmText").innerText()).includes("2,068"),"other-day alert count");
 const widths=[];
 for(const width of [320,375,390,768,810,1024,1366]){
  await page.setViewportSize({width,height:880});
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve(true)))));
  const q=await page.evaluate(()=>{
   const ids=Array.from(document.querySelectorAll("[id]"),n=>n.id);
   const bad=Array.from(document.querySelectorAll("a[href^='#']")).filter(a=>!ids.includes(a.hash.slice(1))).length;
   const labels=Array.from(document.querySelectorAll("input,select")).filter(n=>!n.labels.length&&!n.hasAttribute("aria-label")).length;
   const chapters=document.querySelectorAll(".chapter").length;
   return {width:innerWidth,root:document.documentElement.scrollWidth,
     charts:document.querySelectorAll(".chart svg").length,duplicate:ids.length-new Set(ids).size,bad,labels,chapters};
  });
  verify(q.width===q.root&&q.charts===2&&q.bad+q.labels+q.duplicate===0&&q.chapters>=16,"layout "+JSON.stringify(q));
  widths.push(width);
 }
 await page.locator("#capital").fill("200");
 await page.locator("#risk").fill("0");
 verify((await page.locator("#result").innerText()).includes("不足以"),"zero risk");
 await page.locator("#capital").fill("");
 verify((await page.locator("#result").innerText()).includes("暂不计算")&&!(await page.locator("#budgetTable").innerText()),"missing capital");
 await page.locator("#reset").click();
 verify((await page.locator("#result").innerText()).includes("32.38%"),"reset");
 for(const mode of ["monthly","nav","apy"]){
  await page.locator("[data-mode='"+mode+"']").click();
  verify(await page.locator("#fundLegend").isVisible()===(mode!=="nav"),"legend "+mode);
 }
 await page.locator("#month").press("End");
 verify((await page.locator("#monthData").innerText()).includes("2026-11"),"month keyboard");
 await page.locator("[data-span='240']").click();
 await page.locator("#second").press("End");
 verify((await page.locator("#secondData").innerText()).includes("07:13:59"),"clock");
 await page.locator("#delays button").nth(6).click();
 verify((await page.locator("#delayData").innerText()).includes("$5.85")&&(await page.locator("#delayNote").innerText()).includes("超过"),"size cap");
 await page.locator("#showPairs").click();
 verify((await page.locator("#pairCount").innerText()).includes("2,732"),"market all");
 await page.locator("#pairNext").click();
 verify((await page.locator("#pairCount").innerText()).startsWith("13"),"market pages");
 await page.locator("#symbol").fill("PURR");
 await page.locator("#venue").selectOption("Hyperliquid");
 verify((await page.locator("#pairTable").innerText()).includes("未知"),"quote absent");
 await page.locator("#refQuery").fill("B66");
 verify((await page.locator("#refList").innerText()).includes("TUT"),"find source");
 const checks=await page.evaluate(()=>({chapters:document.querySelectorAll(".chapter").length,
  tables:document.querySelectorAll("article table").length,
  refs:STUDY.refs.length,pairs:STUDY.pairs.length,
  unsafe:document.querySelectorAll("script[src],iframe,form,object,embed").length}));
 verify(!checks.unsafe&&!errors.length,"page errors "+JSON.stringify(errors));
 return {parity,grid,alarms,book:sizeTests.length,widths,checks,errors,offline:true};
}