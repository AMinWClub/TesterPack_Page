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
    const previewPosts = [];
    let trackPreview = false;
    let sequence = 0;
    socket.onmessage = event => {
      const message = JSON.parse(event.data);
      if (message.method === 'Runtime.exceptionThrown') {
        exceptions.push(message.params.exceptionDetails.exception?.description || message.params.exceptionDetails.text);
      }
      if (trackPreview && message.method === 'Network.requestWillBeSent' && message.params.request.method === 'POST') {
        previewPosts.push(new URL(message.params.request.url).pathname);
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
          contextBusy, introHidden: document.querySelector('#intro')?.hidden,
          workspaceHidden: document.querySelector('#workspace')?.hidden,
          startDisabled: document.querySelector('#startButton')?.disabled,
          matchError: document.querySelector('.pack-match-error')?.textContent,
          packing: document.body.classList.contains('is-packing')
        })`);
        assert.fail(`${condition}\n${JSON.stringify({state, exceptions})}`);
      }
    }
    const click = selector => evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`);
    const headerCountdown = '.site-header .selection-countdown';
    const countdownText = () => evaluate('document.querySelector(".site-header [role=timer]").textContent');
    async function verifyHeaderCountdown() {
      const layout = await evaluate(`(() => {
        const countdown = document.querySelector(${JSON.stringify(headerCountdown)});
        const logo = document.querySelector('.site-header .logo').getBoundingClientRect();
        const link = document.querySelector('.site-header .secure-label').getBoundingClientRect();
        const timer = countdown.getBoundingClientRect();
        return {
          visible: !countdown.hidden && timer.width > 0 && timer.height > 0,
          between: logo.left >= timer.right && timer.left >= link.right,
          fits: link.left >= 0 && logo.right <= document.documentElement.clientWidth,
        };
      })()`);
      assert.deepEqual(layout, {visible:true, between:true, fits:true});
      const text = await countdownText();
      assert.match(text, /^[۰-۹]+:[۰-۹]{2}$/);
      return text;
    }
    async function verifySeasonFilter() {
      await ready('!document.querySelector("#collection").getAnimations().length');
      await evaluate('document.querySelector("#seasonFilter summary").scrollIntoView({block:"center", behavior:"instant"})');
      await click('#seasonFilter summary');
      const filter = await evaluate(`(() => {
        const menu = document.querySelector('#seasonFilter');
        const picker = menu.querySelector('.season-picker').getBoundingClientRect();
        const options = [...menu.querySelectorAll('.season-option')];
        return {
          options: options.map(option => option.querySelector('input').value),
          inViewport: menu.open && picker.left >= 0 && picker.right <= document.documentElement.clientWidth,
          visible: options.every(option => {
            const text = option.querySelector('span').getBoundingClientRect();
            return document.elementFromPoint(text.left + text.width / 2, text.top + text.height / 2)
              ?.closest('.season-option') === option;
          }),
        };
      })()`);
      assert.deepEqual(filter, {options:['spring', 'summer', 'autumn', 'winter'], inViewport:true, visible:true});
      await click('#seasonOptions input[value="winter"]');
      assert(await evaluate('activeSeasons.has("winter") && filteredProducts.length > 0 && filteredProducts.every(product => product.seasonKeys.includes("winter"))'));
      await click('#clearAllFilters');
    }
    async function verifyHandoff(selector) {
      await evaluate(`(() => {
        window.handoffChanges = [];
        const observer = new MutationObserver(records => records.forEach(({target}) => {
          window.handoffChanges.push({id: target.id, visible: !target.hidden});
        }));
        for (const id of ['matchingPanel', 'packingScene', 'selectionIntro']) {
          observer.observe(document.getElementById(id), {attributeFilter: ['hidden']});
        }
      })()`);
      await click(selector);
      await ready('!document.querySelector("#selectionIntro").hidden');
      const changes = await evaluate('window.handoffChanges');
      const packingStarted = changes.findIndex(change => change.id === 'packingScene' && change.visible);
      const packingEnded = changes.findIndex((change, index) => index > packingStarted && change.id === 'packingScene' && !change.visible);
      const introShown = changes.findIndex(change => change.id === 'selectionIntro' && change.visible);
      assert(packingStarted >= 0 && packingEnded > packingStarted && introShown > packingEnded, JSON.stringify(changes));
      assert(!changes.some(change => change.id === 'matchingPanel' && change.visible), JSON.stringify(changes));
    }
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
    await send('Network.enable');
    await send('Emulation.setEmulatedMedia', {features: [{name:'prefers-reduced-motion', value:'no-preference'}]});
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
      assert(await evaluate('!intro.hidden && !document.querySelector("#downloadMatch")'));
      assert(await evaluate('!document.querySelector("#introMatcherHint").hidden && document.querySelector("#introMatcherCount").textContent === farsiNumber(3) && document.querySelector("#introCustomerCount").textContent === farsiNumber(3)'));
      const firstCountdown = await verifyHeaderCountdown();
      await ready('!contextBusy && !document.querySelector("#startButton").disabled');
      await click('#startButton');
      await ready('!document.querySelector("#workspace").inert');
      await ready(`document.querySelector(".site-header [role=timer]").textContent < ${JSON.stringify(firstCountdown)}`);
      assert(await evaluate('document.querySelector("#totalCount").textContent === farsiNumber(3)'));
      const firstTitle = await evaluate('document.querySelector("#previewQuestionTitle").textContent');
      await click(firstAnswer);
      await ready('questionnaireSelection.questionnaire.revision === 1 && !flowBusy');
      await reload();
      await ready('!contextBusy && !document.querySelector("#workspace").inert');
      assert((await verifyHeaderCountdown()) < firstCountdown);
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
        await verifyHandoff('#retryMatcher');
      } else {
        await verifyHandoff('.preview-next');
      }
      assert(await evaluate('fixedPids.length === 3 && MAX_TESTERS === 3 && selected.length === 0'));
      await click('#continueToCatalog');
      await ready('catalogState === "ready" && document.body.classList.contains("is-catalog")');
      if (retryInventory) {
        await send('Emulation.setDeviceMetricsOverride', {width:320, height:740, deviceScaleFactor:1, mobile:true});
        await verifyHeaderCountdown();
        await send('Emulation.setDeviceMetricsOverride', {width, height, deviceScaleFactor:1, mobile:true});
      }
      await evaluate('window.scrollTo({top:400, behavior:"instant"})');
      await ready('scrollY > 50 && document.querySelector(".site-header").getBoundingClientRect().top === 0');
      await verifyHeaderCountdown();
      await verifySeasonFilter();
      const fixed = await evaluate('fixedPids');
      const aliases = await evaluate('questionnaireSelection.matcher.excluded_alias_pids');
      const purchased = await evaluate('questionnaireSelection.purchased_excluded_pids');
      const hidden = [...fixed, ...aliases, ...purchased];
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
      if (!retryInventory) {
        assert.deepEqual(purchased, ['30']);
        assert(await evaluate('PERFUMES.some(product => product.pid === "30")'));
        assert.deepEqual(await search('Original Source Perfume 30'), []);
        await search('');
        await evaluate('toggleProduct("30")');
        assert.equal(await evaluate('selected.length'), 0);
      }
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
      const openingReview = await evaluate(`(() => {
        document.querySelector('#pack').click();
        const dialog = document.querySelector('#packReviewDialog');
        const liner = dialog.querySelector('.pack-review-liner');
        return {
          open: dialog.open,
          linerVisible: liner?.getBoundingClientRect().width > 0 && getComputedStyle(liner).backgroundColor !== 'rgba(0, 0, 0, 0)',
          contentsHidden: document.querySelector('#packReviewContents').hidden,
        };
      })()`);
      assert.deepEqual(openingReview, {open:true, linerVisible:true, contentsHidden:true});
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
      assert(await evaluate(`document.querySelector(${JSON.stringify(headerCountdown)}).hidden`));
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
    assert(await evaluate(`document.querySelector(${JSON.stringify(headerCountdown)}).hidden`));
    assert(await evaluate('document.querySelector("#pack").hidden'));
    await navigate('/Ab09Ab09Ab09Ab09Ab');
    await ready('selectionState === "error" && !document.querySelector("#orderState").hidden');
    trackPreview = true;
    await send('Emulation.setDeviceMetricsOverride', {width:390, height:844, deviceScaleFactor:1, mobile:true});
    await navigate('/catalog-v2');
    await ready('selectionState === "preview" && !document.querySelector("#intro").hidden');
    assert(await evaluate(`document.querySelector(${JSON.stringify(headerCountdown)}).hidden`));
    await click('#startButton');
    await ready('!document.querySelector("#workspace").inert');
    for (let index = 0; index < 6; index++) {
      await click('.preview-option input');
      if (index < 5) await click('.preview-next');
    }
    await verifyHandoff('.preview-next');
    assert(await evaluate('!document.querySelector("#downloadMatch, #packMatchResult") && document.querySelector("#continueToCatalog").textContent.trim() === "ادامه"'));
    assert(await evaluate('document.querySelector("#selectionIntroTitle").textContent.includes(farsiNumber(MAX_TESTERS))'));
    await click('#continueToCatalog');
    await ready('catalogState === "ready" && document.body.classList.contains("is-catalog")');
    await verifySeasonFilter();
    assert(await evaluate('excludedCatalogPids.size > 0 && filteredProducts.every(product => !fixedHas(product.pid))'));
    const previewCapacity = await evaluate('MAX_TESTERS');
    for (let count = 1; count <= previewCapacity; count++) {
      await click('.product-button:not(:disabled)[aria-pressed="false"]');
      await ready(`selected.length === ${count}`);
    }
    await click('#openDrawer');
    await ready('document.querySelector("#packReviewDialog").open && !document.querySelector("#packReviewContents").hidden');
    await click('#submitPackReview');
    await ready('!document.querySelector("#submittedSelection").hidden');
    assert.equal(await evaluate('document.querySelectorAll("#submittedList li").length'), previewCapacity);
    await reload();
    await ready('selectionState === "preview" && selected.length === 0');
    assert.deepEqual(previewPosts, ['/api/tester/preview/allocation']);
    assert.deepEqual(exceptions, []);
    console.log('PASS: Flow v2 mobile and desktop, header countdown, stock retry, catalog exclusions, manual-only review and refreshed receipt, combined submission and independent preview.');
  } finally {
    socket?.close();
    browser.kill();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
