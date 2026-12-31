'use strict';

const $ = id => document.getElementById(id);
let token = sessionStorage.getItem('qareen-token') || '';
let offset = 0;
let settings;
let streamAbort = null;

const sources = [
  'window', 'command', 'history', 'tab', 'error', 'notification', 'file', 'keybind',
  'query', 'browse', 'chatgpt', 'claude', 'gemini', 'grok', 'groq', 'whatsapp',
  'gmail', 'google-meet', 'linkedin', 'instagram', 'reddit', 'github', 'chess', 'system'
];

function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

function notice(message) {
  $('notice').textContent = message;
}

async function api(path, body) {
  const response = await fetch(path, {
    method: body === undefined ? 'GET' : 'POST',
    headers: {
      Authorization: `Bearer ${token}`,
      'Content-Type': 'application/json'
    },
    ...(body === undefined ? {} : { body: JSON.stringify(body) })
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || `HTTP ${response.status}`);
  return result;
}

function action(node, callback) {
  node.addEventListener('click', async () => {
    node.disabled = true;
    try {
      await callback();
    } catch (err) {
      notice(err.message);
    } finally {
      node.disabled = false;
    }
  });
}

function button(text, callback, cls) {
  const b = el('button', text, cls);
  action(b, callback);
  return b;
}

function showEvent(event) {
  const card = el('article', undefined, 'card');
  const meta = el('div', undefined, 'meta-row');
  meta.append(
    el('span', `[event:${event.id}]`, 'pill'),
    el('span', event.event_type, `pill source-${event.event_type}`),
    el('span', event.action || 'observed', 'pill'),
    el('span', `${event.timestamp}${event.app ? ` · ${event.app}` : ''}`)
  );
  card.append(meta, el('div', event.content, 'content'));

  if (
    event.event_type === 'error' ||
    (['gmail', 'whatsapp'].includes(event.event_type) && event.direction === 'incoming')
  ) {
    card.append(
      button('Draft proposal', async () => {
        await api('/api/proposals/create', {
          event_id: event.id,
          type: event.event_type === 'error' ? 'incident' : 'reply'
        });
        notice('Proposal created. Open Proposals to review.');
        await loadProposals();
      })
    );
  }

  if (event.event_type === 'error') {
    const traceHost = el('div');
    card.append(
      button('Trace incident', async () => {
        const trace = await api('/api/incident?' + new URLSearchParams({ event_id: event.id }));
        traceHost.replaceChildren();
        const box = el('div', undefined, 'incident-trace');
        box.append(
          el(
            'div',
            `Context window (±${trace.window_minutes}m): ${trace.preceding_events.length} preceding · ${trace.following_events.length} following · ${trace.verified_outcomes.length} verified outcomes`,
            'subtle'
          )
        );
        for (const ev of trace.preceding_events.slice(-5)) {
          box.append(el('div', `← [${ev.event_type}] ${ev.timestamp}: ${ev.content.slice(0, 140)}`, 'subtle'));
        }
        for (const ev of trace.following_events.slice(0, 5)) {
          box.append(el('div', `→ [${ev.event_type}] ${ev.timestamp}: ${ev.content.slice(0, 140)}`, 'subtle'));
        }
        for (const out of trace.verified_outcomes) {
          box.append(el('div', `✓ Verified (${out.status}): ${out.resolution_note}`, 'pill status-approved'));
        }
        const form = el('form', undefined, 'outcome-box');
        const sel = el('select');
        sel.append(new Option('resolved', 'resolved'), new Option('partial', 'partial'), new Option('unresolved', 'unresolved'));
        const note = el('input');
        note.placeholder = 'What fixed (or did not fix) this incident?';
        note.required = true;
        const submitBtn = el('button', 'Save verified outcome', 'primary');
        form.append(sel, note, submitBtn);
        form.addEventListener('submit', async e => {
          e.preventDefault();
          try {
            await api('/api/outcomes', {
              event_id: event.id,
              status: sel.value,
              resolution_note: note.value
            });
            notice('Verified outcome recorded.');
            note.value = '';
          } catch (err) {
            notice(err.message);
          }
        });
        box.append(form);
        traceHost.append(box);
      })
    );
    card.append(traceHost);
  }

  card.append(
    button('Delete event', async () => {
      await api('/api/delete', { ids: [event.id] });
      card.remove();
      notice('Event and dependent proposals deleted.');
    })
  );
  return card;
}

function renderCoverage(cov) {
  const box = $('coverage');
  box.replaceChildren();
  if (!cov) return;
  const items = [
    cov.mode ? `mode: ${cov.mode}` : null,
    cov.matched !== undefined ? `matched: ${cov.matched}` : null,
    cov.returned !== undefined ? `shown: ${cov.returned}` : null,
    cov.omitted ? `omitted: ${cov.omitted}` : null,
    cov.cloud_excluded ? `cloud excluded: ${cov.cloud_excluded}` : null,
    cov.start ? `window: ${cov.start} → ${cov.end}` : null
  ].filter(Boolean);
  for (const label of items) {
    box.append(el('span', label, 'pill'));
  }
}

function renderKpis(insights, stats) {
  const strip = $('kpi-strip');
  strip.replaceChildren();
  if (!insights || !stats) return;
  const emb = insights.embedding_coverage;
  const props = insights.proposals;
  const budget = insights.budget;
  const llm = stats.llm || { provider: 'groq', local: false, model: '' };

  const llmPill = $('llm-pill');
  llmPill.hidden = false;
  llmPill.className = llm.local ? 'pill local' : 'pill';
  llmPill.textContent = llm.local
    ? `LLM: ${llm.provider} (local)`
    : `LLM: ${llm.provider} (cloud opt-in)`;

  const cards = [
    ['Captured events', String(emb.total), `${insights.by_source.length} active sources`],
    ['Embeddings indexed', `${emb.percent_ready}%`, `${emb.ready}/${emb.total} ready`],
    ['Proposals', String(props.total), `${props.proposed} pending · ${props.approved} approved`],
    [
      'Daily LLM budget',
      `${budget.today_calls} / ${budget.daily_call_limit}`,
      budget.avg_latency_ms ? `avg ${budget.avg_latency_ms} ms` : (llm.model || 'idle')
    ]
  ];
  for (const [label, value, sub] of cards) {
    const c = el('div', undefined, 'kpi-card');
    c.append(el('div', label, 'kpi-label'), el('div', value, 'kpi-value'), el('div', sub, 'kpi-sub'));
    strip.append(c);
  }
}

function renderInsights(insights, audit) {
  const dailyBox = $('daily-chart');
  dailyBox.replaceChildren();
  const daily = (insights && insights.daily_activity) || [];
  if (!daily.length) {
    dailyBox.append(el('p', 'No activity recorded in the last 14 days.', 'subtle'));
  } else {
    const maxCount = Math.max(...daily.map(d => d.count), 1);
    for (const d of daily) {
      const col = el('div', undefined, 'spark-col');
      const bar = el('div', undefined, 'spark-bar');
      bar.style.height = `${Math.max(8, Math.round((d.count / maxCount) * 86))}px`;
      bar.title = `${d.day}: ${d.count} events`;
      col.append(bar, el('span', d.day.slice(5), 'spark-label'));
      dailyBox.append(col);
    }
  }

  const srcBox = $('source-chart');
  srcBox.replaceChildren();
  const bySource = ((insights && insights.by_source) || []).slice(0, 8);
  if (!bySource.length) {
    srcBox.append(el('p', 'No events stored yet.', 'subtle'));
  } else {
    const maxSrc = Math.max(...bySource.map(s => s.count), 1);
    for (const s of bySource) {
      const row = el('div', undefined, 'bar-row');
      const track = el('div', undefined, 'bar-track');
      const fill = el('div', undefined, 'bar-fill');
      fill.style.width = `${Math.max(4, Math.round((s.count / maxSrc) * 100))}%`;
      track.append(fill);
      row.append(el('span', s.source), track, el('span', String(s.count)));
      srcBox.append(row);
    }
  }

  const auditBox = $('audit-log');
  auditBox.replaceChildren();
  const entries = (audit && audit.events) || [];
  if (!entries.length) {
    auditBox.append(el('p', 'No proposal review events recorded yet.', 'subtle'));
  } else {
    for (const item of entries) {
      const row = el('div', undefined, 'audit-row');
      const left = el('span');
      left.append(
        el('span', item.action, `pill status-${item.action}`),
        document.createTextNode(` rev ${item.revision} · ${item.object_id.slice(0, 8)}`)
      );
      row.append(left, el('span', `${item.timestamp} UTC`, 'subtle'));
      auditBox.append(row);
    }
  }
}

async function loadEvents(append = false) {
  if (!append) {
    offset = 0;
    $('events').replaceChildren();
  }
  const data = await api(
    '/api/events?' +
      new URLSearchParams({ offset, limit: 50, type: $('source').value, app: $('app').value })
  );
  data.events.forEach(e => $('events').append(showEvent(e)));
  offset += data.events.length;
  $('more').hidden = offset >= data.total;
}

async function loadProposals() {
  const data = await api('/api/proposals');
  $('proposals').replaceChildren();
  if (!data.proposals.length) {
    $('proposals').append(
      el('p', 'No proposals yet. Select an incoming message or error in Memory to create one.')
    );
  }
  for (const p of data.proposals) {
    const card = el('article', undefined, 'card');
    const meta = el('div', undefined, 'meta-row');
    meta.append(
      el('span', p.type, 'pill'),
      el('span', p.status, `pill status-${p.status}`),
      el('span', `revision ${p.revision}`, 'pill'),
      el('span', p.recipient_ids.join(', ') || 'local advice')
    );
    card.append(meta);

    const area = el('textarea');
    area.value = p.content;
    area.rows = 6;
    area.setAttribute('aria-label', 'Proposal content');
    area.readOnly = !['proposed', 'approved'].includes(p.status);
    card.append(area);

    card.append(
      el(
        'p',
        `Evidence: ${p.source_refs.map(id => `[event:${id}]`).join(' ')} · Expires: ${p.expires_at} UTC`,
        'subtle'
      )
    );

    const evidence = el('details');
    evidence.append(el('summary', 'View source evidence'));
    action(evidence.firstChild, async () => {
      if (evidence.children.length > 1) return;
      const all = await api('/api/events?limit=500');
      for (const id of p.source_refs) {
        let e = all.events.find(x => x.id === id);
        if (!e) e = await api('/api/event?id=' + id);
        if (e) evidence.append(showEvent(e));
      }
    });
    card.append(evidence);

    if (['proposed', 'approved'].includes(p.status)) {
      const decide = async decision => {
        if (decision === 'approved' && area.value !== p.content) {
          throw new Error('Save your edits, then review the new revision before approving.');
        }
        await api('/api/proposals/decide', {
          id: p.id,
          revision: p.revision,
          decision,
          content: area.value
        });
        await Promise.all([loadProposals(), loadSettings()]);
      };
      const row = el('div', undefined, 'action-row');
      row.append(
        button('Save edits', () => decide('edited')),
        button('Approve this revision', () => decide('approved'), 'primary'),
        button('Reject', () => decide('rejected'))
      );
      if (p.status === 'approved' && p.type === 'reply' && p.source === 'gmail') {
        row.append(
          button('Export Gmail draft', async () => {
            const r = await api('/api/proposals/export', { id: p.id, revision: p.revision });
            notice(`Gmail draft created: ${r.draft_id}. It has not been sent.`);
            await Promise.all([loadProposals(), loadSettings()]);
          })
        );
      }
      card.append(row);
    }

    if (p.status === 'approved') {
      card.append(
        button('Copy approved text', async () => {
          await navigator.clipboard.writeText(p.content);
          notice('Approved text copied.');
        })
      );
    }

    if (p.export_state === 'unknown') {
      card.append(
        el(
          'p',
          'Export outcome is uncertain. Retry export to reconcile; inspect Gmail manually if no exact match is found.'
        )
      );
    }
    $('proposals').append(card);
  }
}

async function loadSettings() {
  const [loadedSettings, stats, insights, audit] = await Promise.all([
    api('/api/settings'),
    api('/api/stats'),
    api('/api/insights'),
    api('/api/audit')
  ]);
  settings = loadedSettings;
  for (const key of ['paused', 'auto_proposals', 'gmail_enabled']) {
    $(key).checked = settings[key];
  }
  for (const key of ['retention_days', 'daily_call_limit', 'timezone', 'gmail_label']) {
    $(key).value = settings[key];
  }
  $('writing').value = JSON.stringify(settings.preferences, null, 2);

  $('source-settings').replaceChildren();
  for (const source of sources) {
    const row = el('div', undefined, 'source-row');
    row.append(el('strong', source));
    const controls = el('span');
    for (const [key, title, checked] of [
      ['capture', 'capture', !settings.excluded_sources.includes(source)],
      ['cloud', 'cloud', settings.cloud_sources.includes(source)]
    ]) {
      const label = el('label');
      const box = el('input');
      box.type = 'checkbox';
      box.id = `${key}-${source}`;
      box.checked = checked;
      label.append(box, document.createTextNode(title + ' '));
      controls.append(label);
    }
    row.append(controls);
    $('source-settings').append(row);
  }

  $('health').textContent = JSON.stringify(stats, null, 2);
  renderKpis(insights, stats);
  renderInsights(insights, audit);

  const previous = $('app').value;
  $('app').replaceChildren(new Option('All apps', ''));
  stats.top_apps.forEach(a => $('app').add(new Option(a.label, a.label)));
  $('app').value = previous;
}

async function loadSessions() {
  const data = await api('/api/sessions?gap=15&limit=20');
  const box = $('session-list');
  box.replaceChildren();
  if (!data.sessions.length) {
    box.append(el('p', 'No work sessions reconstructed yet.'));
    return;
  }
  for (const s of data.sessions) {
    const card = el('article', undefined, `card session-card${s.has_errors ? ' has-errors' : ''}`);
    const meta = el('div', undefined, 'meta-row');
    meta.append(
      el('span', `${s.event_count} events`, 'pill'),
      el('span', `${s.duration_minutes} min`, 'pill'),
      ...(s.has_errors ? [el('span', `${s.error_count} error(s)`, 'pill source-error')] : []),
      el('span', `${s.start} → ${s.end}`)
    );
    card.append(meta, el('h2', s.title));
    const details = el('details');
    details.append(el('summary', `Inspect ${s.events.length} session events`));
    for (const ev of s.events) {
      details.append(showEvent(ev));
    }
    card.append(details);
    box.append(card);
  }
}

function connectStream() {
  if (streamAbort) streamAbort.abort();
  if (!token) return;
  streamAbort = new AbortController();
  const pill = $('stream-pill');
  pill.hidden = false;
  pill.className = 'pill local';
  pill.textContent = 'Stream: live';
  fetch('/api/stream', {
    headers: { Authorization: `Bearer ${token}` },
    signal: streamAbort.signal
  })
    .then(async resp => {
      if (!resp.ok || !resp.body) {
        pill.className = 'pill';
        pill.textContent = 'Stream: manual';
        return;
      }
      const reader = resp.body.getReader();
      const dec = new TextDecoder();
      let buf = '';
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        if (buf.includes('\n\n')) {
          const chunks = buf.split('\n\n');
          buf = chunks.pop() || '';
          for (const chunk of chunks) {
            if (chunk.includes('event: event_ingested') || chunk.includes('event: proposal_updated') || chunk.includes('event: outcome_recorded')) {
              loadSettings().catch(() => {});
              loadProposals().catch(() => {});
            }
          }
        }
      }
    })
    .catch(() => {
      if (pill) {
        pill.className = 'pill';
        pill.textContent = 'Stream: idle';
      }
    });
}

async function refresh() {
  if (!token) return;
  $('unlock').hidden = true;
  $('workspace').hidden = false;
  await Promise.all([loadEvents(), loadSessions(), loadProposals(), loadSettings()]);
  connectStream();
  notice('Connected to your local service.');
}

$('login').addEventListener('submit', async e => {
  e.preventDefault();
  token = $('token').value.trim();
  try {
    await refresh();
    sessionStorage.setItem('qareen-token', token);
    $('token').value = '';
  } catch (err) {
    notice(err.message);
    $('unlock').hidden = false;
    $('workspace').hidden = true;
  }
});

action($('lock'), async () => {
  if (streamAbort) streamAbort.abort();
  sessionStorage.removeItem('qareen-token');
  location.reload();
});
action($('refresh'), refresh);

document.querySelectorAll('[data-panel]').forEach(b =>
  action(b, async () => {
    document.querySelectorAll('[data-panel]').forEach(btn => {
      btn.classList.toggle('active', btn === b);
    });
    document.querySelectorAll('.panel').forEach(p => {
      p.hidden = p.id !== b.dataset.panel;
    });
  })
);

sources.forEach(s => $('source').add(new Option(s, s)));
action($('timeline-load'), () => loadEvents());
action($('more'), () => loadEvents(true));

async function ask(local) {
  const q = $('query').value;
  const diversity = $('mmr-toggle') && $('mmr-toggle').checked ? '0.35' : '0';
  const r = local
    ? await api(
        '/api/search?' +
          new URLSearchParams({ q, source: $('source').value, app: $('app').value, diversity })
      )
    : await api('/api/ask', { query: q, source: $('source').value, app: $('app').value });
  $('answer').textContent = r.answer || '';
  renderCoverage(r.coverage);
  $('events').replaceChildren(...r.results.map(showEvent));
  $('more').hidden = true;
}

$('ask').addEventListener('submit', async e => {
  e.preventDefault();
  try {
    await ask(false);
  } catch (err) {
    notice(err.message);
  }
});
action($('search'), () => ask(true));

document.addEventListener('keydown', e => {
  if (
    e.key === '/' &&
    !$('workspace').hidden &&
    !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement.tagName)
  ) {
    e.preventDefault();
    $('query').focus();
  }
});

$('preferences').addEventListener('submit', async e => {
  e.preventDefault();
  try {
    await api('/api/settings', {
      paused: $('paused').checked,
      auto_proposals: $('auto_proposals').checked,
      gmail_enabled: $('gmail_enabled').checked,
      retention_days: Number($('retention_days').value),
      daily_call_limit: Number($('daily_call_limit').value),
      timezone: $('timezone').value,
      gmail_label: $('gmail_label').value,
      preferences: JSON.parse($('writing').value),
      excluded_sources: sources.filter(s => !$(`capture-${s}`).checked),
      cloud_sources: sources.filter(s => $(`cloud-${s}`).checked)
    });
    notice('Settings saved.');
    await loadSettings();
  } catch (err) {
    notice(err.message);
  }
});

action($('gmail-sync'), async () => {
  await api('/api/gmail/sync', {});
  notice('Gmail sync completed.');
  await refresh();
});

action($('export'), async () => {
  const r = await api('/api/export');
  const url = URL.createObjectURL(
    new Blob([JSON.stringify(r, null, 2)], { type: 'application/json' })
  );
  const a = el('a');
  a.href = url;
  a.download = 'qareen-events.json';
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});

action($('vault-export'), async () => {
  const passphrase = $('vault-pass').value;
  const vault = await api('/api/backup/export', { passphrase });
  $('vault-pass').value = '';
  const url = URL.createObjectURL(
    new Blob([JSON.stringify(vault, null, 2)], { type: 'application/json' })
  );
  const a = el('a');
  a.href = url;
  a.download = 'qareen-backup.qareen-vault';
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  notice('Encrypted AES-256-GCM vault exported.');
});

action($('vault-restore'), async () => {
  const passphrase = $('vault-pass').value;
  const fileInput = $('vault-file');
  if (!fileInput.files || !fileInput.files[0]) {
    throw new Error('Select a .qareen-vault file to restore.');
  }
  const vault = JSON.parse(await fileInput.files[0].text());
  const r = await api('/api/backup/restore', { passphrase, vault });
  $('vault-pass').value = '';
  notice(
    `Vault restored: ${r.restored_events} events added, ${r.duplicate_events} duplicates skipped, ${r.restored_outcomes} outcomes restored.`
  );
  await refresh();
});

action($('delete-all'), async () => {
  if (
    !confirm(
      'Delete all local events, vectors, feedback and proposals? Gmail drafts already exported remain in Gmail. Pause the extension and clear its pending queue first.'
    )
  ) {
    return;
  }
  await api('/api/delete', { all: true });
  await refresh();
  notice('Local events and dependent data deleted.');
});

refresh().catch(e => {
  notice(e.message);
  $('unlock').hidden = false;
  $('workspace').hidden = true;
});
