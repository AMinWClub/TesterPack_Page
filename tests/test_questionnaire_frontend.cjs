// Start tests.selection_preview with --flow-v2 --port 8791 on an isolated MongoDB.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawn, execFileSync } = require('node:child_process');

const base = process.env.QUESTIONNAIRE_TEST_BASE_URL || 'http://127.0.0.1:8791';
const executable = process.env.CATALOG_BROWSER_PATH || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe';
const python = process.env.SELECTION_TEST_PYTHON || path.resolve(process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python');
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));

async function until(check, description) {
  for (let attempt = 0; attempt < 250; attempt++) {
    if (await check()) return;
    await wait(100);
  }
  assert.fail(description);
}

async function main() {
  const { fixtures } = JSON.parse(fs.readFileSync('test-artifacts/selection-preview.json', 'utf8'));
  assert(fixtures.flow_v2_mobile, 'Start the selection test server with --flow-v2.');
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'tester-pack-edge-'));
  const browser = spawn(executable, ['--headless=new', '--disable-gpu', '--no-first-run',
    '--remote-debugging-port=9231', `--user-data-dir=${profile}`, 'about:blank'], {windowsHide:true, stdio:'ignore'});
  let socket;
  try {
    let tab;
    await until(async () => {
      try {
        tab = (await (await fetch('http://127.0.0.1:9231/json/list')).json()).find(item => item.type === 'page');
        return tab;
      } catch {
        return false;
      }
    }, 'Browser debugging endpoint unavailable.');
    socket = new WebSocket(tab.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => {
      socket.onopen = resolve;
      socket.onerror = reject;
    });
    const responses = new Map();
    const exceptions = [];
    let sequence = 0;
    socket.onmessage = event => {
      const message = JSON.parse(event.data);
      if (message.method === 'Runtime.exceptionThrown') {
        exceptions.push(message.params.exceptionDetails.exception?.description || message.params.exceptionDetails.text);
      }
      if (responses.has(message.id)) {
        responses.get(message.id)(message.result);
        responses.delete(message.id);
      }
    };
    const send = (method, params = {}) => new Promise(resolve => {
      const id = ++sequence;
      responses.set(id, resolve);
      socket.send(JSON.stringify({id, method, params}));
    });
    const evaluate = async expression => {
      const response = await send('Runtime.evaluate', {expression, returnByValue:true});
      if (response?.exceptionDetails) throw new Error(response.exceptionDetails.exception?.description);
      return response?.result?.value;
    };
    async function ready(condition) {
      try {
        await until(() => evaluate(`typeof selectionState !== "undefined" && (${condition})`), condition);
      } catch {
        const state = await evaluate(`({
          selectionState, mode: document.body.dataset.selectionMode,
          matchError: document.querySelector('.pack-match-error')?.textContent,
          packing: document.body.classList.contains('is-packing'),
          results: document.querySelectorAll('#packMatchResult li').length
        })`);
        assert.fail(`${condition}\n${JSON.stringify({state, exceptions})}`);
      }
    }
    const click = selector => evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`);
    const navigate = async pathname => {
      await send('Page.navigate', {url:base + pathname});
      await until(() => evaluate(`location.pathname === ${JSON.stringify(pathname)} && document.readyState === "complete"`), pathname);
    };
    const reload = async () => {
      await evaluate('window.beforeQuestionnaireReload = true');
      await send('Page.reload');
      await ready('!window.beforeQuestionnaireReload');
    };

    await send('Runtime.enable');
    await send('Page.enable');
    for (const [scenario, width, height] of [['flow_v2_mobile', 390, 844], ['flow_v2_desktop', 1440, 900]]) {
      const retryInventory = scenario === 'flow_v2_mobile';
      const setStock = inStock => execFileSync(python, ['-c', 'import asyncio; from tests.selection_preview import set_preview_pack_stock; '
        + `asyncio.run(set_preview_pack_stock(${inStock ? 'True' : 'False'}))`], {windowsHide:true});
      await send('Emulation.setDeviceMetricsOverride', {width, height, deviceScaleFactor:1, mobile:width < 500});
      await navigate(fixtures[scenario].path);
      await ready('isQuestionnaireSelection && !contextBusy && selectionState === "pending"');
      assert(await evaluate('!intro.hidden && document.querySelector("#downloadMatch").hidden'));
      await click('#startButton');
      await ready('!document.querySelector("#workspace").inert');
      const firstTitle = await evaluate('document.querySelector("#previewQuestionTitle").textContent');
      await click('.preview-option input');
      await ready('questionnaireSelection.questionnaire.revision === 1 && !flowBusy');
      await reload();
      await ready('!contextBusy && !document.querySelector("#workspace").inert');
      assert.equal(await evaluate('Object.keys(questionnaireSelection.questionnaire.answers).length'), 1);
      await click('.preview-back');
      assert.equal(await evaluate('document.querySelector("#previewQuestionTitle").textContent'), firstTitle);
      assert(await evaluate('document.querySelector(".preview-option input").checked'));
      await click('.preview-next');
      for (let index = 2; index <= 6; index++) {
        await click('.preview-option input');
        await ready(`questionnaireSelection.questionnaire.revision === ${index} && !flowBusy`);
        if (index < 6) await click('.preview-next');
      }
      if (retryInventory) {
        setStock(false);
        try {
          await click('.preview-next');
          await ready('!document.querySelector("#retryMatcher").disabled && !document.querySelector("#matchingPanel").hidden');
          assert(await evaluate('questionnaireSelection.flow_stage === "matching" && fixedPids.length === 0'));
          await reload();
          await ready('!contextBusy && !document.querySelector("#matchingPanel").hidden');
          assert.equal(await evaluate('Object.keys(questionnaireSelection.questionnaire.answers).length'), 6);
        } finally {
          setStock(true);
        }
        await click('#retryMatcher');
      } else {
        await click('.preview-next');
      }
      await ready('!document.querySelector("#selectionIntro").hidden');
      assert(await evaluate('fixedPids.length === 3 && MAX_TESTERS === 3 && selected.length === 0'));
      await click('#continueToCatalog');
      await ready('catalogState === "ready" && document.body.classList.contains("is-catalog")');
      const fixed = await evaluate('fixedPids');
      await evaluate('toggleProduct(fixedPids[0])');
      assert.equal(await evaluate('selected.length'), 0);
      await click('.product-button:not(:disabled)[aria-pressed="false"]');
      await ready('!flowBusy && selected.length === 1');
      const draft = await evaluate('selected[0]');
      await reload();
      await ready('!contextBusy && catalogState === "ready"');
      assert.deepEqual(await evaluate('fixedPids'), fixed);
      assert.equal(await evaluate('selected[0]'), draft);
      for (let count = 2; count <= 3; count++) {
        await click('.product-button:not(:disabled)[aria-pressed="false"]');
        await ready(`!flowBusy && selected.length === ${count}`);
      }
      await ready('document.querySelector("#openDrawer").textContent === "مشاهده و ثبت"');
      await click('#pack');
      await ready('document.querySelector("#packReviewDialog").open && !document.querySelector("#packReviewContents").hidden');
      assert.equal(await evaluate('document.querySelectorAll("#packReviewCards #selectedList .selected-item").length'), 6);
      assert.equal(await evaluate('document.querySelectorAll("#packReviewCards [data-remove]").length'), 3);
      assert(await evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth'));
      await click('#submitPackReview');
      await ready('selectionState === "submitted" && !document.querySelector("#packReviewDialog").open');
      const receipt = await evaluate('[...document.querySelectorAll("#submittedList li")].map(node => node.textContent)');
      assert.equal(receipt.length, 6);
      await reload();
      await ready('selectionState === "submitted"');
      assert.deepEqual(await evaluate('[...document.querySelectorAll("#submittedList li")].map(node => node.textContent)'), receipt);
    }

    await navigate(fixtures.flow_v2_expired.path);
    await ready('selectionState === "expired" && !document.querySelector("#selectionNotice").hidden');
    assert(await evaluate('document.querySelector("#pack").hidden'));
    await navigate('/Ab09Ab09Ab09Ab09Ab');
    await ready('selectionState === "error" && !document.querySelector("#orderState").hidden');
    await navigate('/catalog-v2');
    await ready('selectionState === "preview" && !document.querySelector("#intro").hidden');
    await click('#startButton');
    await ready('!document.querySelector("#workspace").inert');
    for (let index = 0; index < 6; index++) {
      await click('.preview-option input');
      await click('.preview-next');
    }
    await ready('!document.querySelector("#selectionIntro").hidden');
    assert(await evaluate('!document.querySelector("#downloadMatch").hidden && document.querySelectorAll("#packMatchResult li").length === 10'));
    assert.deepEqual(exceptions, []);
    console.log('PASS: Flow v2 mobile and desktop, persisted form and draft, stock failure and retry, fixed selections, combined receipt, expired and invalid links, independent matcher preview.');
  } finally {
    socket?.close();
    browser.kill();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
