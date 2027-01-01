async page => {
 const check=(v,name)=>{if(!v) throw new Error(name)};
 const txt = s=>page.locator(s).innerText();
 const click=s=>page.locator(s).click();
 const wide = async()=>page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth);
 check((await txt("#margin")).includes("141.7526"),"margin");
 check((await txt("#tierCards")).includes("7,740.0000"),"bands");
 check(await page.locator("#depthRows tr").count()===24,"24 pairs");
 check((await txt("#found")).includes("829"),"wide");
 await click("#tailrisk");check((await txt("#margin")).includes("-156.90"),"tail");
 await click("#stress100");await click("[data-cost='30']");
 check((await txt("#durations")).includes("11 / 25"),"hold");
 await page.locator("#group").selectOption("tail");
 check(await page.locator("#depthRows tr").count()===62,"tail symbols");
 await page.locator("#size").selectOption("2000");
 await page.locator("#bookCoin").fill("PIEVERSE");
 check(await page.locator("#depthRows tr").count()>=1,"depth search");
 await click("#high");check((await txt("#found")).includes("62"),"high");
 await click("#next");check((await txt("#found")).includes("2 / 7"),"pager");
 await page.locator("#search").fill("fight");
 check((await txt("#fundRows")).includes("Bybit"),"funding search");
 await page.locator("#asset").fill("UNKNOWN");
 check((await txt("#tierCards")).includes("未取得"),"missing tiers");
 check(await page.locator("#article section").count()===7,"sections");
 check(await page.locator("#article a[href^='https:']").count()>=55,"sources");
 check(await wide(),"wide overflow");
 await page.setViewportSize({width:390,height:844});
 check(await wide(),"mobile overflow");
 await page.locator("a[href='#lab']").first().click();
 return {title:await page.title(), text:await txt("#depthInfo"), sections:await page.locator("#article section").count(), docWidth:await page.evaluate(()=>document.documentElement.scrollWidth)}
}
