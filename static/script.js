const fileInput = document.getElementById('file-input');
const dropzone = document.getElementById('dropzone');
const dropzoneEmpty = document.getElementById('dropzone-empty');
const previewImg = document.getElementById('preview-img');
const submitBtn = document.getElementById('submit-btn');
const form = document.getElementById('upload-form');
const statusEl = document.getElementById('status');
const resultsEl = document.getElementById('results');
const attrsList = document.getElementById('attrs-list');
const searchPhraseEl = document.getElementById('search-phrase');
const resultsGrid = document.getElementById('results-grid');
const otherGarments = document.getElementById('other-garments');
const refineNote = document.getElementById('refine-note');
const resultsEmpty = document.getElementById('results-empty');

let selectedFile = null;

const regionSelect = document.getElementById('region-select');
const currencySymbol = document.getElementById('currency-symbol');
let regions = {};

// Default the shopping region to the browser's locale (e.g. en-GB -> uk),
// so people outside the US don't get only US retailers.
function guessRegion() {
  const langs = navigator.languages || [navigator.language || ''];
  for (const lang of langs) {
    let cc = (lang.split('-')[1] || '').toLowerCase();
    if (cc === 'gb') cc = 'uk';
    if (regions[cc]) return cc;
  }
  return 'us';
}

async function loadRegions() {
  try {
    const res = await fetch('/regions');
    regions = await res.json();
  } catch (err) {
    regions = { us: { name: 'United States', currency: '$' } };
  }
  regionSelect.innerHTML = '';
  Object.entries(regions)
    .sort((a, b) => a[1].name.localeCompare(b[1].name))
    .forEach(([code, r]) => {
    const opt = document.createElement('option');
    opt.value = code;
    opt.textContent = r.name;
    regionSelect.appendChild(opt);
  });
  regionSelect.value = localStorage.getItem('ff-region') || guessRegion();
  updateCurrency();
}

function updateCurrency() {
  const r = regions[regionSelect.value];
  currencySymbol.textContent = r ? r.currency : '$';
}

regionSelect.addEventListener('change', () => {
  localStorage.setItem('ff-region', regionSelect.value);
  updateCurrency();
});

loadRegions();

fetch('/catalog/stats')
  .then((r) => r.json())
  .then((s) => {
    if (!s.products) return;
    const el = document.getElementById('catalog-line');
    el.textContent = `Also searching ${s.products.toLocaleString()} products crawled from ${s.stores} independent stores worldwide.`;
    el.hidden = false;
  })
  .catch(() => {});

// Shrink the photo before upload: a 1024px JPEG is plenty for the vision
// model and uploads/processes far faster than a multi-MB original.
const MAX_DIM = 1024;
function downscale(file) {
  return new Promise((resolve) => {
    const img = new Image();
    const url = URL.createObjectURL(file);
    img.onload = () => {
      URL.revokeObjectURL(url);
      const scale = Math.min(1, MAX_DIM / Math.max(img.width, img.height));
      const canvas = document.createElement('canvas');
      canvas.width = Math.round(img.width * scale);
      canvas.height = Math.round(img.height * scale);
      const ctx = canvas.getContext('2d');
      ctx.fillStyle = '#fff'; // PNG transparency -> white, not black
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
      canvas.toBlob(
        (blob) => resolve(blob && blob.size < file.size ? blob : file),
        'image/jpeg',
        0.85
      );
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      resolve(file);
    };
    img.src = url;
  });
}

const ATTR_LABELS = {
  category: 'Category',
  subcategory: 'Subcategory',
  color: 'Color',
  pattern: 'Pattern',
  material_appearance: 'Material',
  fit: 'Fit',
  length: 'Length',
  sleeve: 'Sleeve',
  neckline: 'Neckline',
  closure: 'Closure',
  hardware: 'Hardware',
};

function setPreview(file) {
  const reader = new FileReader();
  reader.onload = (e) => {
    previewImg.src = e.target.result;
    previewImg.hidden = false;
    dropzoneEmpty.hidden = true;
  };
  reader.readAsDataURL(file);
}

fileInput.addEventListener('change', () => {
  const file = fileInput.files[0];
  if (!file) return;
  selectedFile = file;
  setPreview(file);
  submitBtn.disabled = false;
});

['dragover', 'dragenter'].forEach((evt) =>
  dropzone.addEventListener(evt, (e) => {
    e.preventDefault();
    dropzone.style.borderColor = 'var(--thread)';
  })
);

['dragleave', 'drop'].forEach((evt) =>
  dropzone.addEventListener(evt, (e) => {
    e.preventDefault();
  })
);

dropzone.addEventListener('drop', (e) => {
  const file = e.dataTransfer.files[0];
  if (!file) return;
  selectedFile = file;
  fileInput.files = e.dataTransfer.files;
  setPreview(file);
  submitBtn.disabled = false;
});

function showStatus(message, isError = false) {
  statusEl.hidden = false;
  statusEl.textContent = message;
  statusEl.classList.toggle('is-error', isError);
}

function hideStatus() {
  statusEl.hidden = true;
}

function renderAttributes(attrs) {
  attrsList.innerHTML = '';
  Object.entries(ATTR_LABELS).forEach(([key, label]) => {
    let value = attrs[key];
    if (Array.isArray(value)) value = value.join(', ');
    if (!value) return;
    const dt = document.createElement('dt');
    dt.textContent = label;
    const dd = document.createElement('dd');
    dd.textContent = value;
    const pair = document.createElement('div'); // keeps a label above its own value
    pair.append(dt, dd);
    attrsList.appendChild(pair);
  });
}

// When the photo shows several items, offer to search for one of the others.
function renderOtherGarments(names) {
  names = Array.isArray(names) ? names.filter((n) => typeof n === 'string' && n.trim()) : [];
  otherGarments.replaceChildren();
  otherGarments.hidden = names.length === 0;
  if (!names.length) return;
  otherGarments.append('Not the right item? Search for:');
  names.slice(0, 5).forEach((name) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'garment-btn';
    btn.textContent = name;
    btn.disabled = true; // until this search has finished
    btn.addEventListener('click', () => runSearch(searchedFile, name));
    otherGarments.appendChild(btn);
  });
}

function renderMeta(phrase, region, elapsed) {
  const bits = [`Searched as: "${phrase || ''}"`];
  if (region) bits.push(`in ${region}`);
  if (elapsed != null) bits.push(`${elapsed}s`);
  searchPhraseEl.textContent = bits.join(' · ');
}

let currentResults = [];
let resultsFinal = true; // false while the visual check is still running
let sortMode = 'relevance';
const WARN_REASONS = ['different kind of item', 'different color', 'says ', "kids' sizing", 'costume', 'over budget', 'price not listed', 'pre-owned', 'store in '];

document.querySelectorAll('.sort-btn').forEach((btn) =>
  btn.addEventListener('click', () => {
    sortMode = btn.dataset.sort;
    document.querySelectorAll('.sort-btn').forEach((b) => b.classList.toggle('is-active', b === btn));
    renderResults(currentResults);
  })
);

function priceValue(p) {
  if (p == null) return null;
  const m = String(p).replace(/,/g, '').match(/\d+(\.\d+)?/);
  return m ? parseFloat(m[0]) : null;
}

function sortedResults(items) {
  if (sortMode !== 'price') return items; // server already ranked by relevance
  return [...items].sort((a, b) => {
    const pa = priceValue(a.price), pb = priceValue(b.price);
    if (pa == null) return 1;
    if (pb == null) return -1;
    return pa - pb;
  });
}

function badgeClass(label) {
  if (label === 'Likely exact match') return 'is-exact';
  if (label === 'Strong match') return 'is-strong';
  return '';
}

function fillCard(card, item, isTop) {
  card.classList.toggle('is-top', isTop);
  card.querySelector('.match-badge')?.remove();
  card.querySelector('.result-card__reasons')?.remove();

  // Match labels wait for the visual check, so none is shown and then withdrawn.
  if (item.match_label && resultsFinal) {
    const badge = document.createElement('span');
    badge.className = `match-badge ${badgeClass(item.match_label)}`;
    badge.textContent = item.match_label;
    if (item.score != null) {
      const s = document.createElement('span');
      s.className = 'match-badge__score';
      s.textContent = item.score;
      badge.appendChild(s);
    }
    card.prepend(badge);
  }

  if (item.reasons && item.reasons.length) {
    const ul = document.createElement('ul');
    ul.className = 'result-card__reasons';
    item.reasons.forEach((reason) => {
      const li = document.createElement('li');
      li.textContent = reason;
      if (WARN_REASONS.some((w) => reason.startsWith(w))) li.classList.add('is-warn');
      ul.appendChild(li);
    });
    card.querySelector('.result-card__body').appendChild(ul);
  }
}

function createCard(item) {
  const card = document.createElement('a');
  card.className = 'result-card';
  card.href = item.link || '#';
  card.target = '_blank';
  card.rel = 'noopener noreferrer';

  if (item.thumbnail) {
    const img = document.createElement('img');
    img.className = 'result-card__img';
    img.src = item.thumbnail;
    img.alt = item.title || '';
    card.appendChild(img);
  }

  const body = document.createElement('div');
  body.className = 'result-card__body';

  const source = document.createElement('p');
  source.className = 'result-card__source';
  source.textContent = item.source || 'Unknown source';
  body.appendChild(source);

  const title = document.createElement('p');
  title.className = 'result-card__title';
  title.textContent = item.title || 'Untitled listing';
  body.appendChild(title);

  if (item.price) {
    const price = document.createElement('p');
    price.className = 'result-card__price';
    price.textContent = item.price;
    body.appendChild(price);
  }

  card.appendChild(body);
  return card;
}

let cards = new Map(); // listing -> its card, so a re-sort moves cards instead of reloading them
const cardKey = (item) => item.link || `${item.source}|${item.title}|${item.price}`;

function renderResults(items) {
  currentResults = items || [];
  items = sortedResults(currentResults);
  resultsEmpty.hidden = !(resultsFinal && items.length === 0);

  const before = new Map();
  cards.forEach((card) => before.set(card, card.getBoundingClientRect()));
  const focused = document.activeElement;
  const scrollY = window.scrollY;

  const next = new Map();
  items.forEach((item, idx) => {
    const key = cardKey(item);
    const card = cards.get(key) || createCard(item);
    fillCard(card, item, idx === 0 && sortMode === 'relevance' && resultsFinal);
    next.set(key, card);
  });
  cards = next;
  resultsGrid.replaceChildren(...next.values());

  if (focused && focused.isConnected && focused !== document.activeElement) {
    focused.focus({ preventScroll: true });
  }
  if (window.scrollY !== scrollY) window.scrollTo({ top: scrollY, behavior: 'instant' });

  // Slide cards from where they were to where they are now.
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  next.forEach((card) => {
    const from = before.get(card);
    if (!from) return;
    const to = card.getBoundingClientRect();
    const dx = from.left - to.left, dy = from.top - to.top;
    if (!dx && !dy) return;
    card.animate(
      [{ transform: `translate(${dx}px, ${dy}px)` }, { transform: 'none' }],
      { duration: 500, easing: 'ease-in-out' }
    );
  });
}

// The server sends one JSON object per line as each stage finishes.
async function* readLines(res) {
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  while (true) {
    const { value, done } = await reader.read();
    buffer += done ? decoder.decode() : decoder.decode(value, { stream: true });
    const lines = buffer.split('\n');
    buffer = lines.pop();
    for (const line of lines) if (line.trim()) yield JSON.parse(line);
    if (done) return;
  }
}

function showRefineNote(message) {
  refineNote.hidden = !message;
  refineNote.textContent = message || '';
}

let searchedFile = null; // the photo the results on the page belong to

form.addEventListener('submit', (e) => {
  e.preventDefault();
  if (selectedFile) runSearch(selectedFile);
});

async function runSearch(file, garment = null) {
  searchedFile = file;
  submitBtn.disabled = true;
  resultsEl.hidden = true;
  if (garment) window.scrollTo({ top: 0, behavior: 'smooth' });
  showRefineNote('');
  cards = new Map();
  showStatus('Reading the tag…');

  const upload = await downscale(file);
  const formData = new FormData();
  formData.append('image', upload, upload === file ? file.name : 'photo.jpg');
  formData.append('region', regionSelect.value);
  const budget = document.getElementById('budget-input').value;
  if (budget) formData.append('budget', budget);

  if (garment) formData.append('garment', garment);

  let attrs = null, region = null, shown = false, finished = false;
  try {
    const res = await fetch('/analyze', { method: 'POST', body: formData });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      showStatus(data.error || 'Something went wrong.', true);
      return;
    }

    for await (const data of readLines(res)) {
      if (data.error) throw new Error(data.error);

      if (data.attributes) {
        attrs = data.attributes;
        region = data.region;
        renderAttributes(attrs);
        renderOtherGarments(attrs.other_garments);
        renderMeta(attrs.search_phrase, region);
        showStatus('Searching stores…');
        continue;
      }

      finished = data.final;
      if (!finished && data.results.length === 0) continue;
      resultsFinal = finished;
      renderMeta(attrs.search_phrase, region, finished ? data.elapsed_s : null);
      renderResults(data.results);
      showRefineNote(finished ? '' : 'Early results. Comparing them with your photo, so the order may change…');
      if (data.search_error) showStatus(`Heads up: ${data.search_error}.`, true);
      else hideStatus();

      if (!shown) {
        shown = true;
        resultsEl.hidden = false;
        resultsEl.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
    }
    if (!finished) throw new Error('The connection closed before the search finished.');
  } catch (err) {
    if (shown) {
      // Keep what is already on the page; only the better ordering is missing.
      showRefineNote("Couldn't finish comparing these with your photo, so they're in rough order.");
    } else {
      showStatus(attrs ? err.message : 'Could not reach the server. Is app.py running?', true);
    }
  } finally {
    submitBtn.disabled = false;
    otherGarments.querySelectorAll('button').forEach((b) => { b.disabled = false; });
  }
}
