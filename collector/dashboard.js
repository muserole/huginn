// Local filtering only. Captured text stays in escaped HTML, never in script source.
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const all = (css, scope = document) => [...scope.querySelectorAll(css)];
  const panels = all('main section');
  const nav = all('nav [data-view]');
  const topics = all('[data-category]');
  const pageTime = Date.parse(document.querySelector('header time').dateTime);
  const entries = new Map(panels.map(panel => {
    const kinds = new Set(all('[data-filter]', panel).map(b => b.dataset.filter));
    const rows = all('.row', panel).map(node => {
      const data = node.dataset;
      const kind = kinds.has(data.kind) ? data.kind : 'other';
      const time = node.querySelector('time');
      const haystack = [data.org, data.topic, node.textContent].join(' ').normalize('NFKC').toLowerCase();
      return {node, kind, topic:data.topic, org:data.org,
              at:time ? Date.parse(time.dateTime) : 0, haystack};
    });
    return [panel.id, rows];
  }));
  let view = 'updates', topic = '', filter = '', page = 1;
  const storageKey = 'webgrab:' + location.pathname;
  // Carry public filter labels across a local reload, never search text or article bodies.
  try {
    const state = JSON.parse(sessionStorage.getItem(storageKey));
    if (state && entries.has(state.view)) {
      view = state.view;
      if (topics.some(b => b.dataset.category === state.topic)) topic = state.topic;
      if (all('button[data-filter]', $(view)).some(b=>b.dataset.filter === state.filter)) filter = state.filter;
      for (const key of ['size', 'org', 'period']) {
        if ([...$(key).options].some(o => o.value === state[key])) $(key).value = state[key];
      }
    }
  } catch { /* Local storage may be unavailable for a file URL. */ }

  function paint() {
    const panel = $(view), rows = entries.get(view);
    const dated = view === 'updates' || view === 'history';
    const term = $('query').value.trim().normalize('NFKC').toLowerCase().split(/\s+/);
    const org = $('org').value;
    const period = dated ? Number($('period').value) : 0;
    const subset = rows.filter(r => (!org || r.org === org)
        && (!period || r.at >= pageTime - period * 86400000)
        && term.every(word => r.haystack.includes(word)));
    const matches = (r, key) => !key || r.kind === key;
    const afterTopic = subset.filter(r => !topic || topic === r.topic);
    const picked = afterTopic.filter(r => matches(r, filter));
    const total = picked.length;
    const limit = Number($('size').value);
    const pages = Math.max(1, Math.ceil(total / limit));
    page = Math.min(pages, Math.max(page, 1));
    const from = (page - 1) * limit, until = Math.min(total, from + limit);
    const visible = new Set(picked.slice(from, until));
    for (const r of rows) r.node.hidden = !visible.has(r);
    for (const section of panels) section.hidden = section !== panel;
    for (const item of nav) {
      const open = item.dataset.view === view;
      open ? item.setAttribute('aria-current', 'page') : item.removeAttribute('aria-current');
      if (open) document.querySelector('h1').textContent = item.querySelector('span').textContent;
    }
    const tallies = new Map();
    let tally = 0;
    for (const row of subset) {
      if (!matches(row, filter)) continue;
      tallies.set(row.topic, (tallies.get(row.topic) || 0) + 1);
      tally++;
    }
    for (const button of topics) {
      const cat = button.dataset.category;
      button.setAttribute('aria-pressed', String(topic === cat));
      button.querySelector('small').textContent = cat ? (tallies.get(cat) || 0) : tally;
    }
    for (const button of all('[data-filter]', panel)) {
      const code = button.dataset.filter;
      button.setAttribute('aria-pressed', String(filter === code));
      button.querySelector('strong').textContent = afterTopic.filter(r => matches(r, code)).length;
    }
    $('period').hidden = !dated;
    $('query').placeholder = dated ? '搜索标题、机构或变更内容' : '搜索机构、栏目或状态';
    $('clear').disabled = !(topic || filter || org || period || $('query').value);
    $('summary').textContent = total ? (from + 1) + '–' + until + ' / 共 ' + total + ' 条' : '0 条';
    $('pages').textContent = page + ' / ' + pages;
    $('prev').disabled = page === 1;
    $('next').disabled = page === pages;
    $('empty').hidden = !rows.length || total > 0;
    try {
      sessionStorage.setItem(storageKey, JSON.stringify({
        view, topic, filter, org, period:$('period').value, size:$('size').value
      }));
    } catch { /* no persistent state required */ }
  }
  function refresh() { page = 1; paint(); }
  function top() { window.scrollTo(0, 0); }
  function reset() {
    topic = filter = $('org').value = $('period').value = $('query').value = '';
    refresh();
  }
  for (const link of nav) link.addEventListener('click', e => {
    e.preventDefault();
    if (view !== link.dataset.view) {
      view = link.dataset.view;
      reset();
    }
    top();
  });
  for (const b of topics) b.addEventListener('click', () => {
    topic = b.dataset.category;
    refresh();
    top();
  });
  for (const b of all('[data-filter]')) b.addEventListener('click', () => {
    filter = b.dataset.filter;
    refresh();
  });
  for (const id of ['size', 'org', 'period']) $(id).addEventListener('change', refresh);
  $('query').addEventListener('input', refresh);
  $('clear').addEventListener('click', reset);
  $('prev').addEventListener('click', () => { page--; paint(); top(); });
  $('next').addEventListener('click', () => { page++; paint(); top(); });
  $('refresh').addEventListener('click', () => location.reload());
  paint();
})();
