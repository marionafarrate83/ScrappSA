const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { createHash } = require('node:crypto');
const { test } = require('node:test');
const source = fs.readFileSync('static/js/tracking.js', 'utf8');
function boot(config = {}, storage = new Map(), blocked = false, navigator = {}) {
  const calls = [], listeners = {}, observed = [];
  const terms = { checked: true }, email = { value: '' };
  const form = { valid: true, checkValidity() { return this.valid; }, addEventListener(name, callback) { listeners[name] = callback; },
    querySelector(selector) { return selector.includes('accept_terms') ? terms : email; } };
  const sandbox = { JSON, Date, Math, TextEncoder, crypto: { randomUUID: () => 'unique' },
    navigator, sessionStorage: { getItem: k => storage.get(k), setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k) },
    document: { getElementById(id) { return id === 'precios' ? {} : { textContent: JSON.stringify({ pixelId: 'pixel', debug: false, consent: true, events: [], ...config }) }; },
      createElement: () => ({}), head: { appendChild() { if (blocked) throw Error('blocked'); } }, querySelectorAll: () => [form] },
    IntersectionObserver: class { constructor(fn) { observed.push(fn); } observe() {} disconnect() {} },
    fetch: async () => ({ ok: true, json: async () => ({ granted: false }) }) };
  sandbox.window = sandbox;
  if (!blocked) sandbox.oaiq = (...args) => calls.push(args);
  vm.createContext(sandbox); vm.runInContext(source, sandbox);
  return { sandbox, calls, listeners, form, observed, storage, terms, email };
}
const event = { name: 'order_created', data: { type: 'contents', amount: 52000, currency: 'MXN' }, id: 'order-1' };
test('consent precedes initialization; initialization occurs once', () => {
  const b = boot(); vm.runInContext(source, b.sandbox);
  assert.deepEqual(b.calls.map(c => c[0]), ['consent', 'init']);
});
test('pricing event waits until offer is visible', () => {
  const b = boot({ events: [{ name: 'contents_viewed', data: { type: 'contents' }, offer: true }] });
  assert.equal(b.calls.filter(c => c[0] === 'measure').length, 0);
  b.observed[0]([{ isIntersecting: true }]);
  assert.equal(b.calls.filter(c => c[1] === 'contents_viewed').length, 1);
});
test('checkout fires on valid submit once across reload and Stripe return', () => {
  const b = boot(); b.form.valid = false; b.listeners.submit();
  assert.equal(b.calls.length, 2);
  b.form.valid = true; b.listeners.submit(); b.listeners.submit();
  assert.equal(b.calls.filter(c => c[1] === 'checkout_started').length, 1);
  const next = boot({}, b.storage); next.listeners.submit();
  assert.equal(next.calls.filter(c => c[1] === 'checkout_started').length, 0);
});
test('order reload uses stable id and is locally deduplicated', () => {
  const b = boot({ events: [event] });
  assert.equal(b.calls.filter(c => c[1] === 'order_created').length, 1);
  assert.equal(b.calls[2][3].event_id, 'order-1');
  const next = boot({ events: [event] }, b.storage);
  assert.equal(next.calls.filter(c => c[1] === 'order_created').length, 0);
});
test('consent denial prevents measurement and event persistence', () => {
  const b = boot({ consent: false, events: [event] }); b.listeners.submit();
  assert.equal(b.calls.filter(c => c[0] === 'measure').length, 0);
  assert.equal(b.storage.has('scrapsa-event-order-1'), false);
});
test('blocked SDK and unavailable storage do not prevent checkout handler', () => {
  const b = boot({ events: [event] }, new Map(), true);
  b.sandbox.sessionStorage.getItem = () => { throw Error('storage blocked'); };
  b.sandbox.sessionStorage.setItem = () => { throw Error('storage blocked'); };
  assert.doesNotThrow(() => b.listeners.submit());
});
test('API key and credentials never appear in browser config or asset', () => {
  assert.equal(source.includes('CONVERSIONS_API_KEY'), false);
  assert.equal(source.includes('Authorization'), false);
});
test('revocation stops subsequent events immediately', async () => {
  const b = boot(); await b.sandbox.ScrapSATracking.setConsent(false);
  b.sandbox.ScrapSATracking.measure(event);
  assert.equal(b.calls.filter(c => c[0] === 'measure').length, 0);
});

const digest = value => createHash('sha256').update(value, 'utf8').digest('hex');
test('initial identity is hashed, whitelisted and sent before each of the five events', () => {
  const user = { email_sha256: digest('ana@example.com'), external_id_sha256: digest('Customer-A') };
  const events = ['page_viewed', 'contents_viewed', 'checkout_started', 'order_created', 'registration_completed'];
  for (const name of events) {
    const b = boot({ user: { ...user, email: 'never-send@example.com', customer_id: 'never-send' },
      events: [{ name, data: { type: name === 'registration_completed' ? 'customer_action' : 'contents' } }] });
    assert.equal(JSON.stringify(b.calls[1][1].user), JSON.stringify(user));
    assert.equal(b.calls[2][0], 'measure');
    assert.equal(b.calls[2][1], name);
    assert.equal(JSON.stringify(b.calls).includes('never-send'), false);
    assert.equal(JSON.stringify(b.calls[2]).includes('email_sha256'), false);
  }
});
test('checkout hashes normalized UTF-8 email synchronously before measuring without intercepting payment', () => {
  for (const raw of ['  ANA@Example.COM  ', 'josé@example.com', 'a'.repeat(80) + '@example.com', 'İ@example.com']) {
    const b = boot(); b.email.value = raw;
    let intercepted = false;
    b.listeners.submit({ preventDefault() { intercepted = true; } });
    const init = b.calls.find((c, i) => i > 1 && c[0] === 'init');
    assert.equal(init[1].pixelId, 'pixel');
    assert.equal(init[1].user.email_sha256, digest(raw.trim().toLowerCase()));
    assert.equal(b.calls.indexOf(init) < b.calls.findIndex(c => c[1] === 'checkout_started'), true);
    assert.equal(b.calls.filter(c => c[0] === 'measure').length, 1);
    assert.equal(JSON.stringify(b.calls).includes(raw), false);
    assert.equal(intercepted, false);
  }
});
test('checkout needs accepted terms and valid email before identifying', () => {
  const b = boot(); b.email.value = 'ana@example.com'; b.terms.checked = false;
  b.listeners.submit(); assert.equal(b.calls.length, 2);
  b.terms.checked = true; b.email.value = 'invalid'; b.listeners.submit();
  assert.equal(b.calls.filter(c => c[0] === 'init').length, 1);
});
test('changed checkout email is never paired with a different customer external ID', () => {
  const user = { email_sha256: digest('first@example.com'), external_id_sha256: digest('Customer-A') };
  const b = boot({ user }); b.email.value = 'second@example.com'; b.listeners.submit();
  const update = b.calls.filter(c => c[0] === 'init').at(-1)[1].user;
  assert.equal(update.email_sha256, digest('second@example.com'));
  assert.equal(update.external_id_sha256, undefined);
});
test('event-specific purchase/registration identity updates init before measure with the same event ID', () => {
  const user = { email_sha256: digest('ana@example.com'), external_id_sha256: digest('Customer-A') };
  const b = boot(); b.sandbox.ScrapSATracking.measure({ ...event, user });
  assert.equal(b.calls[2][0], 'init');
  assert.equal(b.calls[2][1].user.external_id_sha256, user.external_id_sha256);
  assert.equal(b.calls[3][0], 'measure');
  assert.equal(b.calls[3][3].event_id, 'order-1');
});
test('denied consent, DNT and GPC never transmit identifiers', () => {
  for (const signal of ['denied', 'DNT', 'GPC']) {
    const user = { email_sha256: digest('ana@example.com'), external_id_sha256: digest('Customer-A') };
    const privacy = signal === 'DNT' ? { doNotTrack: '1' } : signal === 'GPC' ? { globalPrivacyControl: true } : {};
    const b = boot({ consent: signal !== 'denied', user }, new Map(), false, privacy);
    b.email.value = 'ana@example.com';
    if (signal === 'DNT') b.sandbox.navigator.doNotTrack = '1';
    if (signal === 'GPC') b.sandbox.navigator.globalPrivacyControl = true;
    b.listeners.submit();
    b.sandbox.ScrapSATracking.measure({ ...event, user });
    assert.equal(JSON.stringify(b.calls).includes('sha256'), false);
    assert.equal(b.calls.filter(c => c[0] === 'measure').length, 0);
  }
});
test('missing TextEncoder does not block payment or send raw identifiers', () => {
  const b = boot(); b.sandbox.TextEncoder = undefined; b.email.value = 'ana@example.com';
  assert.doesNotThrow(() => b.listeners.submit());
  assert.equal(JSON.stringify(b.calls).includes('ana@example.com'), false);
});
