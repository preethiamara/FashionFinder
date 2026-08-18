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
const resultsEmpty = document.getElementById('results-empty');

let selectedFile = null;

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
    attrsList.appendChild(dt);
    attrsList.appendChild(dd);
  });
  searchPhraseEl.textContent = `Searched as: "${attrs.search_phrase || ''}"`;
}

function renderResults(items) {
  resultsGrid.innerHTML = '';
  if (!items || items.length === 0) {
    resultsEmpty.hidden = false;
    return;
  }
  resultsEmpty.hidden = true;
  items.forEach((item) => {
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
    resultsGrid.appendChild(card);
  });
}

form.addEventListener('submit', async (e) => {
  e.preventDefault();
  if (!selectedFile) return;

  submitBtn.disabled = true;
  resultsEl.hidden = true;
  showStatus('Reading the tag…');

  const formData = new FormData();
  formData.append('image', selectedFile);
  const budget = document.getElementById('budget-input').value;
  if (budget) formData.append('budget', budget);

  try {
    const res = await fetch('/analyze', { method: 'POST', body: formData });
    const data = await res.json();

    if (!res.ok) {
      showStatus(data.error || 'Something went wrong.', true);
      submitBtn.disabled = false;
      return;
    }

    hideStatus();
    renderAttributes(data.attributes);
    renderResults(data.results);
    resultsEl.hidden = false;
    resultsEl.scrollIntoView({ behavior: 'smooth', block: 'start' });

    if (data.search_error) {
      showStatus(`Shopping search had an issue: ${data.search_error}`, true);
    }
  } catch (err) {
    showStatus('Could not reach the server. Is app.py running?', true);
  } finally {
    submitBtn.disabled = false;
  }
});
