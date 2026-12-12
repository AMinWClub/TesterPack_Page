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
    const search = text => evaluate(`(() => {
      const input = document.querySelector('#searchInput');
      input.value = ${JSON.stringify(text)};
      input.dispatchEvent(new Event('input'));
      return filteredProducts.map(product => product.pid);
    })()`);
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
      const firstAnswer = retryInventory ? '.preview-option input[value="feminine"]' : '.preview-option input';
      const setStock = (inStock, onlyAliasPack = false) => execFileSync(python, ['-c',
        'import asyncio; from tests.selection_preview import set_preview_pack_stock; '
        + `asyncio.run(set_preview_pack_stock(${inStock ? 'True' : 'False'}, only_alias_pack=${onlyAliasPack ? 'True' : 'False'}))`],
      {windowsHide:true});
      await send('Emulation.setDeviceMetricsOverride', {width, height, deviceScaleFactor:1, mobile:width < 500});
      await navigate(fixtures[scenario].path);
      await ready('isQuestionnaireSelection && !contextBusy && selectionState === "pending"');
      assert(await evaluate('!intro.hidden && document.querySelector("#downloadMatch").hidden'));
      await click('#startButton');
      await ready('!document.querySelector("#workspace").inert');
      assert(await evaluate('document.querySelector("#totalCount").textContent === farsiNumber(3)'));
      const firstTitle = await evaluate('document.querySelector("#previewQuestionTitle").textContent');
      await click(firstAnswer);
      await ready('questionnaireSelection.questionnaire.revision === 1 && !flowBusy');
      await reload();
      await ready('!contextBusy && !document.querySelector("#workspace").inert');
      assert.equal(await evaluate('Object.keys(questionnaireSelection.questionnaire.answers).length'), 1);
      await click('.preview-back');
      assert.equal(await evaluate('document.querySelector("#previewQuestionTitle").textContent'), firstTitle);
      assert(await evaluate(`document.querySelector(${JSON.stringify(firstAnswer)}).checked`));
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
          setStock(true, true);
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
      const aliases = await evaluate('questionnaireSelection.matcher.excluded_alias_pids');
      const hidden = [...fixed, ...aliases];
      async function checkExclusion() {
        const view = await evaluate(`({
          products: PERFUMES.map(product => product.pid),
          shown: filteredProducts.map(product => product.pid),
          lookup: fixedPids.every(pid => productsByPid.has(pid))
            && PERFUMES.filter(product => ${JSON.stringify(aliases)}.includes(product.pid)).every(product => productsByPid.has(product.pid)),
          count: document.querySelector("#resultCount").textContent,
        })`);
        assert.deepEqual(view.shown, view.products.filter(pid => !hidden.includes(pid)));
        assert(view.lookup, 'Fixed products and aliases remain in the detail lookup.');
        assert.equal(view.count, await evaluate('farsiNumber(filteredProducts.length) + " رایحه"'));
        assert.equal(await evaluate('MAX_TESTERS'), 3);
      }
      await checkExclusion();
      if (retryInventory) {
        assert.deepEqual(aliases, ['7608']);
        assert.deepEqual(await search('Canonical Alias Fixture'), []);
        assert.deepEqual(await search(await evaluate('getProduct(fixedPids[0]).name')), []);
        assert.deepEqual(await search('Original Source Perfume 30'), ['30']);
        await search('');
        assert(await evaluate('getProduct("7608").accordKeys.includes("ozonic") && !document.querySelector("#accordOptions input[value=ozonic]")'));
        await click('[data-filter="یونیسکس"]');
        assert.equal(await evaluate('filteredProducts.length'), 30);
        assert.equal(await evaluate('document.querySelector("#resultCount").textContent'), await evaluate('farsiNumber(30) + " رایحه"'));
        const paged = await evaluate(`(() => {
          renderCatalog();
          const first = [...document.querySelectorAll('.product-card')].map(card => card.dataset.id);
          document.querySelector('#catalogMore').click();
          const last = [...document.querySelectorAll('.product-card')].map(card => card.dataset.id);
          return {first, last, expected: filteredProducts.map(product => product.pid), more: !document.querySelector('#catalogMore').hidden};
        })()`);
        assert.equal(paged.first.length, 24);
        assert.deepEqual(paged.first, paged.expected.slice(0, 24));
        assert.deepEqual(paged.last, paged.expected);
        assert.equal(paged.more, false);
        await evaluate(`recommendedPids = [fixedPids[0], '2', '7608', '1']; recommendedPidSet = new Set(recommendedPids)`);
        await click('#forYouFilter');
        assert.deepEqual(await evaluate('filteredProducts.map(product => product.pid)'), ['2', '1']);
        await click('[data-filter="all"]');
        await evaluate('loadCatalog()');
        await ready('!catalogLoading && catalogState === "ready"');
        await checkExclusion();
        await evaluate('loadSelectionContext()');
        await ready('!contextBusy');
        await checkExclusion();
      }
      await evaluate('toggleProduct(fixedPids[0])');
      assert.equal(await evaluate('selected.length'), 0);
      await click('#pack');
      await ready('document.querySelector("#packReviewDialog").open && !document.querySelector("#packReviewContents").hidden');
      assert(await evaluate('document.querySelector("#packReviewCards #selectedList .selection-empty") !== null'));
      assert.equal(await evaluate('document.querySelectorAll("#packReviewCards #selectedList .selected-item").length'), 0);
      await click('#closePackReview');
      await ready('!document.querySelector("#packReviewDialog").open');
      await click('.product-button:not(:disabled)[aria-pressed="false"]');
      await ready('!flowBusy && selected.length === 1');
      const draft = await evaluate('selected[0]');
      await reload();
      await ready('!contextBusy && catalogState === "ready"');
      assert.deepEqual(await evaluate('fixedPids'), fixed);
      assert.equal(await evaluate('selected[0]'), draft);
      await checkExclusion();
      for (let count = 2; count <= 3; count++) {
        await click('.product-button:not(:disabled)[aria-pressed="false"]');
        await ready(`!flowBusy && selected.length === ${count}`);
      }
      await ready('document.querySelector("#openDrawer").textContent === "مشاهده و ثبت"');
      await click('#pack');
      await ready('document.querySelector("#packReviewDialog").open && !document.querySelector("#packReviewContents").hidden');
      const customerPids = await evaluate('selected');
      const savedCustomerNames = await evaluate('questionnaireSelection.customer.selected_names');
      const manualDisplayNames = await evaluate('selected.map(pid => displayName(getProduct(pid)))');
      const reviewNames = await evaluate('[...document.querySelectorAll("#packReviewCards #selectedList .selected-info strong")].map(node => node.textContent)');
      assert.deepEqual(reviewNames, manualDisplayNames);
      assert.equal(await evaluate('document.querySelectorAll("#packReviewCards [data-remove]").length'), 3);
      assert(await evaluate('document.querySelector("#progressTrack").getAttribute("aria-valuenow") === "3" && document.querySelector("#progressTrack").getAttribute("aria-valuemax") === "3"'));
      assert(await evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth'));
      await click('#submitPackReview');
      await ready('selectionState === "submitted" && !document.querySelector("#packReviewDialog").open');
      const receipt = await evaluate('[...document.querySelectorAll("#submittedList li")].map(node => node.textContent)');
      assert.deepEqual(receipt, savedCustomerNames);
      assert.deepEqual(await evaluate('questionnaireSelection.selected_pids'), [...fixed, ...customerPids]);
      assert.deepEqual(await evaluate('questionnaireSelection.selection_breakdown.customer_pids'), customerPids);
      assert.deepEqual(await evaluate('[...document.querySelectorAll("#modalSelected li")].map(node => node.textContent)'), receipt);
      assert(await evaluate('document.querySelector("#modalDescription").textContent.startsWith(farsiNumber(3))'));
      assert(await evaluate('document.querySelector("#submittedSelection [data-tester-count]").textContent === farsiNumber(3)'));
      await reload();
      await ready('selectionState === "submitted"');
      assert.equal(await evaluate('PERFUMES.length'), 0);
      assert.deepEqual(await evaluate('[...document.querySelectorAll("#submittedList li")].map(node => node.textContent)'), receipt);
      assert(await evaluate('document.querySelector("#submittedSelection [data-tester-count]").textContent === farsiNumber(3)'));
      if (retryInventory) setStock(true);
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
    await click('#continueToCatalog');
    await ready('catalogState === "ready" && document.body.classList.contains("is-catalog")');
    assert.deepEqual(await search('Canonical Alias Fixture'), ['7608']);
    assert.deepEqual(exceptions, []);
    console.log('PASS: Flow v2 mobile and desktop, stock retry, catalog exclusions, manual-only review and refreshed receipt, combined submission and independent preview.');
  } finally {
    socket?.close();
    browser.kill();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
