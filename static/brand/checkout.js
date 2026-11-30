(function () {
  'use strict';
  const terms = document.getElementById('accept-terms');
  const pay = document.getElementById('checkout-pay');
  if (!terms || !pay) return;
  const update = () => { pay.disabled = !terms.checked || pay.dataset.paymentAvailable !== 'true'; };
  terms.addEventListener('change', update);
  window.addEventListener('pageshow', update);
  update();
})();
