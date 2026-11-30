/* Business events stay independent of platform adapters. */
(function () {
  'use strict';
  if (window.ScrapSATracking) return;
  const node = document.getElementById('scrapsa-tracking-config');
  if (!node) return;
  let config;
  try { config = JSON.parse(node.textContent); } catch (_) { return; }
  let consent = config.consent === true;
  const stored = (key) => { try { return sessionStorage.getItem(key); } catch (_) { return null; } };
  const store = (key, value) => { try { sessionStorage.setItem(key, value); } catch (_) {} };
  const newId = () => window.crypto && crypto.randomUUID ? crypto.randomUUID() : Date.now() + '-' + Math.random().toString(16).slice(2);
  const adapters = [];
  function measure(event) {
    if (!consent) return;
    const key = event.id && 'scrapsa-event-' + event.id;
    if (key && stored(key)) return;
    adapters.forEach((adapter) => { try { adapter(event); } catch (_) {} });
    if (key) store(key, '1');
  }
  // Queue initialization and consent before loading the asynchronous SDK.
  try {
    if (!window.oaiq) {
      const q = function () { q.q.push(arguments); };
      q.q = [];
      window.oaiq = q;
      const sdk = document.createElement('script');
      sdk.async = true;
      sdk.src = 'https://bzrcdn.openai.com/sdk/oaiq.min.js';
      document.head.appendChild(sdk);
    }
    window.oaiq('consent', consent);
    window.oaiq('init', { pixelId: config.pixelId, debug: config.debug === true });
    adapters.push((event) => {
      if (event.pixelId && event.pixelId !== config.pixelId) return;
      window.oaiq('measure', event.name, event.data, event.id ? { event_id: event.id } : {});
    });
  } catch (_) { /* Measurement never prevents a checkout or registration. */ }
  window.ScrapSATracking = {
    measure,
    setConsent: async function (granted) {
      // Apply revocation immediately, even if the server is unreachable.
      if (!granted) { consent = false; try { window.oaiq('consent', false); } catch (_) {} }
      try {
        const response = await fetch('/tracking/consent', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ granted: granted === true })
        });
        if (!response.ok) return false;
        consent = (await response.json()).granted === true && navigator.globalPrivacyControl !== true && navigator.doNotTrack !== '1';
        try { window.oaiq('consent', consent); } catch (_) {}
        return true;
      } catch (_) { return false; }
    }
  };
  config.events.forEach((event) => {
    if (event.offer) {
      const offer = document.getElementById('precios');
      if (offer && window.IntersectionObserver) {
        const observer = new IntersectionObserver((entries) => {
          if (entries.some((entry) => entry.isIntersecting)) {
            measure(event); observer.disconnect();
          }
        });
        observer.observe(offer);
      }
    } else {
      measure(event);
      if (event.name === 'order_created') {
        try { sessionStorage.removeItem('scrapsa-checkout-id'); } catch (_) {}
      }
    }
  });
  document.querySelectorAll('form[data-track-checkout]').forEach((form) => {
    form.addEventListener('submit', () => {
      if (!form.checkValidity()) return;
      const id = stored('scrapsa-checkout-id') || 'scrapsa_checkout_' + newId();
      store('scrapsa-checkout-id', id);
      measure({ name: 'checkout_started', data: { type: 'contents' }, id });
    });
  });
})();
