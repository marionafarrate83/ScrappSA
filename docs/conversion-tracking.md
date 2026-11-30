# Tracking de conversiones de ScrapSA

Implementación local del 30 de noviembre de 2026. No se ha desplegado ni verificado la recepción real en Ads Manager.

## Problemas corregidos

- Branding inicializaba el píxel, activaba debug siempre y enviaba `contents_viewed` también en páginas internas.
- Cargar checkout contaba como inicio de pago, incluso al recargar o volver de Stripe.
- Se enviaba `subscription_created` para un acceso de pago único.
- No había compra server-to-server, outbox, deduplicación persistente ni registro completado.
- Las UTMs viajaban parcialmente en enlaces, pero no se conservaban en la compra.

No cambia el precio, el diseño, el modelo de pago único ni las funciones de prospección. No se agregan dependencias de producción.

## Flujo y eventos

```mermaid
flowchart TD
    L[Landing] --> P[page_viewed: navegador]
    L --> O[Oferta visible: contents_viewed]
    L --> C[Checkout: page_viewed]
    C --> S[Formulario válido enviado: checkout_started]
    S --> ST[Stripe Checkout]
    ST --> W[Webhook firmado: pago confirmado]
    ST --> R[Retorno: verificación con Stripe]
    W --> F[Procesamiento idempotente compartido]
    R --> F
    F --> DB[MongoDB: compra y outbox en la misma inserción]
    DB --> BG[Worker: order_created por CAPI]
    F --> B[Registro: order_created por píxel]
    BG --> D[Mismo Pixel ID y event ID: deduplicación en OpenAI]
    B --> D
    B --> U[Cuenta insertada correctamente]
    U --> A[Primera carga de la app: registration_completed]
```

| Evento | Disparo | Datos |
| --- | --- | --- |
| `page_viewed` | GET de landing, checkout y registro | `contents` |
| `contents_viewed` | El bloque `#precios` entra al viewport | `contents` |
| `checkout_started` | Envío válido del formulario de pago, una vez por flujo en la pestaña | `contents` |
| `order_created` | Compra pagada de Stripe en modo real | `contents`, `amount_total` entero y moneda en mayúsculas |
| `registration_completed` | Inserción exitosa de la cuenta de una compra real y posterior acceso a la app | `customer_action`, identificador estable |

El evento de inicio representa el envío del formulario hacia Stripe, no la autorización del pago. Un error posterior de Stripe puede dejar un inicio sin compra. Visitar o recargar checkout no lo dispara. El identificador se conserva en `sessionStorage` y se renueva después de la compra.

La app y las páginas administrativas no generan visitas ni eventos comerciales por su uso habitual. Solo la primera carga de la app después del registro recibe el evento pendiente de registro.

## Archivos

Creados:

- `services/conversion_tracking.py`: evento interno `purchase_paid`, adaptador OpenAI, compra idempotente y despacho de la outbox.
- `static/js/tracking.js`: inicialización, consentimiento, adaptadores y eventos del navegador.
- `templates/partials/tracking.html`: configuración serializada mediante `tojson`.
- `.env.example`: variables sin credenciales reales.
- `tests/test_conversion_tracking.py`, `tests/tracking_store.py`, `tests/tracking_browser.test.cjs`: pruebas aisladas y concurrencia.
- `docs/conversion-tracking.md`: operación y validación.

Modificados: `app.py`; `templates/landing.html`, `checkout.html`, `register.html`, `index.html` y `partials/brand_head.html`; pruebas existentes `tests/test_branding.py` y `tests/test_standard_offer.py`.

## Variables en Railway

```dotenv
OPENAI_ADS_PIXEL_ID=L9b1vvZNy7nsAuLZUQDTna
OPENAI_ADS_CONVERSIONS_API_KEY=<clave de Conversions API de la misma cuenta>
OPENAI_ADS_CAPI_ENABLED=true
OPENAI_ADS_DEBUG=false
OPENAI_ADS_CONSENT_REQUIRED=false
APP_BASE_URL=https://scrapsa.app
```

`OPENAI_ADS_CAPI_ENABLED` viene desactivado en `.env.example`. Activarlo requiere una clave **Conversions API**, no una clave de modelos de OpenAI. La clave solo se lee en el backend.

Conservar las variables existentes de Flask, MongoDB, Stripe y correo. `SECRET_KEY` debe ser estable entre despliegues. El acceso a MongoDB debe permitir crear índices.

Si la política aplicable requiere consentimiento afirmativo, configurar `OPENAI_ADS_CONSENT_REQUIRED=true` y conectar el gestor de consentimiento mediante:

```javascript
await window.ScrapSATracking.setConsent(true);  // aceptación
await window.ScrapSATracking.setConsent(false); // revocación
```

No se agregó un banner ni se cambió la interfaz. Sin consentimiento afirmativo, con la opción requerida activada, no se envían eventos. En el modo por defecto se respetan igualmente la cookie de denegación, GPC y DNT. El navegador aplica la revocación inmediatamente; el servidor actualiza el contexto de consentimiento mediante `/tracking/consent`, que exige origen coincidente. Tras aceptar se pueden generar acciones nuevas; los eventos bloqueados no se reproducen.

## Stripe

Configurar el destino de webhook:

`https://scrapsa.app/webhooks/stripe`

Suscribir los eventos:

- `checkout.session.completed`.
- `checkout.session.async_payment_succeeded` para métodos con confirmación posterior.

Guardar el secreto de firma del destino correcto en `STRIPE_WEBHOOK_SECRET`. Usar las credenciales reales de Stripe en producción. Mantener separados destinos y secretos de test y live.

Solo `payment_status=paid` concede una compra confirmada. Los checkouts de prueba pueden seguir probando el acceso existente, pero **no producen eventos de compra ni registro comerciales reales**. Los estados pendientes, cancelados y rechazados no generan `order_created`.

Las sesiones nuevas llevan `tracking_version=1` y un identificador de contexto en metadata. Nunca se añaden la clave de CAPI ni tokens de registro a metadata de tracking.

## MongoDB y cola

`purchases.stripe_session_id` tiene un índice único parcial para valores string. **Antes de desplegar**, revisar duplicados existentes y los permisos de índices. No se borran ni se fusionan compras automáticamente. Si el índice no puede crearse, corregirlo antes de activar el nuevo flujo; se registra una advertencia sin datos personales.

La compra y su evento pendiente se insertan juntos mediante `$setOnInsert`. Un webhook repetido, la página de éxito y su ejecución concurrente conservan el mismo evento. Una compra anterior ya persistida no recibe retroactivamente una conversión. Las sesiones anteriores sin `tracking_version=1` tampoco se envían.

Se guardan importe real, moneda, fecha de confirmación, atribución, modo live y consentimiento. `business_event` conserva el evento de negocio, independiente del esquema OpenAI. `conversion` guarda Pixel ID, payload, event ID, estado, intentos, próxima ejecución, último intento y confirmación HTTP.

Estados: `pending`, `sending`, `sent`, `failed`, `expired`, `suppressed`.

Cada proceso de Gunicorn tiene un worker daemon que intenta un evento cada 15 segundos. MongoDB concede leases atómicas de dos minutos; un reinicio deja el trabajo disponible al expirar la lease. Un proceso que muere después del envío puede causar un reenvío con el mismo ID, deduplicado por OpenAI.

Timeouts: 3 segundos de conexión y 8 de lectura. Hasta 8 intentos, con espera exponencial acotada a una hora. Se reintentan fallos de red, 408, 429 y 5xx; otros errores 4xx quedan en `failed` para revisar configuración. Las leases agotadas se cierran como fallidas. Se conserva la fecha original y se expiran eventos con más de siete días menos diez minutos, dejando un margen frente al máximo de siete días de la API.

Si CAPI está desactivada o no hay clave, los eventos permanecen pendientes sin llamadas externas. Cuando se habilite, se enviarán los pendientes nuevos todavía vigentes. Revisar ese backlog antes de habilitar. No existe un barrido de ventas históricas.

Para inspeccionar sin exponer datos personales:

```javascript
db.purchases.aggregate([
  {$match: {"conversion.status": {$exists: true}}},
  {$group: {_id: "$conversion.status", count: {$sum: 1}}}
])
```

Para un evento concreto, consultar solamente `conversion.event_id`, `conversion.status`, `conversion.attempts`, `conversion.last_http_status`, `conversion.last_attempt_at` y `conversion.sent_at`. No exportar el documento completo a logs.

Después de corregir un error, un operador puede devolver **un evento revisado y aún vigente** de `failed` a `pending`, poner `conversion.attempts=0` y `conversion.next_attempt_at` a la fecha UTC actual. Conservar sin cambios el event ID, el payload y su timestamp. No reactivar eventos revocados o expirados ni crear conversiones de compras antiguas.

## Atribución y privacidad

Los contextos se guardan en `tracking_contexts`; la sesión firmada de Flask solo conserva su identificador. Se conserva el primer contacto y se actualizan los valores no vacíos del último. Los campos ausentes no borran identificadores válidos. Es una política de último valor no vacío por campo, no un modelo de atribución multicanal.

Cada intento de checkout crea una copia de la atribución para Stripe. Visitas posteriores no alteran esa copia. La compra guarda ese snapshot y el worker consulta el contexto de consentimiento actual antes de transmitirlo.

Se conservan las cinco UTMs, `oppref`, y los identificadores existentes `gclid`, `fbclid` y `msclkid`. Solo se envían a OpenAI `oppref` y, si existe, `user.obref` obtenido de `__obref`. También se recupera el `oppref` original de la cookie `__oppref` cuando no está en la URL. Los identificadores de otras plataformas y las UTMs no se añaden al payload OpenAI.

No se envían correos sin hash, contraseñas, tokens de registro ni datos de tarjeta mediante el adaptador. No se incorporó enriquecimiento con correo/teléfono; es opcional y queda pendiente de una decisión de consentimiento y necesidad de matching. No se eliminan integraciones existentes ni se añaden IDs ficticios para otras plataformas.

## OpenAI Ads Manager

La captura aportada muestra creados cinco eventos; eso no verifica que estén llegando.

1. Reutilizar `ChatPixelScrapsa` con el Pixel ID configurado.
2. Mantener los eventos base exactos `page_viewed`, `contents_viewed`, `checkout_started`, `order_created` y `registration_completed`.
3. Usar `order_created` como conversión de venta y asociar esa configuración a la campaña correspondiente. Una campaña de clics puede reportar compras; no cambiar su objetivo a ciegas. Las campañas optimizadas para conversiones eligen su evento al crearse.
4. Dejar de utilizar `subscription_created` como objetivo de ScrapSA; el código ya no lo envía. No se modificaron campañas ni eventos desde esta implementación.
5. Obtener la clave CAPI desde la configuración de conversiones de la misma cuenta y colocarla solo en Railway.

La API usa `POST https://bzr.openai.com/v1/events?pid=...`, autenticación Bearer y el esquema documentado. La compra compartida usa el mismo Pixel ID, nombre `order_created` e identificador en píxel y CAPI. OpenAI deduplica esos eventos.

## Validación sin cargos reales de prueba

1. Ejecutar la suite local indicada abajo. Todas las llamadas de Stripe, correo, MongoDB y CAPI en los escenarios automatizados están simuladas.
2. Revisar índices y configuración en un entorno de staging separado. Verificar que un checkout Stripe test no se cuente como venta real.
3. Para comprobar autenticación/esquema de CAPI con credenciales autorizadas, usar el mecanismo oficial `validate_only=true`; no guarda eventos ni aparece en Event Stream. No enviar una compra ficticia con `validate_only=false` al píxel real.
4. Después de un despliegue autorizado, usar Ads Manager → Conversiones → Fuente de datos → menú del píxel → Test. Abrir la landing y comprobar `page_viewed`; desplazar hasta precios para `contents_viewed`.
5. En checkout, cargar y recargar no debe generar `checkout_started`. Enviar el formulario válido debe generarlo una vez. Revisar Console/Network para bloqueos del SDK sin registrar datos privados.
6. En la siguiente compra real legítima, verificar webhook `paid`, importe y moneda en MongoDB, outbox `sent` y el evento `order_created` recibido en Ads Manager. No es necesario generar un cargo real solo para probar.
7. Confirmar que el retorno comparte el event ID; recargar no debe crear otra compra ni otro ID. Completar el registro debe enviar `registration_completed`; mostrar o rechazar el formulario no.
8. Revisar Event Stream poco después: `pixel_sdk` identifica navegador y `server_to_server` identifica CAPI. Una respuesta HTTP exitosa del servidor no sustituye esa verificación de recepción/atribución.
9. Con consentimiento denegado, probar ausencia de medidas y que una conversión pendiente se suprima antes del envío. Revisar también GPC/DNT.

Los eventos etiquetados Test del píxel pueden seguir contando en analítica normal, según la documentación. No usarlos para generar ventas sintéticas. ROAS y atribución deben validarse con los reportes de campañas y compras legítimas, no solo con Event Stream.

## Pruebas y límites

```bash
.venv/bin/python -m unittest discover -s tests
node --test tests/tracking_browser.test.cjs
node --check static/js/tracking.js
git diff --check
```

**Resultado local: 51 pruebas Python y 8 pruebas JavaScript aprobadas.** También pasaron la comprobación de sintaxis y `git diff --check`. El entorno local muestra una advertencia preexistente de urllib3/LibreSSL; no impidió las pruebas.

Las pruebas cubren landing y oferta, checkout, pagos exitosos/pendientes/rechazados/cancelados, webhook sin retorno, pagos asíncronos, firma inválida, recargas, concurrencia y duplicados, importes/moneda, atribución, consentimiento, test/live, registro válido/inválido, timeout, reintentos, lease, expiración y falta de credenciales. Se usan un doble Mongo con lock y un DOM simulado: no equivalen a una prueba de integración contra MongoDB real, Stripe y el SDK remoto.

Límites operativos:

- La recepción real de eventos y la atribución a campañas siguen sin verificar hasta el despliegue y configuración externos.
- `sent` significa aceptación HTTP de CAPI, no que una campaña haya recibido atribución.
- La compra puede llegar por CAPI sin retorno del cliente; el registro completado sigue siendo un evento de navegador y puede perderse por bloqueadores.
- La entrega de acceso no espera a OpenAI. Una caída de MongoDB sí afecta el sistema de compras, como antes; no se puede garantizar idempotencia sin persistencia disponible.
- Si falla la persistencia de atribución en checkout, se permite pagar sin tracking para no impedir la compra. Sin evidencia de consentimiento guardada no se envía la conversión.
- La revocación necesita alcanzar el backend para detener envíos pendientes; no puede retirar eventos ya enviados ni sincronizar preferencias de otro dispositivo sin un sistema adicional.
- Confirmar la política de consentimiento y conectar el gestor existente antes de activar medición en mercados que requieren opt-in. Definir también la retención de `tracking_contexts` según la política del negocio.
- Para un volumen mayor al actual, mover el dispatcher a un servicio worker dedicado y ajustar el tamaño del lote. El protocolo de lease y los IDs permiten mantener la misma cola.
- No se desplegó, no se hicieron cargos y no se usaron credenciales reales en estas pruebas.

## Referencias oficiales consultadas

- [Measurement Pixel](https://developers.openai.com/ads/measurement-pixel): carga, consentimiento, cookies, eventos y pruebas.
- [Conversions API](https://developers.openai.com/ads/conversions-api): endpoint, Bearer, campos, referencias y deduplicación.
- [Supported Events](https://developers.openai.com/ads/supported-events): nombres, tipos y unidades monetarias menores.
- [Conversion Tracking](https://developers.openai.com/ads/conversion-tracking): configuración, validación, monitoreo y asociación a campañas.
- [Troubleshooting](https://developers.openai.com/ads/troubleshooting): comprobaciones de configuración y entrega.
