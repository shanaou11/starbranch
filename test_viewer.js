const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const { runInNewContext } = require('node:vm');

const html = readFileSync(join(__dirname, 'index.html'), 'utf8');
const script = html.match(/<script>([\s\S]+)<\/script>/)[1];

// Execute the standalone page and its event handlers with a minimal DOM and clock.
function viewer(live = true) {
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
      this.style = { setProperty() {} };
      this.className = '';
      this.classList = {
        add: name => this.setAttribute('class', this.className + ' ' + name),
        toggle() {},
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
    hasAttribute(key) { return this.attributes.has(key); }
    removeAttribute(key) { this.attributes.delete(key); }
    append(...nodes) { this.children.push(...nodes); }
    add(node) { this.append(node); }
    replaceChildren(...nodes) { this.children = nodes; }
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
    focus() { document.activeElement = this; }
    beginElement() {}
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
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    localStorage: { getItem() {}, setItem() {} },
    IntersectionObserver: class { observe() {} disconnect() {} },
    addEventListener() {}, requestAnimationFrame() {}, performance: { now: () => now },
    async fetch(path) {
      calls.push(path);
      const reply = replies.shift();
      if (reply?.path !== path) return { ok: false };
      return { ok: reply.data !== null, json: async () => typeof reply.data === 'function' ? reply.data() : reply.data };
    },
  };
  runInNewContext(script, context);
  return {
    advance, calls, get,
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
  assert.equal(page.get('live-evidence-note').hidden, true);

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
  assert.match(page.text('live-evidence-note'), /Turn activity evidence is unavailable/);
  assert.match(page.text('live-evidence-note'), /Agent message evidence is partial/);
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
  assert.equal(page.get('live-evidence-note').hidden, true);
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
