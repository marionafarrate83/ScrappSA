/* Business events stay independent of platform adapters. */
(function () {
  'use strict';
  if (window.ScrapSATracking) return;
  const node = document.getElementById('scrapsa-tracking-config');
  if (!node) return;
  let config;
  try { config = JSON.parse(node.textContent); } catch (_) { return; }
  let consent = config.consent === true && navigator.globalPrivacyControl !== true && navigator.doNotTrack !== '1';
  const measurementAllowed = () => consent && navigator.globalPrivacyControl !== true && navigator.doNotTrack !== '1';
  const stored = (key) => { try { return sessionStorage.getItem(key); } catch (_) { return null; } };
  const store = (key, value) => { try { sessionStorage.setItem(key, value); } catch (_) {} };
  const newId = () => window.crypto && crypto.randomUUID ? crypto.randomUUID() : Date.now() + '-' + Math.random().toString(16).slice(2);
  // Synchronous SHA-256 avoids waiting on a promise during form navigation.
  // Inputs are the email already required for checkout; no extra data is collected.
  function sha256(text) {
    const k = [
      0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
      0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
      0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
      0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
      0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
      0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
      0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
      0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2
    ];
    const input = new TextEncoder().encode(text);
    const bytes = new Uint8Array(Math.ceil((input.length + 9) / 64) * 64);
    bytes.set(input); bytes[input.length] = 0x80;
    const view = new DataView(bytes.buffer);
    view.setUint32(bytes.length - 8, Math.floor(input.length / 0x20000000));
    view.setUint32(bytes.length - 4, input.length * 8);
    const h = [0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19];
    const rotate = (x, n) => (x >>> n) | (x << (32 - n));
    const w = new Uint32Array(64);
    for (let offset = 0; offset < bytes.length; offset += 64) {
      for (let i = 0; i < 16; i++) w[i] = view.getUint32(offset + i * 4);
      for (let i = 16; i < 64; i++) {
        const x = w[i - 15], y = w[i - 2];
        w[i] = w[i - 16] + (rotate(x, 7) ^ rotate(x, 18) ^ (x >>> 3)) + w[i - 7] + (rotate(y, 17) ^ rotate(y, 19) ^ (y >>> 10));
      }
      let [a,b,c,d,e,f,g,j] = h;
      for (let i = 0; i < 64; i++) {
        const t1 = (j + (rotate(e,6) ^ rotate(e,11) ^ rotate(e,25)) + ((e & f) ^ (~e & g)) + k[i] + w[i]) | 0;
        const t2 = ((rotate(a,2) ^ rotate(a,13) ^ rotate(a,22)) + ((a & b) ^ (a & c) ^ (b & c))) | 0;
        j=g; g=f; f=e; e=(d+t1)|0; d=c; c=b; b=a; a=(t1+t2)|0;
      }
      [a,b,c,d,e,f,g,j].forEach((value, i) => { h[i] = (h[i] + value) | 0; });
    }
    return h.map(value => (value >>> 0).toString(16).padStart(8, '0')).join('');
  }
  function cleanUser(user) {
    const result = {};
    ['email_sha256', 'external_id_sha256'].forEach((key) => {
      if (user && typeof user[key] === 'string' && /^[a-f0-9]{64}$/.test(user[key])) result[key] = user[key];
    });
    return result;
  }
  let currentUser = consent ? cleanUser(config.user) : {};
  function updateUser(user) {
    if (!measurementAllowed()) return;
    const next = cleanUser(user);
    if (!Object.keys(next).length || JSON.stringify(next) === JSON.stringify(currentUser)) return;
    window.oaiq('init', { pixelId: config.pixelId, user: next });
    currentUser = next;
  }
  const adapters = [];
  function measure(event) {
    if (!measurementAllowed()) return;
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
    const initialization = { pixelId: config.pixelId, debug: config.debug === true };
    if (consent && Object.keys(currentUser).length) initialization.user = currentUser;
    window.oaiq('init', initialization);
    adapters.push((event) => {
      if (event.pixelId && event.pixelId !== config.pixelId) return;
      if (event.user) updateUser(event.user);
      window.oaiq('measure', event.name, event.data, event.id ? { event_id: event.id } : {});
    });
  } catch (_) { /* Measurement never prevents a checkout or registration. */ }
  window.ScrapSATracking = {
    measure,
    setConsent: async function (granted) {
      // Apply revocation immediately, even if the server is unreachable.
      if (!granted) {
        consent = false;
        try { window.oaiq('consent', false); } catch (_) {}
        try { if (window.fbq) window.fbq('consent', 'revoke'); } catch (_) {}
      }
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
      const terms = form.querySelector('input[name="accept_terms"]');
      if (!form.checkValidity() || !terms || !terms.checked) return;
      const id = stored('scrapsa-checkout-id') || 'scrapsa_checkout_' + newId();
      store('scrapsa-checkout-id', id);
      let user;
      if (measurementAllowed()) {
        const field = form.querySelector('input[name="email"]');
        const email = field && field.value.trim().toLowerCase();
        if (email && email.length <= 254 && /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
          try {
            const hash = sha256(email);
            user = hash === currentUser.email_sha256 ? { ...currentUser } : { email_sha256: hash };
          } catch (_) { /* Hashing failure must never block the payment. */ }
        }
      }
      measure({ name: 'checkout_started', data: { type: 'contents' }, id, user });
    });
  });
})();
