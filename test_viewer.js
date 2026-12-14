const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const { runInNewContext } = require('node:vm');

const html = readFileSync(join(__dirname, 'index.html'), 'utf8');
const script = html.match(/<script>([\s\S]+)<\/script>/)[1];

// Execute the standalone page and its event handlers with a minimal DOM and clock.
function viewer(live = true, reduced = false) {
  let now = Date.parse('2026-01-02T12:00:00Z');
  const timers = new Map();
  const replies = [];
  const calls = [];
  const document = new EventTarget();

  class Node extends EventTarget {
    constructor(tag = '') {
      super();
      this.tagName = tag;
      this.attributes = new Map();
      this.children = [];
      this.dataset = {};
      const properties = new Map();
      this.style = {
        setProperty: (name, value) => properties.set(name, value),
        getPropertyValue: name => properties.get(name),
      };
      this.className = '';
      this.classList = {
        add: name => this.classList.toggle(name, true),
        remove: name => this.classList.toggle(name, false),
        contains: name => this.className.split(/\s+/).includes(name),
        toggle: (name, on) => {
          const names = new Set(this.className.split(/\s+/).filter(Boolean));
          const already = names.has(name);
          if (on ?? !already) names.add(name);
          else names.delete(name);
          this.setAttribute('class', [...names].join(' '));
          if (!already && on && name === 'live-birth-trace') {
            this.endAnimation('live-draw-branch', 500);
            this.endAnimation('live-birth-fade', 690);
          }
          if (!already && on && name === 'live-settling') this.endAnimation('live-settle', 570);
        },
      };
      this.clientWidth = this.clientHeight = 1000;
    }
    get textContent() { return this.children.map(node => typeof node === 'string' ? node : node.textContent).join(''); }
    set textContent(value) { this.replaceChildren(String(value)); }
    get childElementCount() { return this.children.filter(node => node instanceof Node).length; }
    get firstElementChild() { return this.children.find(node => node instanceof Node); }
    get options() { return this.children; }
    get selectedOptions() { return this.options.filter(option => option.value === this.value); }
    get value() {
      if (this.tagName !== 'select' || this.selectedValue !== undefined) return this.selectedValue;
      return this.options[0]?.value ?? '';
    }
    set value(value) { this.selectedValue = value; }
    setAttribute(key, value) {
      if (key === 'class') this.className = value;
      this.attributes.set(key, String(value));
    }
    getAttribute(key) { return this.attributes.get(key); }
    hasAttribute(key) { return this.attributes.has(key); }
    toggleAttribute(key, set) {
      if (set) this.setAttribute(key, '');
      else this.removeAttribute(key);
    }
    removeAttribute(key) { this.attributes.delete(key); }
    append(...nodes) {
      this.children.push(...nodes);
      for (const node of nodes) {
        if (!(node instanceof Node)) continue;
        node.parentElement = this;
        if (node.classList.contains('live-receipt-ripple')) node.endAnimation('live-receipt-ring', 610);
      }
    }
    insertBefore(node, reference) {
      this.children.splice(this.children.indexOf(reference), 0, node);
      node.parentElement = this;
    }
    after(node) {
      const siblings = this.parentElement.children;
      siblings.splice(siblings.indexOf(this) + 1, 0, node);
      node.parentElement = this.parentElement;
    }
    get isConnected() { return this.root || Boolean(this.parentElement?.isConnected); }
    remove() {
      if (!this.parentElement) return;
      this.parentElement.children = this.parentElement.children.filter(child => child !== this);
      this.parentElement = undefined;
    }
    matches(selector) { return selector === ':focus-visible'; }
    getTotalLength() {
      const coords = this.getAttribute('d').match(/-?[0-9.]+/g).map(Number);
      return Math.hypot(coords.at(-2) - coords[0], coords.at(-1) - coords[1]);
    }
    endAnimation(animationName, duration) {
      setTimeout(() => {
        if (this.isConnected) this.dispatchEvent(Object.assign(new Event('animationend'), { animationName }));
      }, duration);
    }
    add(node) { this.append(node); }
    replaceChildren(...nodes) {
      for (const node of this.children) if (node instanceof Node) node.parentElement = undefined;
      this.children = [];
      this.append(...nodes);
    }
    querySelectorAll(selector) {
      const matches = [];
      for (const child of this.children) {
        if (!(child instanceof Node)) continue;
        if (child.className.split(' ').includes(selector.slice(1))) matches.push(child);
        matches.push(...child.querySelectorAll(selector));
      }
      return matches;
    }
    querySelector(selector) { return this.querySelectorAll(selector)[0]; }
    getBoundingClientRect() {
      return { left: 0, top: 0, right: 1000, bottom: 1000, width: 1000, height: 1000 };
    }
    focus() {
      document.activeElement?.dispatchEvent(new Event('blur'));
      document.activeElement = this;
      this.dispatchEvent(new Event('focus'));
    }
    beginElement() {
      setTimeout(() => {
        if (this.isConnected) this.dispatchEvent(new Event('endEvent'));
      }, parseInt(this.getAttribute('dur'), 10));
    }
    click() { this.dispatchEvent(new Event('click')); }
  }

  class Option extends Node {
    constructor(label, value) {
      super('option');
      this.textContent = label;
      this.value = value;
    }
  }

  const byId = new Map([...html.matchAll(/<(\w+)[^>]*\sid="([^"]+)"[^>]*>/g)]
    .map(([, tag, id]) => [id, new Node(tag)]));
  const get = id => byId.get(id);
  for (const node of byId.values()) node.root = true;
  const focusCard = new Node('article');
  focusCard.className = 'live-sky-focus';
  focusCard.append(get('live-space-viewport'));
  get('live-sky-wall').append(focusCard, get('live-side-skies'), get('live-other-skies'));
  document.body = new Node('body');
  if (live) document.body.setAttribute('data-live-server', '');
  document.documentElement = new Node('html');
  document.getElementById = get;
  document.querySelector = () => new Node('defs');
  document.createElement = tag => new Node(tag);
  document.createElementNS = (namespaceURI, tag) => Object.assign(new Node(tag), { namespaceURI });
  document.createTextNode = text => text;

  class Clock extends Date {
    static now() { return now; }
  }
  function setTimeout(callback, delay) {
    const timer = Symbol();
    timers.set(timer, { at: now + delay, callback });
    return timer;
  }
  async function advance(ms = 0) {
    const end = now + ms;
    for (;;) {
      const next = [...timers].sort(([, a], [, b]) => a.at - b.at)[0];
      if (!next || next[1].at > end) break;
      const [timer, { at, callback }] = next;
      timers.delete(timer);
      now = at;
      callback();
      await new Promise(setImmediate);
    }
    now = end;
  }

  const context = {
    document, Date: Clock, Option, AbortController, setTimeout, clearTimeout: timer => timers.delete(timer),
    location: live ? { protocol: 'http:', hostname: '127.0.0.1' } : { protocol: 'file:' },
    matchMedia: query => ({ matches: reduced && query.includes('prefers-reduced-motion'), addEventListener() {} }),
    localStorage: { getItem() {}, setItem() {} },
    IntersectionObserver: class { observe() {} disconnect() {} },
    addEventListener() {},
    requestAnimationFrame: live ? callback => setTimeout(() => callback(now), 16) : () => {},
    performance: { now: () => now },
    async fetch(path) {
      calls.push(path);
      const reply = replies.shift();
      if (reply?.path !== path) return { ok: false };
      return { ok: reply.data !== null, json: async () => typeof reply.data === 'function' ? reply.data() : reply.data };
    },
  };
  runInNewContext(script, context);
  return {
    advance, calls, get, document,
    text: id => get(id).textContent,
    timestamp: (ms = 0) => new Date(now + ms).toISOString(),
    reply(path, data) { replies.push({ path, data }); },
    async flush() { await new Promise(setImmediate); },
  };
}

const healthy = { activity: 'available', messages: 'available', crossChatMessages: 'available' };
const chats = [
  {
    id: 'root', title: 'Synthetic planning', project: 'Sandbox', status: 'running',
    nodes: [
      { id: 'root', parentId: null, label: 'Main', status: 'running' },
      { id: 'child', parentId: 'root', label: 'Helper', status: 'running' },
    ],
    agentInventory: { direct: 120, grandchildren: 5, total: 125, models: [['Sol', 'high', 125]] },
  },
  { id: 'other', title: 'Synthetic review', project: 'Sandbox', status: 'idle',
    nodes: [{ id: 'other', parentId: null, label: 'Other', status: 'idle' }] },
];

function liveReply(page, data = {}) {
  page.reply('/api/live', () => ({
    observedAt: page.timestamp(), scope: 'Synthetic scope', messageSession: 'session',
    chats, messages: [], crossChatMessages: [], evidence: healthy, ...data,
  }));
}

const turns = [{ id: 'turn', status: 'completed', fromParent: true }];

function turnsReply(page, agentId, evidence, rows = turns) {
  page.reply('/api/turns/' + agentId, { agentId, evidence, turns: rows });
}

test('standalone Demo stays synthetic and uses full root inventory in Inspect', async () => {
  const page = viewer(false);
  assert.equal(page.get('view-switch').hidden, true);
  const crowded = page.get('live-sky-wall').querySelectorAll('.live-sky-mini')
    .find(card => card.textContent.includes('Import validation'));
  crowded.click();
  assert.match(page.text('live-focus-summary'), /16 agents running in snapshot/);
  assert.match(page.text('live-focus-summary'), /63 of 125 agents in this snapshot/);
  page.get('live-inspect-toggle').click();
  assert.match(page.text('live-inspector'), /Delegation120 direct agents · 5 grandchildren/);
  assert.match(page.text('live-detail-summary'), /63 of 125 agents in this snapshot/);
  const counts = page.get('live-model-breakdown-list').children.map(item => parseInt(item.textContent, 10));
  assert.equal(counts.reduce((a, b) => a + b, 0), 125);
  assert.equal(page.text('live-cross-chat-note'), 'No cross-chat messages observed.');
  assert.equal(page.get('live-coverage').hidden, true);

  page.get('live-chat-list').children.find(chat => chat.textContent.includes('Release review')).click();
  page.get('live-branches').querySelectorAll('.live-agent').find(agent => agent.dataset.agentId === 'terra-01').click();
  assert.match(page.text('live-inspector'), /Sleep requested/);
  assert.match(page.text('live-inspector'), /Expected wake0:16 in replay/);
  page.get('transport').click();
  await page.advance(10_000);
  assert.match(page.text('live-cross-chat-list'), /Recipient confirmed/);
  await page.advance(6000);
  assert.doesNotMatch(page.text('live-inspector'), /Expected wake/);
  assert.deepEqual(page.calls, []);
});

test('Live updates evidence independently of identical rows and distinguishes a successful empty feed', async () => {
  const page = viewer();
  liveReply(page, { evidence: { activity: 'unavailable', messages: 'partial', crossChatMessages: 'unavailable' } });
  await page.advance();
  assert.equal(page.get('live-coverage').hidden, false);
  assert.equal(page.text('live-coverage-status'), 'Some coverage unavailable');
  assert.match(page.text('live-coverage-status-panel'), /Turn activity evidence is unavailable/);
  assert.match(page.text('live-coverage-status-panel'), /Agent message evidence is partial/);
  assert.match(page.text('live-focus-summary'), /1 agent running in snapshot/);
  assert.match(page.text('live-list-count'), /1 running of 2 chats in snapshot/);

  turnsReply(page, 'root', { parentAssignments: 'partial' });
  page.get('live-inspect-toggle').click();
  await page.flush();
  assert.match(page.text('live-inspector'), /Delegation120 direct agents · 5 grandchildren/);
  assert.match(page.text('live-turns-list'), /New assignment from parent/);
  assert.match(page.text('live-turns-note'), /Parent assignment evidence is partial/);
  assert.match(page.text('live-cross-chat-note'), /Cross-chat message evidence is unavailable/);

  liveReply(page);
  turnsReply(page, 'root', { parentAssignments: 'available' });
  await page.advance(4000);
  assert.equal(page.get('live-coverage').hidden, true);
  assert.equal(page.get('live-coverage-status-panel').hidden, true);
  assert.equal(page.text('live-turns-note'), '');
  assert.match(page.text('live-turns-list'), /New assignment from parent/);
  assert.equal(page.text('live-cross-chat-note'), 'No cross-chat messages observed.');

  turnsReply(page, 'child', { parentAssignments: 'available' }, []);
  page.get('live-branches').querySelectorAll('.live-agent')[1].click();
  await page.flush();
  assert.match(page.text('live-inspector'), /Delegation in snapshot0 direct agents · 0 grandchildren/);
  assert.equal(page.text('live-turns-note'), 'No recent turns observed.');
});

test('partial and legacy feeds keep verified records and distinguish unconfirmed sends', async () => {
  const page = viewer();
  const events = [
    { id: 'sent', from: 'root', to: 'other', sentAt: page.timestamp(-4000) },
    { id: 'received', from: 'other', to: 'root', receivedAt: page.timestamp(-2000) },
  ];
  liveReply(page, { evidence: { ...healthy, crossChatMessages: 'partial' }, crossChatMessages: events });
  await page.advance();
  turnsReply(page, 'root', { parentAssignments: 'unavailable' }, [{ ...turns[0], fromParent: false }]);
  page.get('live-inspect-toggle').click();
  await page.flush();
  assert.match(page.text('live-cross-chat-note'), /Cross-chat message evidence is partial/);
  assert.match(page.text('live-cross-chat-list'), /Recipient confirmed/);
  assert.match(page.text('live-cross-chat-list'), /Sent · receipt unconfirmed/);
  assert.match(page.text('live-turns-list'), /Completed/);
  assert.match(page.text('live-turns-note'), /Parent assignment evidence is unavailable/);
  assert.doesNotMatch(page.text('live-turns-list'), /New assignment from parent/);

  liveReply(page, { evidence: undefined, crossChatMessages: events });
  turnsReply(page, 'root', undefined);
  await page.advance(4000);
  assert.match(page.text('live-cross-chat-note'), /does not report cross-chat message coverage/);
  assert.match(page.text('live-cross-chat-list'), /Recipient confirmed/);
  assert.match(page.text('live-turns-note'), /does not report parent assignment coverage/);
  assert.match(page.text('live-turns-list'), /New assignment from parent/);

  liveReply(page, {
    evidence: undefined, messages: undefined, crossChatMessages: undefined,
    chats: [{ ...chats[0], agentInventory: undefined }],
  });
  turnsReply(page, 'root', undefined);
  await page.advance(4000);
  assert.match(page.text('live-inspector'), /Delegation1 direct agent · 0 grandchildren in this snapshot/);
  assert.match(page.text('live-cross-chat-note'), /Cross-chat message evidence is unavailable/);
});

test('fresh verified lights work during partial coverage and recovery baselines skip prior records', async () => {
  const page = viewer();
  const lights = () => page.get('live-space-viewport').querySelector('.live-message-lights').childElementCount;
  const crossLights = () => page.get('live-cross-chat-lines').childElementCount;
  const events = id => {
    const at = page.timestamp(3000);
    return {
      messages: [{ id, from: 'root', to: 'child', at }],
      crossChatMessages: [{ id, from: 'root', to: 'other', receivedAt: at }],
    };
  };
  const coverage = status => ({ ...healthy, messages: status, crossChatMessages: status });
  liveReply(page, { evidence: coverage('unavailable') });
  await page.advance();
  liveReply(page, { ...events('recovered'), evidence: coverage('available') });
  await page.advance(4000);
  assert.equal(lights(), 0);
  assert.equal(crossLights(), 0);
  liveReply(page, { ...events('new'), evidence: coverage('partial') });
  await page.advance(4000);
  assert.equal(lights(), 1);
  assert.equal(crossLights(), 1);

  page.get('live-motion').click();
  page.get('live-motion').click();
  liveReply(page, { ...events('recovered again'), evidence: coverage('available') });
  await page.advance(4000);
  assert.equal(lights(), 0);
  assert.equal(crossLights(), 0);
});

test('a failed refresh retains same-agent turns, but an agent change clears old details', async () => {
  const page = viewer();
  liveReply(page);
  await page.advance();
  turnsReply(page, 'root', { parentAssignments: 'available' });
  page.get('live-inspect-toggle').click();
  await page.flush();
  liveReply(page);
  page.reply('/api/turns/root', null);
  await page.advance(4000);
  assert.match(page.text('live-turns-note'), /could not be refreshed/);
  assert.match(page.text('live-turns-list'), /Completed/);

  page.reply('/api/live', null);
  await page.advance(4000);
  assert.equal(page.text('live-connection'), 'Disconnected');
  assert.match(page.text('live-cross-chat-note'), /Showing the last observation/);
  assert.match(page.text('live-turns-list'), /Completed/);
  page.get('live-branches').querySelectorAll('.live-agent')[1].click();
  assert.match(page.text('live-turns-note'), /unavailable until the collector reconnects/);
  assert.equal(page.text('live-turns-list'), '');

  liveReply(page);
  turnsReply(page, 'child', { parentAssignments: 'available' }, []);
  await page.advance(8000);
  assert.equal(page.text('live-connection'), 'Connected');
  assert.equal(page.text('live-turns-note'), 'No recent turns observed.');
  assert.equal(page.text('live-cross-chat-note'), 'No cross-chat messages observed.');
});

test('repeated malformed turn details keep the last observation marked stale until recovery', async () => {
  const page = viewer();
  liveReply(page);
  await page.advance();
  turnsReply(page, 'root', { parentAssignments: 'available' });
  page.get('live-inspect-toggle').click();
  await page.flush();
  assert.match(page.text('live-turns-list'), /Completed/);

  for (let attempt = 0; attempt < 2; attempt++) {
    liveReply(page);
    turnsReply(page, 'root', { parentAssignments: 'available' }, [null]);
    await page.advance(4000);
    assert.equal(page.text('live-connection'), 'Connected');
    assert.match(page.text('live-turns-note'), /could not be refreshed/);
    assert.match(page.text('live-turns-list'), /Completed/);
  }

  liveReply(page);
  turnsReply(page, 'root', { parentAssignments: 'partial' });
  await page.advance(4000);
  assert.match(page.text('live-turns-note'), /Parent assignment evidence is partial/);
  assert.doesNotMatch(page.text('live-turns-note'), /last observed/);
  liveReply(page);
  turnsReply(page, 'root', { parentAssignments: 'available' }, [{ ...turns[0], status: 'failed' }]);
  await page.advance(4000);
  assert.match(page.text('live-turns-list'), /Failed/);
});

test('first connection failure differs from a successful empty snapshot', async () => {
  const page = viewer();
  page.reply('/api/live', null);
  await page.advance();
  assert.equal(page.text('live-connection'), 'Disconnected');
  assert.equal(page.text('live-space-viewport'), 'No live observation is available.');
  liveReply(page, { chats: [] });
  await page.advance(8000);
  assert.equal(page.text('live-connection'), 'Connected');
  assert.equal(page.text('live-space-viewport'), 'No chats observed.');
});


function liveStar(id, parentId = null, fields = {}) {
  return { id, parentId, label: id, model: parentId ? 'Sol' : 'Astra', status: 'running', turnId: 'turn-' + id, ...fields };
}

function liveConstellation(id, ...members) {
  return {
    id, title: id, project: 'Synthetic Live', status: 'running', nodes: [liveStar(id), ...members],
    agentInventory: { total: members.length, direct: members.filter(node => node.parentId === id).length, grandchildren: 0,
      models: members.length ? [['Sol', 'low', members.length]] : [] },
  };
}

const diagramNode = (page, id) => page.get('live-space-viewport').querySelectorAll('.live-space-node')
  .find(node => node.dataset.agentId === id);
const classOn = (node, name) => node?.classList.contains(name);
const localRipples = page => page.get('live-space-viewport').querySelectorAll('.live-receipt-ripple');
const crossRipples = page => page.get('live-cross-chat-notes').querySelectorAll('.live-receipt-ripple');

test('a previously attached visible parent gets one measured branch reveal and a solid handoff', async () => {
  const page = viewer();
  const viewport = page.get('live-space-viewport');
  liveReply(page, { chats: [liveConstellation('lead')] });
  await page.advance();
  assert.ok(diagramNode(page, 'lead').dataset.mainStar !== undefined);
  assert.equal(viewport.querySelector('.live-birth-trace'), undefined);

  const child = liveStar('helper', 'lead', { startedAt: page.timestamp(3200) });
  liveReply(page, { chats: [liveConstellation('lead', child)] });
  await page.advance(4000);
  const trace = viewport.querySelector('.live-birth-trace');
  const path = viewport.querySelector('.live-space-link');
  assert.ok(trace);
  assert.equal(trace.getAttribute('d'), path.getAttribute('d'));
  assert.equal(trace.getAttribute('pathLength'), undefined);
  assert.equal(trace.style.getPropertyValue('--branch-length'), trace.getTotalLength() + 'px');
  assert.equal(classOn(path, 'live-branch-await'), true);
  assert.equal(classOn(diagramNode(page, 'helper'), 'live-star-birth'), true);
  await page.advance(500);
  assert.equal(classOn(path, 'live-branch-await'), false);
  await page.advance(190);
  assert.equal(trace.isConnected, false);
  assert.equal(classOn(diagramNode(page, 'helper'), 'live-star-birth'), false);
  assert.equal(path.getAttribute('stroke-dasharray'), undefined);
});

test('mini birth works and an already attached agent does not bloom on a newer turn', async () => {
  const page = viewer();
  const lead = liveConstellation('lead');
  liveReply(page, { chats: [lead, liveConstellation('other')] });
  await page.advance();
  diagramNode(page, 'lead').click();
  const helper = liveStar('helper', 'other', { startedAt: page.timestamp(3300) });
  liveReply(page, { chats: [lead, liveConstellation('other', helper)] });
  await page.advance(4000);
  assert.ok(page.get('live-side-skies').querySelector('.live-birth-trace'));
  assert.equal(page.get('live-space-viewport').querySelector('.live-birth-trace'), undefined);
  liveReply(page, { chats: [lead, liveConstellation('other', { ...helper, turnId: 'reuse', startedAt: page.timestamp(3300) })] });
  await page.advance(4000);
  assert.equal(page.get('live-side-skies').querySelector('.live-birth-trace'), undefined);
});

test('new sessions, reconnects, clipped rosters and old work do not produce birth cues', async () => {
  const page = viewer();
  const old = liveStar('old', 'lead', { startedAt: page.timestamp(-18000) });
  liveReply(page, { chats: [liveConstellation('lead', old)] });
  await page.advance();
  const trace = () => page.get('live-space-viewport').querySelector('.live-birth-trace');
  assert.equal(trace(), undefined);
  const clipped = liveConstellation('lead', old, liveStar('child', 'lead', { startedAt: page.timestamp(3000) }));
  clipped.agentInventory.total = 90;
  liveReply(page, { chats: [clipped] });
  await page.advance(4000);
  assert.equal(trace(), undefined);
  liveReply(page, { messageSession: 'different', chats: [liveConstellation('lead', old)] });
  await page.advance(4000);
  assert.equal(trace(), undefined);
  liveReply(page, { messageSession: 'different', chats: [liveConstellation('lead', old, liveStar('old-news', 'lead', {
    startedAt: page.timestamp(-8000),
  }))] });
  await page.advance(4000);
  assert.equal(trace(), undefined);
  page.document.hidden = true;
  page.document.dispatchEvent(new Event('visibilitychange'));
  page.document.hidden = false;
  liveReply(page, { messageSession: 'different', chats: [liveConstellation('lead', old, liveStar('old-news', 'lead'),
    liveStar('reconnect-child', 'lead', { startedAt: page.timestamp() }))] });
  page.document.dispatchEvent(new Event('visibilitychange'));
  await page.advance();
  assert.ok(diagramNode(page, 'reconnect-child'));
  assert.equal(trace(), undefined);
});

test('a completed observed turn flashes its fold while an unobserved replacement turn stays quiet', async () => {
  const page = viewer();
  const a = liveStar('a', 'lead');
  const parent = liveStar('parent-b', 'lead');
  const b = liveStar('b', parent.id);
  liveReply(page, { chats: [liveConstellation('lead', a, parent, b)] });
  await page.advance();
  const done = { ...a, status: 'completed', completedAt: page.timestamp(3150) };
  const replaced = { ...b, turnId: 'different-b', status: 'completed', completedAt: page.timestamp(3190) };
  liveReply(page, { chats: [liveConstellation('lead', done, parent, replaced)] });
  await page.advance(4000);
  const folds = page.get('live-space-viewport').querySelectorAll('.live-space-fold');
  assert.equal(folds.length, 2);
  const [fold] = folds.filter(item => classOn(item, 'live-settling'));
  assert.equal(folds.filter(item => classOn(item, 'live-settling')).length, 1);
  assert.equal(fold.dataset.fold, '["lead","finished"]');
  assert.equal(diagramNode(page, 'a'), undefined);
  assert.match(fold.textContent, /finished agent/);
  await page.advance(570);
  assert.equal(classOn(fold, 'live-settling'), false);
  liveReply(page, { chats: [liveConstellation('lead', done, parent, replaced)] });
  await page.advance(3430);
  assert.equal(classOn(fold, 'live-settling'), false);
});

test('Live lineage remains available to pointer, keyboard, and selection with reduced motion', async () => {
  const page = viewer(true, true);
  const a = liveStar('a', 'lead');
  const b = liveStar('b', 'lead');
  const leaf = liveStar('leaf', 'a');
  liveReply(page, { chats: [liveConstellation('lead', a, b, leaf)] });
  await page.advance();
  const root = diagramNode(page, 'lead');
  const ancestor = diagramNode(page, 'a');
  const outside = diagramNode(page, 'b');
  const child = diagramNode(page, 'leaf');
  assert.equal(page.get('live-motion').disabled, true);
  assert.equal(page.get('live-main').hasAttribute('data-live-effects'), true);
  ancestor.dispatchEvent(new Event('pointerenter'));
  for (const node of [root, ancestor, child]) assert.equal(classOn(node, 'live-lineage'), true);
  assert.equal(classOn(outside, 'live-unrelated'), true);
  ancestor.dispatchEvent(new Event('pointerleave'));
  assert.equal(classOn(outside, 'live-unrelated'), false);
  ancestor.focus();
  assert.equal(classOn(outside, 'live-unrelated'), true);
  page.get('transport').focus();
  assert.equal(classOn(outside, 'live-unrelated'), false);
  child.click();
  assert.equal(classOn(outside, 'live-unrelated'), true);
  page.get('demo-view').click();
  assert.equal(page.get('live-main').hasAttribute('data-live-effects'), false);
});

test('accepted delivery lights ring only at their visible receiver, using the sender color', async () => {
  const page = viewer();
  const list = [liveConstellation('lead', liveStar('helper', 'lead')), liveConstellation('recipient')];
  liveReply(page, { chats: list });
  await page.advance();
  const messages = [{ id: 'local', from: 'helper', to: 'lead', at: page.timestamp(3900) }];
  const crossChatMessages = [
    { id: 'pending', from: 'recipient', to: 'lead', sentAt: page.timestamp(3600) },
    { id: 'verified', from: 'lead', to: 'recipient', receivedAt: page.timestamp(3900) },
  ];
  liveReply(page, { chats: list, messages, crossChatMessages });
  await page.advance(4000);
  assert.equal(localRipples(page).length, 0);
  assert.equal(crossRipples(page).length, 0);
  await page.advance(900);
  const [ring] = localRipples(page);
  assert.equal(ring.dataset.receiverId, 'lead');
  assert.equal(ring.style.getPropertyValue('--message-tone'), 'var(--gold)');
  await page.advance(700);
  assert.equal(localRipples(page).length, 0);
  const [receipt] = crossRipples(page);
  assert.equal(crossRipples(page).length, 1);
  assert.equal(receipt.style.getPropertyValue('--message-tone'), 'var(--violet)');
  await page.advance(650);
  assert.equal(crossRipples(page).length, 0);
  liveReply(page, { chats: list, messages, crossChatMessages });
  await page.advance(1750);
  assert.equal(localRipples(page).length, 0);
  assert.equal(crossRipples(page).length, 0);
});

test('motion off and Inspect cancel pending arrival and suppress new cues', async () => {
  const page = viewer();
  const child = liveStar('helper', 'lead', { startedAt: page.timestamp(3500) });
  liveReply(page, { chats: [liveConstellation('lead')] });
  await page.advance();
  liveReply(page, { chats: [liveConstellation('lead', child)], messages: [
    { id: 'one', from: 'helper', to: 'lead', at: page.timestamp(3900) },
  ] });
  await page.advance(4000);
  assert.ok(page.get('live-space-viewport').querySelector('.live-birth-trace'));
  page.get('live-motion').click();
  assert.equal(page.get('live-space-viewport').querySelector('.live-birth-trace'), undefined);
  page.get('live-motion').click();
  await page.advance(900);
  assert.equal(localRipples(page).length, 0);
  page.get('live-inspect-toggle').click();
  const second = liveStar('second', 'lead', { startedAt: page.timestamp(2800) });
  liveReply(page, { chats: [liveConstellation('lead', child, second)] });
  await page.advance(3100);
  page.get('live-inspect-toggle').click();
  assert.ok(diagramNode(page, 'second'));
  assert.equal(page.get('live-space-viewport').querySelector('.live-birth-trace'), undefined);
});


test('Inspect selection and Follow latest update the same lineage as the selected star', async () => {
  const page = viewer();
  const a = liveStar('a', 'lead');
  const b = liveStar('b', 'lead');
  liveReply(page, { chats: [liveConstellation('lead', a, b), liveConstellation('other', liveStar('leaf', 'other'))] });
  await page.advance();
  diagramNode(page, 'a').click();
  assert.equal(classOn(diagramNode(page, 'b'), 'live-unrelated'), true);
  page.get('live-inspect-toggle').click();
  page.get('live-branches').querySelectorAll('.live-agent').find(agent => agent.dataset.agentId === 'b').click();
  page.get('live-inspect-toggle').click();
  assert.equal(diagramNode(page, 'b').getAttribute('aria-pressed'), 'true');
  assert.equal(classOn(diagramNode(page, 'b'), 'live-lineage'), true);
  assert.equal(classOn(diagramNode(page, 'a'), 'live-unrelated'), true);
  page.get('live-follow').click();
  assert.equal(classOn(diagramNode(page, 'a'), 'live-unrelated'), false);
  assert.equal(classOn(diagramNode(page, 'b'), 'live-lineage'), false);

  page.get('live-side-skies').querySelector('.live-sky-mini').click();
  assert.equal(diagramNode(page, 'other').getAttribute('aria-pressed'), 'true');
  assert.equal(classOn(diagramNode(page, 'leaf'), 'live-lineage'), true);
  diagramNode(page, 'leaf').click();
  page.get('live-side-skies').querySelector('.live-sky-mini').click();
  assert.equal(diagramNode(page, 'lead').getAttribute('aria-pressed'), 'true');
  assert.equal(classOn(diagramNode(page, 'a'), 'live-unrelated'), false);
});

test('simultaneously observed fresh chains draw only their leaves from already visible solid parents', async () => {
  const page = viewer();
  liveReply(page, { chats: [liveConstellation('lead')] });
  await page.advance();
  const chain = [
    liveStar('a', 'lead', { startedAt: page.timestamp(2500) }),
    liveStar('b', 'a', { startedAt: page.timestamp(3200) }),
    liveStar('c', 'b', { startedAt: page.timestamp(3600) }),
  ];
  liveReply(page, { chats: [liveConstellation('lead', ...chain)] });
  await page.advance(4000);
  for (const parent of ['a', 'b']) assert.equal(classOn(diagramNode(page, parent), 'live-star-birth'), false);
  assert.equal(classOn(diagramNode(page, 'c'), 'live-star-birth'), true);
  const view = page.get('live-space-viewport');
  assert.equal(view.querySelectorAll('.live-birth-trace').length, 1);
  assert.equal(view.querySelectorAll('.live-branch-await').length, 1);
  await page.advance(690);
  assert.equal(view.querySelectorAll('.live-branch-await').length, 0);
});

test('a completing branch folded into overflow flashes its actual fold and leaves finished siblings quiet', async () => {
  const page = viewer();
  const active = liveStar('a', 'lead');
  const pending = liveStar('b', 'a', { status: 'unconfirmed' });
  const finished = liveStar('unrelated', 'lead', { status: 'completed' });
  const siblings = Array.from({ length: 11 }, (_, index) => liveStar('active-' + index, 'lead'));
  liveReply(page, { chats: [liveConstellation('lead', active, pending, finished, ...siblings)] });
  await page.advance();
  assert.ok(diagramNode(page, 'a'));
  const done = { ...active, status: 'completed', completedAt: page.timestamp(3150) };
  liveReply(page, { chats: [liveConstellation('lead', done, pending, finished, ...siblings)] });
  await page.advance(4000);
  const folds = page.get('live-space-viewport').querySelectorAll('.live-space-fold');
  const earlier = folds.find(fold => fold.dataset.fold === '["lead","finished"]');
  const overflow = folds.find(fold => fold.dataset.fold === '["lead","extra"]');
  assert.equal(diagramNode(page, 'a'), undefined);
  assert.match(earlier.textContent, /1 finished agent/);
  assert.equal(classOn(earlier, 'live-settling'), false);
  assert.match(overflow.textContent, /2 more agents/);
  assert.equal(classOn(overflow, 'live-settling'), true);
});



const coverageButton = (page, cause) => page.get('live-coverage-' + cause);
const coveragePanel = (page, cause) => page.get('live-coverage-' + cause + '-panel');
const isExpanded = (page, cause) => coverageButton(page, cause).getAttribute('aria-expanded') === 'true';

function visibleCoverage(page) {
  return ['limited', 'verification', 'status'].filter(cause => !coverageButton(page, cause).hidden)
    .map(cause => [cause, coverageButton(page, cause).textContent]);
}

test('legacy coverage keeps truthful labels and the open fallback through changing observations', async () => {
  const page = viewer();
  const coverage = page.get('live-coverage');
  const fallback = coverageButton(page, 'status');
  assert.equal(coverage.hidden, true);
  const snapshots = [
    [{ activity: 'partial', messages: 'partial', crossChatMessages: 'partial' }, 'Partial coverage'],
    [{ activity: 'partial', messages: 'unavailable', crossChatMessages: 'unreported' }, 'Some coverage unavailable'],
    [{ activity: 'unavailable', messages: 'unavailable', crossChatMessages: 'unavailable' }, 'Coverage unavailable'],
    [{ activity: 'available', messages: 'partial', crossChatMessages: 'unreported' }, 'Some coverage unreported'],
    [{}, 'Coverage unreported'],
  ];
  for (const [index, [evidence, label]] of snapshots.entries()) {
    liveReply(page, { evidence });
    await page.advance(index ? 4000 : 0);
    assert.equal(coverage.hidden, false);
    assert.equal(page.text('live-connection'), 'Connected');
    assert.deepEqual(visibleCoverage(page), [['status', label]]);
    if (index === 1) {
      const message = 'Turn activity evidence is partial. Agent message evidence is unavailable. ' +
        'This collector does not report cross-chat message coverage.';
      assert.equal(coveragePanel(page, 'status').textContent, message);
      assert.equal(page.text('live-evidence-announcement'), message);
    }
    if (!index) fallback.click();
    assert.equal(isExpanded(page, 'status'), true);
  }
  fallback.focus();
  liveReply(page, { evidence: healthy });
  await page.advance(4000);
  assert.equal(coverage.hidden, true);
  assert.equal(isExpanded(page, 'status'), false);
  assert.equal(page.document.activeElement, page.get('live-connection'));
  assert.equal(page.text('live-evidence-announcement'), '');
});

test('coverage keeps the last panel after disconnect and clears it when switching to Demo', async () => {
  const page = viewer();
  const coverage = page.get('live-coverage');
  liveReply(page, { evidence: { ...healthy, messages: 'partial' }, evidenceReasons: { messages: ['verification'] } });
  await page.advance();
  coverageButton(page, 'verification').click();
  page.reply('/api/live', null);
  await page.advance(4000);
  assert.equal(page.text('live-connection'), 'Disconnected');
  assert.equal(coverage.hidden, false);
  assert.equal(isExpanded(page, 'verification'), true);
  assert.equal(coveragePanel(page, 'verification').textContent, 'Some agent messages couldn’t be verified.');
  page.get('demo-view').click();
  assert.equal(page.text('live-connection'), 'Offline demo');
  assert.equal(coverage.hidden, true);
  assert.equal(isExpanded(page, 'verification'), false);
  assert.equal(coveragePanel(page, 'verification').textContent, '');
});

test('coverage buttons show only their own affected sources and keep one panel open', async () => {
  const page = viewer();
  const evidence = { activity: 'partial', messages: 'partial', crossChatMessages: 'partial' };
  const evidenceReasons = { activity: ['limited'], messages: ['verification'], crossChatMessages: ['limited'] };
  liveReply(page, { evidence, evidenceReasons });
  await page.advance();
  assert.deepEqual(visibleCoverage(page), [['limited', 'Limited history'], ['verification', 'Verification issue']]);
  const limited = coverageButton(page, 'limited');
  const verification = coverageButton(page, 'verification');
  for (const cause of ['limited', 'verification']) {
    assert.equal(coverageButton(page, cause).tagName, 'button');
    assert.match(html, new RegExp('aria-controls="live-coverage-' + cause + '-panel"'));
    assert.equal(coveragePanel(page, cause).hidden, true);
  }
  limited.focus();
  limited.click();
  assert.equal(isExpanded(page, 'limited'), true);
  assert.equal(coveragePanel(page, 'limited').textContent, 'The scan reached its limit for turn activity and cross-chat messages.');
  assert.equal(coveragePanel(page, 'verification').hidden, true);
  verification.focus();
  verification.click();
  assert.equal(isExpanded(page, 'limited'), false);
  assert.equal(isExpanded(page, 'verification'), true);
  assert.equal(coveragePanel(page, 'limited').hidden, true);
  assert.equal(coveragePanel(page, 'verification').textContent, 'Some agent messages couldn’t be verified.');

  liveReply(page, { evidence, evidenceReasons });
  await page.advance(4000);
  assert.equal(coverageButton(page, 'verification'), verification);
  assert.equal(isExpanded(page, 'verification'), true);
  assert.equal(page.document.activeElement, verification);
  liveReply(page, { evidence, evidenceReasons: { ...evidenceReasons, crossChatMessages: ['limited', 'verification'] } });
  await page.advance(4000);
  assert.equal(isExpanded(page, 'verification'), true);
  assert.equal(coveragePanel(page, 'verification').textContent, 'Some agent messages and cross-chat messages couldn’t be verified.');
  assert.equal(coveragePanel(page, 'limited').textContent, 'The scan reached its limit for turn activity and cross-chat messages.');
  assert.equal(page.document.activeElement, verification);
  verification.click();
  assert.equal(coveragePanel(page, 'verification').hidden, true);
  assert.equal(isExpanded(page, 'verification'), false);
});

test('an obsolete cause closes on a poll and focus moves without opening another reason', async () => {
  const page = viewer();
  liveReply(page, { evidence: { ...healthy, activity: 'partial', messages: 'partial' },
    evidenceReasons: { activity: ['limited'], messages: ['verification'] } });
  await page.advance();
  coverageButton(page, 'verification').focus();
  coverageButton(page, 'verification').click();
  liveReply(page, { evidence: { ...healthy, activity: 'partial' }, evidenceReasons: { activity: ['limited'] } });
  await page.advance(4000);
  assert.equal(coverageButton(page, 'verification').hidden, true);
  assert.equal(coveragePanel(page, 'verification').hidden, true);
  assert.equal(isExpanded(page, 'limited'), false);
  assert.equal(coveragePanel(page, 'limited').hidden, true);
  assert.equal(page.document.activeElement, coverageButton(page, 'limited'));
  liveReply(page, { evidence: healthy });
  await page.advance(4000);
  assert.equal(page.document.activeElement, page.get('live-connection'));
  assert.equal(page.get('live-coverage').hidden, true);
});

test('unknown and unavailable coverage remain distinct from known reasons', async () => {
  const page = viewer();
  liveReply(page, {
    evidence: { activity: 'partial', messages: 'unavailable', crossChatMessages: 'unreported' },
    evidenceReasons: { activity: ['limited'], messages: ['verification'], crossChatMessages: ['limited'] },
  });
  await page.advance();
  assert.deepEqual(visibleCoverage(page), [
    ['limited', 'Limited history'], ['verification', 'Verification issue'], ['status', 'Some coverage unavailable'],
  ]);
  coverageButton(page, 'status').click();
  assert.equal(coveragePanel(page, 'status').textContent,
    'Agent message evidence is unavailable. This collector does not report cross-chat message coverage.');
  coverageButton(page, 'verification').click();
  assert.equal(coveragePanel(page, 'status').hidden, true);
  assert.equal(coveragePanel(page, 'verification').textContent, 'Some agent messages couldn’t be verified.');
  assert.match(page.text('live-evidence-announcement'), /Agent message evidence is unavailable\. Verification issue\./);
});

test('absent, malformed and inconsistent reasons fall back per source without inferring a cause', async () => {
  const page = viewer();
  const partial = { activity: 'partial', messages: 'partial', crossChatMessages: 'partial' };
  for (const [index, evidenceReasons] of [undefined, null, [], {}, {
    activity: ['limited', 'unexpected'], messages: ['verification', 'verification'], crossChatMessages: 'limited',
  }].entries()) {
    liveReply(page, { evidence: partial, evidenceReasons });
    await page.advance(index ? 4000 : 0);
    assert.deepEqual(visibleCoverage(page), [['status', 'Partial coverage']]);
  }
  liveReply(page, { evidence: partial, messages: null,
    evidenceReasons: { activity: ['limited'], messages: ['verification'], crossChatMessages: [] } });
  await page.advance(4000);
  assert.deepEqual(visibleCoverage(page), [['limited', 'Limited history'], ['status', 'Some coverage unavailable']]);
  assert.equal(coveragePanel(page, 'status').textContent,
    'Agent message evidence is unavailable. Cross-chat message evidence is partial.');
  liveReply(page, { evidence: healthy, evidenceReasons: { activity: ['verification'], messages: ['limited'] } });
  await page.advance(4000);
  assert.equal(page.get('live-coverage').hidden, true);
  assert.equal(page.text('live-evidence-announcement'), '');
});
