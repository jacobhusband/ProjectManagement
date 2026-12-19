const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');
const read = file => fs.readFileSync(path.join(__dirname, '..', file), 'utf8');
const js = read('script.js').replace(/\r\n/g,'\n');
const html = read('index.html');
const extract = name => js.match(new RegExp('^function ' + name + '\\([\\s\\S]*?^}\\r?$', 'm'))[0];

(async () => {
  const browser = await chromium.launch({headless:true, executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH || undefined});
  try {
    const page = await browser.newPage({viewport:{width:1366,height:768}});
    page.setDefaultTimeout(3000);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.setContent('<!doctype html>' + html.match(/<dialog id="publishSettingsDlg"[\s\S]*?<\/dialog>/)[0] +
      html.match(/<dialog id="publishExcelRefreshDlg"[\s\S]*?<\/dialog>/)[0] +
      '<button id="toolPublishDwgs">Publish</button>');
    for (const [,file] of html.matchAll(/href="([\w.-]+\.css)/g)) await page.addStyleTag({content:read(file)});
    const start = js.indexOf('  [\n    [\n      "automateProjectDisciplinePublish",');
    const end = js.indexOf('  [\n    [\n      "autoSelectProjectDisciplineDwgs",',start);
    assert.ok(start>0 && end>start);
    await page.addScriptTag({content:[
      'const userSettings={publishDwgOptions:{autoDetectPaperSize:true}}, PUBLISH_PAPER_SIZE_CUSTOM_VALUE="__custom__";',
      'function debouncedSaveUserSettings(){} async function saveUserSettings(){}',
      'document.querySelector("#toolPublishDwgs").onclick=()=>window.launched=true;',
      ...['setCheckboxValue','setRangeValue','setTextValue','setPublishPaperSizeControl','updatePublishDefaultsPreview',
        'syncPublishOptionsInputs','confirmCleanDrawingSelection'].map(extract),
      js.slice(start,end)
    ].join('\n')});
    await page.evaluate(()=>{
      window.preview={project:'P:/261425 Midtown Center',drawings:Array.from({length:25},(_,i)=>'Electrical/E'+i+' - Floor plan.dwg'),
        titleblocks:['Xrefs/TB.dwg','Arch/Other.dwg'],recommendedTitleblock:'Xrefs/TB.dwg',
        sizes:[{pdf:'Permit.pdf',page:1,width:36,height:24},{pdf:'Bid.pdf',page:1,width:42,height:30}]};
      window.result=confirmCleanDrawingSelection(preview);
    });
    const checkLayout = async () => {
      await page.evaluate(() => Promise.all(document.getAnimations().filter(a=>a.effect.getTiming().iterations!==Infinity).map(a=>a.finished.catch(()=>{}))));
      for(const width of [650,1366]){
        await page.setViewportSize({width,height:768});
        const fit = await page.locator('dialog[open]').evaluate(d=>{
          const rect=d.querySelector('footer').getBoundingClientRect();
          return rect.bottom<=innerHeight && rect.top>=0 && d.scrollWidth<=d.clientWidth+1;
        });
        assert.ok(fit);
      }
    };
    await checkLayout();
    if(process.env.CAD_CAPTURE) await page.screenshot({path:path.join(process.env.CAD_CAPTURE,'clean.png')});
    await page.getByText('Clear all').click();
    assert.ok(await page.locator('button[type=submit]').isDisabled());
    await page.locator('.cad-files input').first().check();
    await page.selectOption('[name=pdf]','1');
    await page.selectOption('[name=comparison]','fast');
    await page.uncheck('[name=reuse]');
    await page.click('button[type=submit]');
    const selected=await page.evaluate(()=>window.result);
    assert.deepEqual(selected.drawings,['Electrical/E0 - Floor plan.dwg']);
    assert.deepEqual([selected.width,selected.height,selected.pdfSource.pdf,selected.reviewMode,selected.useStageCache],[42,30,'Bid.pdf','fast',false]);
    await page.evaluate(()=>{window.result=confirmCleanDrawingSelection({...preview,sizes:[],recommendedTitleblock:null})});
    assert.ok(await page.locator('button[type=submit]').isDisabled());
    await page.selectOption('[name=titleblock]','Xrefs/TB.dwg');
    await page.fill('[name=width]','30');
    await page.fill('[name=height]','42');
    await page.click('button[type=submit]');
    const manual=await page.evaluate(()=>window.result);
    assert.deepEqual([manual.width,manual.height,manual.pdfSource],[30,42,null]);
    await page.evaluate(()=>{window.result=confirmCleanDrawingSelection(preview)});
    await page.click('.clean-drawings-dialog footer .ghost');
    assert.equal(await page.evaluate(()=>window.result),null);
    await page.evaluate(()=>{syncPublishOptionsInputs();document.getElementById('publishSettingsDlg').showModal()});
    await checkLayout();
    if(process.env.CAD_CAPTURE) await page.screenshot({path:path.join(process.env.CAD_CAPTURE,'publish.png')});
    const size='#publish_modal_paperSize';
    await page.selectOption(size,'__ask__');
    assert.equal(await page.evaluate(()=>userSettings.publishDwgOptions.autoDetectPaperSize),false);
    assert.equal(await page.evaluate(()=>userSettings.publishDwgOptions.paperSize),'');
    await page.selectOption(size,'');
    assert.equal(await page.evaluate(()=>userSettings.publishDwgOptions.autoDetectPaperSize),true);
    await page.selectOption(size,'__custom__');
    assert.ok(await page.locator('#publishFromSettings').isDisabled());
    await page.fill('#publish_modal_customPaperSize','Custom size');
    await page.uncheck('#publish_modal_stripPdfLayers');
    assert.match(await page.innerText('#publishDefaultsPreview'),/Custom size/);
    assert.match(await page.innerText('#publishDefaultsPreview'),/Preserved/);
    await page.click('#publishFromSettings');
    await page.waitForFunction(()=>window.launched);
    // Exercise the main tool card, including the actual click handler and run payload.
    const launch = js.indexOf('  document\n    .getElementById("toolPublishDwgs")\n    .addEventListener("click"');
    assert.ok(launch>0);
    await page.addScriptTag({content:[
      ...['normalizeWindowsPath','getWindowsPathLeaf','getWindowsPathParent','showDialog'].map(extract),
      js.slice(js.indexOf('const PUBLISH_PRINT_POLL_MS'),js.indexOf('function getPublishActivityProjectPath'))
        .replace('const PUBLISH_PAPER_SIZE_CUSTOM_VALUE = "__custom__";',''),
      'const resolveCadLaunchContextForTool=()=>({}), ensureAutocadPathLoaded=()=>true, resolveCadFilesBeforeLaunch=c=>c;',
      'const beginActivity=()=>1, waitForToolTurn=()=>true, getLaunchContextProjectRoot=()=>"P:/261425 Midtown Center";',
      js.slice(launch,js.indexOf('\n    });',launch)+8)
    ].join('\n')});
    await page.evaluate(()=>{
      userSettings.publishDwgOptions={paperSize:'',autoDetectPaperSize:true,stripPdfLayers:true,shrinkPercent:100};
      window.pywebview={api:{
        get_publish_print_list:()=>({status:'success',folderPath:'P:/261425 Midtown Center/Electrical',
          files:['General notes','Lighting plan','Power plan','Roof power','Single line','Schedules','Details','Specifications']
            .map((name,i)=>({path:'P:/Electrical/E'+i+'.1 '+name+'.dwg'}))}),
        detect_publish_paper_size:()=>({status:'detected',paperSize:document.querySelector('.publish-paper-chip').dataset.paperSize}),
        run_publish_script:(ctx,id,params)=>{ window.run={ctx,params};return {status:'success'}; }
      }};
    });
    await page.click('#toolPublishDwgs');
    await page.waitForSelector('#publishPrintList input');
    await checkLayout();
    if(process.env.CAD_CAPTURE) await page.screenshot({path:path.join(process.env.CAD_CAPTURE,'publish-sheets.png')});
    await page.click('#publishPrintNone');
    assert.ok(await page.isDisabled('#publishExcelRefreshPublish'));
    await page.click('#publishPrintAll');
    await page.locator('.publish-print-down').first().click();
    await page.uncheck('#publishRunStripLayers');
    await page.uncheck('#publishRunExcel');
    await page.fill('#publishRunQuality','70');
    await page.locator('.publish-paper-chip').nth(1).click();
    await page.click('#publishExcelRefreshPublish');
    await page.waitForFunction(()=>window.run);
    const run=await page.evaluate(()=>window.run);
    assert.match(run.ctx.cadFilePaths[0],/Lighting plan/);
    assert.deepEqual([run.params.stripPdfLayers,run.params.refreshExcelOleLinks,run.params.shrinkPercent],[false,false,70]);
    assert.match(run.params.paperSize,/ARCH full bleed E1/);
    await page.click('#toolPublishDwgs');
    await page.waitForSelector('#publishPrintList input');
    assert.equal(await page.inputValue('#publishRunQuality'),'100');
    assert.ok(await page.isChecked('#publishRunExcel'));
    await page.click('#publishExcelRefreshCancel');
    assert.deepEqual(errors,[]);
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});
