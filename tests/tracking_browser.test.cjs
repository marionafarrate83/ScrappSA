const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { test } = require('node:test');
const source = fs.readFileSync('static/js/tracking.js', 'utf8');
function boot(config = {}, storage = new Map(), blocked = false) {
  const calls = [], listeners = {}, observed = [];
  const form = { valid: true, checkValidity() { return this.valid; }, addEventListener(name, callback) { listeners[name] = callback; } };
  const sandbox = { JSON, Date, Math, crypto: { randomUUID: () => 'unique' },
    navigator: {}, sessionStorage: { getItem: k => storage.get(k), setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k) },
    document: { getElementById(id) { return id === 'precios' ? {} : { textContent: JSON.stringify({ pixelId: 'pixel', debug: false, consent: true, events: [], ...config }) }; },
      createElement: () => ({}), head: { appendChild() { if (blocked) throw Error('blocked'); } }, querySelectorAll: () => [form] },
    IntersectionObserver: class { constructor(fn) { observed.push(fn); } observe() {} disconnect() {} },
    fetch: async () => ({ ok: true, json: async () => ({ granted: false }) }) };
  sandbox.window = sandbox;
  if (!blocked) sandbox.oaiq = (...args) => calls.push(args);
  vm.createContext(sandbox); vm.runInContext(source, sandbox);
  return { sandbox, calls, listeners, form, observed, storage };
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
