const assert = require("node:assert/strict");
const {pathToFileURL} = require("node:url");
const {chromium} = require("playwright");

async function main() {
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH});
  try {
    for(const width of [360, 1120]){
      const page = await browser.newPage({viewport:{width, height:840}, offline:true});
      page.setDefaultTimeout(5000);
      const errors = [];
      page.on("pageerror", e=>errors.push(e.message));
      for(const mode of ["proposed", "speed-only", "reviewed"]){
        await page.goto(pathToFileURL("local-data/"+mode+"/review.html").href);
        assert.deepEqual(errors, []);
        const held = mode!=="reviewed";
        assert.equal(await page.textContent("#status"), held?"hold":"pass");
        assert.equal(await page.isDisabled("#next"), !held);
        assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
        assert.match(await page.textContent("#tab-speed"), mode==="proposed"?/· 24$/:/· 0$/);
        await page.click("#tab-brake");
        assert.equal(await page.getAttribute("#tab-brake","aria-pressed"),"true");
        assert.match(await page.textContent("#values"), held?/p1 100 %/:/p2 0 %/);
        await page.click("#later");
        assert.match(await page.textContent("#tick"), /7812.*Holdout/);
        await page.locator("#cursor").press("ArrowRight");
        assert.match(await page.textContent("#tick"), /7813/);
        if(held){
          await page.click("#next");
          assert.match(await page.textContent("#tick"), /7814/);
        }
        if(mode==="proposed"){
          await page.getByText("Inspect #7811").click();
          assert.match(await page.textContent("#tick"), /7811/);
          assert.match(await page.textContent("#values"), /-225.152/);
          assert.equal(await page.getAttribute("#tab-speed","aria-pressed"),"true");
        }
        await page.click("summary");
        assert.equal(await page.locator("#hashes code").count(),5);
        assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
        assert.deepEqual(errors, []);
        console.log(width,mode,"passed");
      }
      await page.close();
    }
  } finally {
    await browser.close();
  }
}
main().catch(error=>{console.error(error);process.exitCode=1});
