(() => {
  const byId = id => document.getElementById(id);
  const form = byId('preview-form'), giro = byId('preview-giro'), state = byId('preview-state'), municipality = byId('preview-municipality');
  const status = byId('preview-status'), results = byId('preview-results'), button = byId('preview-submit');
  const initial = new URLSearchParams(location.search);
  let controller, municipalityController;
  const fill = (select, items, placeholder) => select.replaceChildren(new Option(placeholder, ''), ...items.map(([value,label]) => new Option(label,value)));
  async function api(url, signal) {
    const response = await fetch(url, {signal});
    const body = await response.json();
    if (!response.ok) throw new Error(body.error || 'No se pudo consultar el directorio.');
    return body;
  }
  function params() {
    const p = new URLSearchParams(location.search);
    for (const [key,value] of [['giro',giro.value],['estado',state.value],['municipio',municipality.value]]) {
      if (value) p.set(key,value); else p.delete(key);
    }
    return p;
  }
  function updateLinks(p) {
    const flow = new URLSearchParams();
    for (const [key,value] of p) if (key.startsWith('utm_') || ['fbclid','giro','estado','municipio'].includes(key)) flow.set(key,value);
    document.querySelectorAll('a[href^="/checkout"]').forEach(a => { a.href = `/checkout?${flow}`; });
  }
  async function municipalities(selected = '') {
    municipalityController?.abort(); municipalityController = new AbortController();
    const current = municipalityController;
    municipality.disabled = true; fill(municipality, [], 'Todos los municipios');
    if (!state.value) return;
    const data = await api(`/api/preview/meta?estado=${encodeURIComponent(state.value)}`, current.signal);
    if (current !== municipalityController) return;
    fill(municipality, data.municipalities.map(n => [n,n]), 'Todos los municipios');
    municipality.value = selected; municipality.disabled = false;
    if (selected && municipality.value !== selected) throw new Error('Selecciona un municipio válido para ese estado.');
  }
  async function search() {
    controller?.abort(); controller = new AbortController();
    const current = controller;
    results.replaceChildren(); byId('preview-unlock').hidden = true;
    status.textContent = 'Buscando empresas…'; results.setAttribute('aria-busy','true'); button.disabled = true;
    const p = params(); history.replaceState(null,'',`?${p}`); updateLinks(p);
    const label = giro.selectedOptions[0].textContent, zone = state.selectedOptions[0].textContent;
    byId('hero-title').textContent = `Todos los ${label} de ${zone}, con teléfono, en Excel.`;
    try {
      const data = await api(`/api/preview?${p}`, current.signal);
      if (current !== controller) return;
      const n = v => Number(v).toLocaleString('es-MX');
      status.textContent = `${n(data.total)} ${data.giro} en ${data.state_name}${municipality.value ? ` · ${municipality.value}` : ''} · ${n(data.with_phone)} con teléfono · ${n(data.with_email)} con email · ${n(data.with_website)} con web`;
      if (!data.total) status.textContent += ' · Prueba otro giro o amplía la zona.';
      for (const row of data.results) {
        const card = document.createElement('article'); card.className = 'preview-card';
        const name = document.createElement('h3'); name.textContent = row.name; card.append(name);
        for (const text of [row.municipality, `Teléfono: ${row.phone || 'No disponible'}`, `Email: ${row.email || 'No disponible'}`, `Web: ${row.website || 'No disponible'}`]) {
          const line = document.createElement('p'); line.textContent = text; card.append(line);
        }
        results.append(card);
      }
      byId('preview-unlock').hidden = !data.total;
    } catch (error) { if (error.name !== 'AbortError') status.textContent = error.message; }
    finally { if (current === controller) { results.setAttribute('aria-busy','false'); button.disabled = false; } }
  }
  form.addEventListener('submit', event => { event.preventDefault(); if (form.reportValidity()) search(); });
  state.addEventListener('change', () => { controller?.abort(); results.replaceChildren(); byId('preview-unlock').hidden = true; status.textContent = ''; municipalities().catch(e => { if (e.name !== 'AbortError') status.textContent = e.message; }); updateLinks(params()); });
  for (const select of [giro, municipality]) select.addEventListener('change', () => { controller?.abort(); button.disabled = false; results.setAttribute('aria-busy','false'); results.replaceChildren(); byId('preview-unlock').hidden = true; status.textContent = ''; updateLinks(params()); });
  (async () => {
    const data = await api('/api/preview/meta');
    fill(giro, data.giros.map(g => [g.value,g.label]), 'Selecciona un giro');
    fill(state, data.states.map(s => [s.st,s.name]), 'Selecciona un estado');
    giro.value = initial.get('giro') || '';
    const slug = v => v.normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase().replace(/[^a-z0-9]+/g,'-').replace(/^-|-$/g,'');
    const found = data.states.find(s => s.st === initial.get('estado') || slug(s.name) === slug(initial.get('estado') || ''));
    state.value = found?.st || ''; button.disabled = false;
    if (state.value) await municipalities(initial.get('municipio') || '');
    if (giro.value && state.value) await search();
    else if (initial.has('giro') || initial.has('estado')) status.textContent = 'Selecciona un giro y estado válidos para ver empresas.';
  })().catch(error => { status.textContent = error.message; });
})();
