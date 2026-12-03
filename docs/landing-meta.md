# Landing para Meta Ads

## Catálogo y despliegue

El importador construye el esquema v2: índice `(scian, state, municipality)`,
agregados `preview_counts` y porcentajes de contactos en `catalogue_metadata`.
El Dockerfile ya ejecuta el importador al construir la imagen. En instalaciones
existentes, ejecutar `python scripts/import_directory.py` antes de servir esta
versión. El reemplazo del catálogo es atómico. Si faltan los agregados, el preview
responde 503; no recorre el catálogo completo en una petición.

`GET /api/preview?giro=dentistas&estado=ciudad-de-mexico&municipio=Benito%20Ju%C3%A1rez`
devuelve conteos reales y un máximo de tres muestras fijas. No admite paginación,
selección de IDs ni orden configurable. Solo devuelve nombre, municipio y contactos
enmascarados en Python. No se serializan direcciones, IDs ni contactos originales.
Los conteos indican presencia de texto no vacío; no certifican vigencia del contacto.

`GET /api/preview/meta?estado=09` devuelve opciones de actividad, estado y municipio.
Ambos endpoints tienen cuotas independientes de 20 solicitudes/10 minutos por IP.
MongoDB guarda incrementos atómicos compartidos entre procesos; un índice TTL
elimina los contadores. Si MongoDB falla, el preview responde 503.

Railway identifica el cliente mediante `X-Real-IP` en su borde HTTP:
https://docs.railway.com/networking/public-networking/specs-and-limits
En Railway (`RAILWAY_ENVIRONMENT_ID`) se utiliza ese encabezado por defecto;
fuera de Railway se usa la IP del socket. `PREVIEW_TRUSTED_IP_HEADER` permite
configurar otro borde de confianza o dejar un valor vacío para usar el socket.
No habilitar acceso público por TCP que evite el borde HTTP. En una instalación
con otro proxy, comprobar que reemplace el encabezado del cliente antes de confiar
en él. No se interpreta una cadena arbitraria de `X-Forwarded-For`.

Verificar latencia fría y cacheada en Railway con el catálogo completo. La caché
LRU limita a 1,024 combinaciones por proceso y cambia al reemplazar el catálogo;
los conteos siempre se leen de agregados precalculados. No se promete latencia
medida donde todavía no se ha ejecutado la comprobación.

## Campañas y continuidad

Ejemplo: `/?giro=dentistas&estado=ciudad-de-mexico&utm_source=meta&fbclid=...`.
Editar `config/landing_giros.json` para añadir slugs, etiquetas y códigos SCIAN
exactos (se validan contra el catálogo). El selector también permite una actividad
SCIAN individual. Los giros pueden agrupar varios códigos.

Los parámetros de búsqueda, `utm_*` y `fbclid` acompañan los CTA y el POST de pago.
La búsqueda validada se incorpora a los metadatos de Stripe y a la compra en
MongoDB; el webhook y la confirmación usan el mismo procesamiento. El registro
recupera la búsqueda de la compra, incluso al abrir el enlace firmado del correo
en otro navegador. `/app` aplica las mismas actividades, estado y municipio antes
de ejecutar la búsqueda inicial. La atribución de medición mantiene el control
de consentimiento existente. No se añadieron conversiones nuevas a Meta Pixel.

## Datos pendientes del propietario

- `DIRECTORY_SOURCE_LABEL`: TODO Mario confirma fuente exacta y atribución. Sin
  configurar se muestra un TODO visible; el repositorio solo declara DENUE/INEGI.
- `REFUND_GUARANTEE_ENABLED=false`: TODO Mario confirma garantía y términos.
  Para mostrar badges y cláusula en `/legales`, configurar también
  `REFUND_GUARANTEE_TERMS` con términos aprobados. Habilitar el flag solo no basta.
- `OFFER_DEADLINE`: fecha ISO `YYYY-MM-DD`. Vacía, inválida o vencida oculta mensajes
  de urgencia. La fecha se evalúa en America/Mexico_City.
- `config/testimonials.json`: vacío por defecto. Añadir solo testimonios autorizados
  con `quote`, `name` y `company` opcional. La sección no se renderiza si está vacío.

Las exportaciones existentes son CSV/JSON; Excel abre CSV. El texto del hero
solicitado no agrega un formato XLSX ni modifica el límite de 50,000 registros por
exportación.

## Validación

`PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -v`

Las pruebas de preview usan datos de prueba aislados y servicios de pago simulados;
no crean cobros ni publican cambios. Para probar el endpoint real se requiere el
catálogo v2 y acceso a MongoDB. Medir la latencia y verificar las IP reales desde
el dominio de producción después de desplegar.
