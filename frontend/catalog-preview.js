(()=>{
const $=id=>document.getElementById(id),pack=$('pack'),model=$('packModel'),intro=$('intro'),workspace=$('workspace'),bar=$('mobileSelectionBar'),startButton=$('startButton'),introSlot=$('introSlot'),dockSlot=$('dockSlot');
const production = document.body.dataset.selectionMode === 'production';
const reduced=matchMedia('(prefers-reduced-motion: reduce)');let phase='intro',flight=null,resizeFrame=0;
let packReview = null;
function position(rect){pack.style.left=rect.left+'px';pack.style.top=rect.top+'px';pack.style.setProperty('--pack-w',rect.width+'px');pack.style.setProperty('--pack-h',rect.height+'px');}
function flightKeyframes(from, to) {
  const dx = from.left - to.left;
  const dy = from.top - to.top;
  const scale = from.width / to.width;
  return [
    {transform: `translate(${dx}px,${dy}px) scale(${scale})`},
    {transform: `translate(${dx * .62 - 12}px,${dy * .67 - 34}px) scale(${1 + (scale - 1) * .68})`, offset: .40},
    {transform: 'translate(0,0) scale(1)'},
  ];
}
function align() {
  if (phase === 'intro') {
    position(introSlot.getBoundingClientRect());
    return;
  }
  if (phase === 'reviewing') {
    if (packReview?.status === 'open') layoutPackReview(packReview);
    return;
  }

  const target = dockSlot.getBoundingClientRect();
  if (phase === 'ready') {
    position(target);
    return;
  }
  if (!flight) return;

  const {left, top, width, height} = flight.to;
  if (target.left === left && target.top === top && target.width === width && target.height === height) return;

  // The scrollbar can resize the viewport as the form opens. Retarget the current flight in place.
  position(target);
  flight.animation.effect.setKeyframes(flightKeyframes(flight.from, target));
  flight.to = target;
}
function schedule(){cancelAnimationFrame(resizeFrame);resizeFrame=requestAnimationFrame(align);}
function finish(){phase='ready';flight=null;position(dockSlot.getBoundingClientRect());pack.classList.add('docked');pack.disabled=true;pack.tabIndex=-1;pack.setAttribute('aria-hidden','true');workspace.inert=false;bar.inert=false;const title=$('stageTitle');title.focus({preventScroll:true});}
async function start(){if(phase!=='intro'||(production && (selectionState!=='pending'||contextBusy)))return;phase='moving';const from=introSlot.getBoundingClientRect();startButton.disabled=true;pack.disabled=true;intro.inert=true;document.body.classList.add('started');
// Keep the initial page visible long enough to fade, but remove it from layout for the next scene.
if(!reduced.matches)await new Promise(r=>setTimeout(r,260));
if(production && selectionState!=='pending'){phase='intro';return;}
intro.hidden=true;workspace.hidden=false;bar.hidden=false;$('previewDock').hidden=false;window.scrollTo(0,0);
// Calculate the final dock position without its entrance translation.
const to=dockSlot.getBoundingClientRect();requestAnimationFrame(()=>{bar.classList.add('visible');workspace.classList.add('visible');});
position(to);
if(reduced.matches||!pack.animate){finish();return}
// FLIP: a single pack, scaled and translated along a soft arc, with one 3D turn.
const timing = {duration:1250,easing:'cubic-bezier(.32,.08,.20,1)',fill:'both'};
const animation = pack.animate(flightKeyframes(from, to), timing);
const spin = model.animate([{transform:'rotateY(0deg) rotateZ(0deg)'},{transform:'rotateY(-180deg) rotateZ(-5deg)',offset:.45},{transform:'rotateY(-360deg) rotateZ(0deg)'}], timing);
flight = {from, to, animation};
try {await Promise.all([animation.finished, spin.finished]);} catch {}
animation.cancel();
spin.cancel();
finish();
}
startButton.addEventListener('click',start);window.addEventListener('resize',schedule);window.addEventListener('scroll',()=>{if(phase==='intro')schedule()},{passive:true});window.addEventListener('orientationchange',schedule);if(window.visualViewport)window.visualViewport.addEventListener('resize',schedule);if(document.fonts)document.fonts.ready.then(schedule);align();

function moveBetween(from, to, angle = 0) {
  return `translate(${to.left - from.left}px, ${to.top - from.top}px) rotate(${angle}deg) scale(${to.width / from.width}, ${to.height / from.height})`;
}

function motionGroup() {
  const animations = [];
  return {
    play(element, keyframes, duration) {
      const animation = element.animate(keyframes, {duration, easing:'cubic-bezier(.27,.64,.26,1)', fill:'both'});
      animations.push(animation);
      return animation.finished;
    },
    cancel() {
      for (const animation of animations) animation.cancel();
    },
  };
}

const front = 'rotateY(0deg)';
const rear = 'rotateY(-180deg)';
const openDoor = 'rotateY(-139deg)';

async function packQuestionPaper(paper) {
  if (reduced.matches || !pack.animate) return;

  const scene = $('packingScene');
  const door = $('packDoor');
  const insert = $('packInsert');
  const source = paper.getBoundingClientRect();

  const sheet = paper.cloneNode(true);
  sheet.inert = true;
  sheet.classList.add('packing-paper');
  for (const node of sheet.querySelectorAll('[id], [name]')) {
    node.removeAttribute('id');
    node.removeAttribute('name');
  }
  Object.assign(sheet.style, {
    top: `${source.top}px`,
    left: `${source.left}px`,
    width: `${source.width}px`,
    height: `${source.height}px`,
  });

  const {play, cancel} = motionGroup();

  phase = 'packing';
  document.body.classList.add('is-packing');

  try {
    // The last question may have scrolled the order details out of view.
    window.scrollTo({top: 0, behavior: 'instant'});
    const viewportWidth = document.documentElement.clientWidth;
    const viewportHeight = window.innerHeight;
    const stageTop = workspace.querySelector('.order-card').getBoundingClientRect().bottom + 8;
    const stageBottom = bar.getBoundingClientRect().top - 8;
    const stageHeight = stageBottom - stageTop;
    if (stageHeight < 24) return;

    const dock = dockSlot.getBoundingClientRect();
    const boxWidth = Math.min(210, viewportWidth * .37, stageHeight * .56);
    const boxHeight = boxWidth * 780 / 550;
    const box = {
      left: viewportWidth / 2 - boxWidth * .2,
      top: stageTop + (stageHeight - boxHeight) * .55,
      width: boxWidth,
      height: boxHeight,
    };
    const launchWidth = Math.min(dock.width, box.width);
    const launchHeight = dock.height * launchWidth / dock.width;
    const launch = {left: dock.left, top: stageBottom - launchHeight, width: launchWidth, height: launchHeight};

    const paperAngle = -8;
    const paperScale = Math.min(.95, viewportWidth * .45 / source.width, stageHeight * .57 / source.height);
    const tiltedRise = source.width * paperScale * Math.sin(Math.abs(paperAngle) * Math.PI / 180);
    const raisedPaper = {
      left: Math.max(12, box.left - box.width * .55 - source.width * paperScale * .77),
      top: Math.max(stageTop + tiltedRise, box.top - source.height * paperScale * .35),
      width: source.width * paperScale,
      height: source.height * paperScale,
    };

    scene.style.clipPath = `inset(${stageTop}px 0 ${viewportHeight - stageBottom}px)`;
    scene.append(sheet);
    scene.hidden = false;
    pack.classList.add('packing');
    position(box);

    const lifted = moveBetween(source, raisedPaper, paperAngle);
    const docked = moveBetween(box, dock);
    const aboveBar = moveBetween(box, launch);
    await Promise.all([
      play(pack, [{transform: docked}, {transform: aboveBar, offset: .36}, {transform: 'none'}], 650),
      play(model, {transform:[front, rear]}, 650),
      play(sheet, {transform:['none', lifted]}, 650),
    ]);
    await play(door, {transform:[front, openDoor]}, 500);

    // Measure the projected paper pocket with the rear of the pack facing the screen.
    const pocket = insert.getBoundingClientRect();
    const intoPack = moveBetween(source, pocket);
    await play(sheet, {transform:[lifted, intoPack]}, 620);
    insert.classList.add('has-paper');
    await play(sheet, {opacity:[1, 0]}, 120);

    await play(door, {transform:[openDoor, front]}, 460);
    await Promise.all([
      play(model, {transform:[rear, front]}, 620),
      play(pack, [{transform: 'none'}, {transform: aboveBar, offset: .64}, {transform: docked}], 640),
    ]);
  } finally {
    cancel();
    insert.classList.remove('has-paper');
    sheet.remove();
    scene.hidden = true;
    scene.style.removeProperty('clip-path');
    pack.classList.remove('packing');
    document.body.classList.remove('is-packing');
    phase = 'ready';
    align();
  }
}

let receivingPack = null;

function openPackNearDock() {
  const dock = dockSlot.getBoundingClientRect();
  const width = Math.min(dock.width * .82, window.innerHeight * .22);
  const height = width * dock.height / dock.width;
  const box = {
    left: Math.max(dock.left, width + 12),
    top: bar.getBoundingClientRect().top - height - 8,
    width,
    height,
  };
  const motion = motionGroup();
  phase = 'receiving';
  pack.classList.add('receiving');
  position(box);

  const opened = Promise.all([
    motion.play(pack, {transform:[moveBetween(box, dock), 'none']}, 320),
    motion.play(model, {transform:[front, rear]}, 330),
  ]).then(() => motion.play($('packDoor'), {transform:[front, openDoor]}, 220));

  let settle;
  const settled = new Promise(resolve => { settle = resolve; });
  return {box, motion, opened, settled, settle, pending: 0, closing: null};
}

async function closeReceivingPack(receiver) {
  const {box, motion, opened} = receiver;
  try {
    await opened;
    await motion.play($('packDoor'), {transform:[openDoor, front]}, 220);
    const dock = dockSlot.getBoundingClientRect();
    await Promise.all([
      motion.play(model, {transform:[rear, front]}, 300),
      motion.play(pack, {transform:['none', moveBetween(box, dock)]}, 320),
    ]);
  } finally {
    motion.cancel();
    pack.classList.remove('receiving');
    receivingPack = null;
    phase = 'ready';
    align();
    receiver.settle();
  }
}

async function flyProductCard(pid) {
  if (reduced.matches || !pack.animate) return;
  const catalog = $('previewCatalog');
  const card = catalog.querySelector(`.product-card[data-id="${CSS.escape(pid)}"]`);
  if (!card) return;

  const source = card.getBoundingClientRect();
  const copy = card.cloneNode(true);
  copy.classList.add('flying-product');
  copy.removeAttribute('data-id');
  copy.querySelector('[data-toggle]')?.removeAttribute('data-toggle');
  copy.querySelector('img')?.setAttribute('loading', 'eager');
  copy.inert = true;
  copy.setAttribute('aria-hidden', 'true');
  Object.assign(copy.style, {
    left: `${source.left}px`,
    top: `${source.top}px`,
    width: `${source.width}px`,
    height: `${source.height}px`,
  });

  // Cards selected in quick succession share the same opening at the dock.
  while (receivingPack?.closing) await receivingPack.closing;
  const receiver = receivingPack ??= openPackNearDock();
  receiver.pending++;

  const {play, cancel} = motionGroup();
  const box = receiver.box;
  const scale = Math.min(.45, box.width * .76 / source.width, box.height * .8 / source.height);
  const approach = {
    left: box.left + box.width * .48,
    top: box.top - source.height * scale * .45,
    width: source.width * scale,
    height: source.height * scale,
  };
  catalog.append(copy);

  try {
    const abovePack = moveBetween(source, approach, -8);
    await Promise.all([
      receiver.opened,
      play(copy, {transform:['scale(.94)', abovePack]}, 550),
    ]);
    const pocket = $('packInsert').getBoundingClientRect();
    const fit = Math.min(pocket.width * .82 / source.width, pocket.height * .87 / source.height);
    const inside = moveBetween(source, {
      left: pocket.left + (pocket.width - source.width * fit) / 2,
      top: pocket.top + (pocket.height - source.height * fit) / 2,
      width: source.width * fit,
      height: source.height * fit,
    });
    await play(copy, [
      {transform: abovePack, opacity: 1},
      {transform: inside, opacity: 1, offset: .77},
      {transform: inside, opacity: 0},
    ], 300);
  } finally {
    cancel();
    copy.remove();
    receiver.pending--;
    if (receiver.pending === 0) {
      receiver.closing = closeReceivingPack(receiver);
      await receiver.closing;
    }
  }
}

$('productGrid').addEventListener('tester:product-added', event => {
  if (!document.body.classList.contains('is-catalog')) return;
  if (!reduced.matches && pack.animate) $('toast').classList.remove('show');
  const fly = () => flyProductCard(event.detail).catch(error => console.warn('The product animation was interrupted.', error));
  const dialog = $('perfumeDialog');
  if (dialog.open) {
    dialog.addEventListener('close', fly, {once:true});
    $('closePerfume').click();
  } else {
    fly();
  }
});

const reviewDialog = $('packReviewDialog');
const reviewContents = $('packReviewContents');
const reviewCards = $('packReviewCards');
const reviewBack = $('closePackReview');
const reviewDoor = 'rotateY(-110deg)';
const packHome = pack.parentNode;
const packNext = pack.nextSibling;
const reviewList = $('selectedList');
const reviewListHome = reviewList.parentNode;
const reviewListNext = reviewList.nextSibling;

function layoutPackReview(review) {
  const viewportWidth = reviewDialog.clientWidth;
  const viewportHeight = reviewDialog.clientHeight;
  const compactLandscape = viewportHeight <= 500 && viewportWidth > viewportHeight;
  const ratio = compactLandscape ? 1.12 : 550 / 780;
  const width = Math.min(viewportWidth - 24, (viewportHeight - 28) * ratio);
  const height = width / ratio;
  const box = {
    left: (viewportWidth - width) / 2,
    top: (viewportHeight - height) / 2,
    width,
    height,
  };
  position(box);
  review.box = box;
  if (review.status === 'open') {
    const tray = pack.querySelector('.pack-tray-rim').getBoundingClientRect();
    const padding = Math.max(10, Math.min(22, width * .052));
    const trayHeight = tray.height - 2 * padding;
    Object.assign(reviewContents.style, {
      top: `${tray.top + padding}px`,
      left: `${tray.left + padding}px`,
      width: `${tray.width - 2 * padding}px`,
      height: `${trayHeight}px`,
    });
    reviewContents.style.setProperty('--review-tray-height', `${trayHeight}px`);
  }
}

function restorePackReview(review) {
  if (packReview !== review) return;
  packReview = null;
  review.motion.cancel();
  reviewContents.hidden = true;
  reviewDialog.classList.remove('is-open');
  reviewListHome.insertBefore(reviewList, reviewListNext);
  packHome.insertBefore(pack, packNext);
  pack.classList.remove('reviewing');
  pack.inert = false;
  reviewDialog.close();
  phase = 'ready';
  align();
  window.scrollTo({left: review.scrollX, top: review.scrollY, behavior:'instant'});
  review.opener.focus({preventScroll:true});
}

async function openPackReview(opener) {
  if (packReview || (production && !['pending', 'uncertain'].includes(selectionState))) return;
  const review = {opener, motion: motionGroup(), status:'waiting', scrollX: window.scrollX, scrollY: window.scrollY};
  packReview = review;

  try {
    while (receivingPack) await receivingPack.settled;
    if (packReview !== review) return;
    const dock = dockSlot.getBoundingClientRect();
    review.scrollX = window.scrollX;
    review.scrollY = window.scrollY;
    review.status = 'opening';
    reviewDialog.showModal();
    phase = 'reviewing';
    pack.classList.add('reviewing');
    pack.inert = true;
    reviewDialog.append(pack);
    reviewCards.append(reviewList);
    layoutPackReview(review);

    if (!reduced.matches && pack.animate) {
      await Promise.all([
        review.motion.play(pack, {transform:[moveBetween(review.box, dock), 'none']}, 430),
        review.motion.play(model, {transform:[front, rear]}, 430),
      ]);
      await review.motion.play($('packDoor'), {transform:[front, reviewDoor]}, 300);
    }

    if (packReview !== review) return;
    reviewDialog.classList.add('is-open');
    review.motion.cancel();
    review.status = 'open';
    layoutPackReview(review);
    reviewContents.hidden = false;
    reviewCards.scrollTop = 0;
    reviewBack.focus({preventScroll:true});
  } catch (error) {
    if (packReview !== review) return;
    restorePackReview(review);
    console.warn('The pack review could not open.', error);
  }
}

async function closePackReview() {
  const review = packReview;
  if (!review || !reviewDialog.open || review.status === 'closing' || (production && submitBusy)) return;
  const animate = review.status === 'open' && !reduced.matches && pack.animate;
  review.status = 'closing';
  reviewContents.hidden = true;
  try {
    if (animate) {
      await review.motion.play($('packDoor'), {transform:[reviewDoor, front]}, 240);
      const dock = dockSlot.getBoundingClientRect();
      await Promise.all([
        review.motion.play(model, {transform:[rear, front]}, 350),
        review.motion.play(pack, {transform:['none', moveBetween(review.box, dock)]}, 350),
      ]);
    }
  } catch (error) {
    console.warn('The pack review closing animation was interrupted.', error);
  } finally {
    restorePackReview(review);
  }
}

$('openDrawer').addEventListener('click', event => {
  if (!document.body.classList.contains('is-catalog')) return;
  event.stopImmediatePropagation();
  openPackReview(event.currentTarget);
}, true);
pack.addEventListener('click', () => {
  if (phase === 'intro') start();
  else if (document.body.classList.contains('is-catalog')) openPackReview(pack);
});
reviewBack.addEventListener('click', closePackReview);
reviewDialog.addEventListener('cancel', event => {
  event.preventDefault();
  closePackReview();
});
reviewDialog.addEventListener('close', () => {
  if (packReview && !reviewDialog.open) restorePackReview(packReview);
});
reviewDialog.addEventListener('click', event => {
  if (event.target === reviewDialog) closePackReview();
});
reviewCards.addEventListener('click', event => {
  if (event.target.closest('[data-remove]') && !reviewCards.contains(document.activeElement)) {
    (reviewCards.querySelector('[data-remove]') || reviewCards).focus({preventScroll:true});
  }
});

{
  const byId = $;
  const fa = n => Number(n).toLocaleString('fa-IR', {useGrouping:false});
  let questions = JSON.parse(byId('previewQuestions').textContent);
  const answers = new Map();
  let step = 0;
  let matchResult = null;
  const panel = byId('questionPanel');
  const questionStack = byId('questionStack');
  const stageTitle = byId('stageTitle');
  const stageHeading = stageTitle.parentElement;
  const selectionIntro = byId('selectionIntro');
  const continueButton = byId('continueToCatalog');
  const catalog = byId('previewCatalog');
  const progress = byId('questionProgress');
  let capacity = Number(document.querySelector('meta[name="tester-selection-count"]').content);
  const selectionProgress = byId('progressTrack');
  const drawerButton = byId('openDrawer');
  const remainingLabel = byId('mobileRemaining');
  const reviewSubmit = byId('submitPackReview');
  const reviewStatus = byId('packReviewStatus');
  const matchingPanel = byId('matchingPanel');
  const matchingStatus = byId('matchingStatus');
  const retryMatcher = byId('retryMatcher');
  let reviewConfirmed = false;
  let uiStage = null;
  let transitioning = false;
  let renderedRevision;

  function syncSelectionControls() {
    const complete = Number(selectionProgress.getAttribute('aria-valuenow')) === capacity;
    drawerButton.textContent = complete ? 'مشاهده و ثبت' : 'مشاهده انتخاب‌ها';
    drawerButton.classList.toggle('is-complete', complete);
    remainingLabel.hidden = complete;
    if (complete) remainingLabel.textContent = '';
    if (!complete) reviewConfirmed = false;
    reviewSubmit.disabled = !complete || (production
      ? submitBusy || flowBusy || contextBusy || !['pending', 'uncertain'].includes(selectionState)
        || questionnaireSelection?.flow_stage !== 'confirmation'
      : reviewConfirmed);
    if (production) {
      reviewSubmit.textContent = submitBusy ? 'در حال ثبت…' : selectionState === 'uncertain' ? 'بررسی و ثبت دوباره' : 'ثبت انتخاب‌ها';
      reviewBack.disabled = submitBusy;
    } else {
      reviewStatus.textContent = reviewConfirmed ? 'انتخاب‌ها در این پیش‌نمایش تأیید شد.' : '';
    }
  }
  new MutationObserver(syncSelectionControls).observe(selectionProgress, {attributes:true, attributeFilter:['aria-valuenow']});
  syncSelectionControls();
  reviewSubmit.addEventListener('click', () => {
    if (!reviewDialog.open || reviewSubmit.disabled) return;
    if (production) {
      void submitSelection();
      return;
    }
    reviewConfirmed = true;
    syncSelectionControls();
    reviewBack.focus({preventScroll:true});
  });

  function showCatalog() {
    if (production && !['pending', 'uncertain'].includes(selectionState)) return;
    uiStage = 'catalog';
    selectionIntro.hidden = true;
    stageTitle.textContent = 'انتخاب رایحه‌های تو';
    byId('previewStageLabel').textContent = 'مرحله ۲ از ۲';
    stageHeading.hidden = false;
    byId('previewOrderCountLabel').textContent = 'تعداد تستر قابل انتخاب';
    byId('totalCount').textContent = fa(capacity);
    catalog.hidden = false;
    byId('previewSelectionCount').hidden = false;
    byId('previewSelectionDetails').hidden = false;
    document.body.classList.add('is-catalog');
    pack.disabled = false;
    pack.removeAttribute('tabindex');
    pack.removeAttribute('aria-hidden');
    pack.setAttribute('aria-label', 'مشاهده انتخاب‌ها');
    pack.setAttribute('aria-haspopup', 'dialog');
    pack.setAttribute('aria-controls', 'packReviewDialog');
    if (production && catalogState !== 'ready') void loadCatalog();
    align();
    stageTitle.focus({preventScroll:true});
    const heading = stageTitle.getBoundingClientRect();
    if (heading.top < 0 || heading.bottom > dockSlot.getBoundingClientRect().top) {
      stageTitle.scrollIntoView({block:'start', behavior:'instant'});
    }
  }

  continueButton.addEventListener('click', async () => {
    if (selectionIntro.hidden || continueButton.disabled) return;
    continueButton.disabled = true;
    const animate = !reduced.matches && selectionIntro.animate;
    const {play, cancel} = motionGroup();

    try {
      if (animate) {
        await play(selectionIntro, {opacity:[1, 0], transform:['none', 'translateY(-12px) scale(.985)']}, 210);
      }
      showCatalog();
      if (animate) {
        await Promise.all([
          play(stageHeading, {opacity:[0, 1], transform:['translateY(8px)', 'none']}, 310),
          play(byId('collection'), {opacity:[0, 1], transform:['translateY(22px)', 'none']}, 470),
        ]);
      }
    } catch (error) {
      if (catalog.hidden) showCatalog();
      console.warn('The catalog transition was interrupted.', error);
    } finally {
      cancel();
    }
  });

  function showDockedWorkspace() {
    intro.hidden = true;
    intro.inert = true;
    workspace.hidden = false;
    workspace.classList.add('visible');
    byId('previewDock').hidden = false;
    bar.classList.add('visible');
    document.body.classList.add('started');
    if (phase === 'intro') finish();
  }

  function showMatching(message) {
    questionStack.hidden = true;
    stageHeading.hidden = true;
    matchingPanel.hidden = false;
    matchingPanel.setAttribute('aria-busy', String(flowBusy));
    retryMatcher.disabled = flowBusy || contextBusy;
    retryMatcher.hidden = flowBusy;
    matchingStatus.textContent = message;
  }

  function syncProduction() {
    const active = ['pending', 'submitting', 'uncertain'].includes(selectionState);
    if (!active || !questionnaireSelection) {
      syncSelectionControls();
      if (packReview) restorePackReview(packReview);
      intro.hidden = workspace.hidden = matchingPanel.hidden = catalog.hidden = pack.hidden = true;
      byId('previewDock').hidden = true;
      if (selectionState === 'submitted') byId('submittedTitle').focus({preventScroll:true});
      return;
    }
    pack.hidden = false;
    capacity = questionnaireSelection.customer_count;
    byId('previewSelectionCount').querySelector('[data-tester-count]').textContent = fa(capacity);
    syncSelectionControls();
    const stage = questionnaireSelection.flow_stage;
    if (transitioning) return;
    if (uiStage === 'handoff') {
      showDockedWorkspace();
      return;
    }
    if (['questionnaire', 'matching'].includes(stage)) {
      questions = questionnaireSelection.questions;
      const saved = questionnaireSelection.questionnaire.answers;
      if (renderedRevision !== questionnaireSelection.flow_revision) {
        answers.clear();
        for (const [id, entry] of Object.entries(saved)) answers.set(Number(id), entry.value);
        if (renderedRevision === undefined) {
          const firstUnanswered = questions.findIndex(question => !answers.has(question.question_id));
          step = firstUnanswered < 0 ? questions.length - 1 : firstUnanswered;
        }
        renderedRevision = questionnaireSelection.flow_revision;
        showQuestion();
      }
    }
    if (stage === 'questionnaire') {
      questionStack.hidden = false;
      questionStack.inert = flowBusy || contextBusy;
      stageHeading.hidden = false;
      byId('totalCount').textContent = fa(capacity + questionnaireSelection.matcher_count);
      if (!answers.size && phase === 'intro') {
        intro.hidden = false;
        intro.inert = false;
        document.body.classList.remove('started');
        startButton.disabled = pack.disabled = contextBusy;
        align();
      } else if (phase !== 'moving') {
        showDockedWorkspace();
      }
      uiStage = 'questionnaire';
    } else if (stage === 'matching') {
      showDockedWorkspace();
      if (uiStage !== 'matching' || matchingPanel.hidden) {
        showMatching('رایحه‌های پیشنهادی آماده نشده‌اند. برای ادامه دوباره تلاش کن.');
      } else {
        retryMatcher.disabled = contextBusy || flowBusy;
      }
      uiStage = 'matching';
    } else if (['customer_selection', 'confirmation'].includes(stage)) {
      showDockedWorkspace();
      questionStack.hidden = matchingPanel.hidden = true;
      byId('previewQuizHint').hidden = true;
      if (uiStage !== 'catalog' || catalog.hidden) showCatalog();
    }
  }

  async function handoff() {
    try {
      await packQuestionPaper(questionStack.querySelector('.question-paper'));
    } catch (error) {
      console.warn('The pack animation was interrupted.', error);
    }
    if (production && selectionState !== 'pending') return;
    uiStage = 'handoff';
    questionStack.hidden = true;
    questionStack.removeAttribute('aria-busy');
    stageHeading.hidden = true;
    byId('previewQuizHint').hidden = true;
    selectionIntro.hidden = false;
    align();
    byId('selectionIntroTitle').focus({preventScroll:true});
    selectionIntro.scrollIntoView({block:'nearest'});
  }

  function questionError(message) {
    let notice = panel.querySelector('.pack-match-error');
    if (!notice) {
      notice = element('p', 'pack-match-error');
      notice.setAttribute('role', 'alert');
      panel.append(notice);
    }
    notice.textContent = message;
  }

  async function persistAnswer(question, value) {
    if (flowBusy || contextBusy || selectionState !== 'pending') return;
    flowBusy = true;
    questionStack.inert = true;
    questionStack.setAttribute('aria-busy', 'true');
    try {
      applySelectionContext(await selectionApi('questionnaire/answer', {
        revision: questionnaireSelection.flow_revision, question_id: question.question_id, value,
      }));
    } catch (error) {
      await recoverFlowContext();
      if (uiStage === 'questionnaire' && selectionState === 'pending') {
        showQuestion();
        questionError(error.status ? error.message : 'پاسخ ذخیره نشد. دوباره گزینه را انتخاب کن.');
      }
    } finally {
      flowBusy = false;
      questionStack.removeAttribute('aria-busy');
      syncProduction();
      if (uiStage === 'questionnaire' && selectionState === 'pending') {
        (panel.querySelector('input:checked') || panel.querySelector('input'))?.focus({preventScroll:true});
      }
    }
  }

  async function completeProduction(retrying) {
    if (flowBusy || contextBusy || selectionState !== 'pending') return;
    flowBusy = transitioning = true;
    questionStack.inert = true;
    questionStack.setAttribute('aria-busy', 'true');
    showMatching('در حال بررسی سلیقهٔ تو و انتخاب رایحه‌ها…');
    byId('matchingTitle').focus({preventScroll:true});
    let failure;
    try {
      const action = retrying ? 'match' : 'questionnaire/complete';
      applySelectionContext(await selectionApi(action, {revision: questionnaireSelection.flow_revision}));
    } catch (error) {
      failure = error;
      await recoverFlowContext();
    } finally {
      flowBusy = false;
      matchingPanel.hidden = true;
      questionStack.removeAttribute('aria-busy');
    }
    const stage = questionnaireSelection?.flow_stage;
    try {
      if (selectionState === 'pending' && ['customer_selection', 'confirmation'].includes(stage)) {
        byId('selectionIntroTitle').textContent = `حالا وقتشه ${fa(capacity)} تا از عطرهای پکت رو خودت انتخاب کنی`;
        continueButton.firstChild.textContent = 'ادامه ';
        questionStack.hidden = false;
        await handoff();
      }
    } finally {
      transitioning = false;
    }
    if (uiStage === 'handoff' && selectionState === 'pending') {
      syncSelectionControls();
      return;
    }
    syncProduction();
    if (stage === 'matching' && selectionState === 'pending') {
      showMatching(failure?.status ? failure.message : 'آماده‌سازی پک کامل نشد. دوباره تلاش کن.');
      retryMatcher.focus({preventScroll:true});
    } else if (stage === 'questionnaire' && selectionState === 'pending' && failure) {
      questionError(failure.status ? failure.message : 'ثبت پاسخ‌ها کامل نشد. دوباره تلاش کن.');
      panel.querySelector('.preview-next')?.focus({preventScroll:true});
    }
  }

  function element(tag, className, text) {
    const node = document.createElement(tag); if(className)node.className=className; if(text!==undefined)node.textContent=text; return node;
  }
  function showMatch(result) {
    matchResult = result;
    const target = byId('packMatchResult');
    const heading = element('h3', '', `${result.pack_id} — ${result.olfactory_group_fa}`);
    const detail = element('p', 'pack-match-note', result.fallback
      ? 'شناخت کافی برای تطبیق دقیق به دست نیامد؛ یک پک از جامعه انتخابی تو پیشنهاد شد.'
      : 'این ده رایحه برای تجربه و کشف سلیقه تو پیشنهاد شده‌اند.');
    const list = element('ol', 'pack-match-list');
    for (const perfume of result.perfumes) {
      list.append(element('li', '', perfume.name_fa || perfume.name));
    }
    target.replaceChildren(heading, detail, list);
  }

  byId('downloadMatch').addEventListener('click', () => {
    if (!matchResult) return;
    const blob = new Blob([JSON.stringify(matchResult, null, 2)], {type:'application/json'});
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = url; anchor.download = `tester-match-${matchResult.pack_id}.json`;
    anchor.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });

  function showQuestion(focus=false) {
    const question = questions[step];
    byId('questionCounter').textContent = `سؤال ${fa(step+1)} از ${fa(questions.length)}`;
    progress.setAttribute('aria-valuenow',String(answers.size));
    [...progress.children].forEach((mark,i)=>{
      mark.classList.toggle('is-current',i===step);
      mark.classList.toggle('is-answered',answers.has(questions[i]?.question_id));
    });
    const title = element('h3','preview-question',question.question); title.id='previewQuestionTitle';title.tabIndex=-1;
    const options = element('fieldset','preview-options');
    options.classList.toggle('is-long',question.options.some(option=>option.label.length>24)); options.setAttribute('aria-labelledby',title.id);
    const actions = element('div','preview-question-actions');
    const back = element('button','preview-back','سؤال قبلی'); back.type='button';back.disabled=step===0;
    const next = element('button','preview-next',step===questions.length-1?'ثبت پاسخ‌ها':'سؤال بعدی'); next.type='button';next.disabled=!answers.has(question.question_id);
    for (const option of question.options) {
      const label = element('label','preview-option');
      const input = document.createElement('input'); input.type='radio';input.name='preview-answer';input.value=option.value;input.checked=answers.get(question.question_id)===option.value;
      input.addEventListener('change', () => {
        if (!input.checked) return;
        if (production) {
          void persistAnswer(question, option.value);
        } else {
          answers.set(question.question_id, option.value);
          next.disabled = false;
          progress.setAttribute('aria-valuenow', String(answers.size));
          progress.children[step].classList.add('is-answered');
        }
      });
      label.append(input,element('span','',option.label));options.append(label);
    }
    back.addEventListener('click',()=>{if(step>0){step--;showQuestion(true);}});
    next.addEventListener('click',async()=>{
      if(questionStack.inert || !answers.has(question.question_id))return;
      if(step<questions.length-1){step++;showQuestion(true);return;}
      if(answers.size!==questions.length)return;
      if (production) {
        await completeProduction(false);
        return;
      }
      questionStack.inert=true;
      questionStack.setAttribute('aria-busy','true');
      next.textContent = 'در حال بررسی…';
      try {
        const response = await fetch('/api/tester/preview/match', {
          method:'POST', headers:{'Content-Type':'application/json'},
          body:JSON.stringify({question_ids:questions.map(q=>q.question_id), answers:Object.fromEntries(answers)})
        });
        if (!response.ok) throw new Error('Match request failed');
        const result = await response.json();
        if (!result.pack_id || !Array.isArray(result.perfumes) || result.perfumes.length !== 10)
          throw new Error('Invalid match result');
        showMatch(result);
      } catch (error) {
        questionStack.inert=false;
        questionStack.removeAttribute('aria-busy');
        next.textContent='تلاش دوباره';
        questionError('دریافت نتیجه ممکن نشد. پاسخ‌های تو حفظ شده‌اند؛ دوباره تلاش کن.');
        next.focus();
        return;
      }
      await handoff();
    });
    actions.append(back,next);panel.replaceChildren(title,options,actions);
    if(focus){title.focus({preventScroll:true});title.scrollIntoView({block:'nearest'});}
  }
  if (production) {
    retryMatcher.addEventListener('click', () => completeProduction(true));
    document.addEventListener('tester:selection-state', syncProduction);
    syncProduction();
  } else {
    showQuestion();
  }
}
})();
