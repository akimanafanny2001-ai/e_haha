# e_haha

## Customer delivery details

Checkout reuses each customer's account and profile details, lets them review or edit the delivery information, and saves an order-specific snapshot. Apply the database changes from the project root before running the updated checkout:

```powershell
python manage.py migrate
```

## Checkout and payments

Checkout supports MTN MoMo, Airtel Money, Cash on Delivery, and Bank Transfer. Mobile-money methods appear only when configured; if none are configured, customers still have COD. Bank transfer appears after an administrator configures the bank account. Mobile requests use a customer-entered phone number, never ask for a PIN, and are not marked paid until the server verifies the transaction with the provider API. Bank transfers remain pending verification until staff reconcile the reference with the bank statement; screenshots alone are not confirmation.

Administrators can configure bank details and the delivery fee under **Shop → Store payment settings**. The delivery fee is included in the server-calculated order and payment total. Under **Payments**, administrators can confirm COD, approve/reject bank transfer submissions, and record a refund after the actual refund is issued. Refund recording does not call a provider refund API.

Apply migrations before starting the updated app:

```powershell
python manage.py migrate
```

### Local demo

With the development default (`DJANGO_DEBUG=true`) and no explicit `PAYMENT_MODE`, the app uses demo mode so mobile-money choices remain testable without secrets. Demo mode is a development-only simulation: it never contacts a provider or transfers money. In PowerShell, set these in the same terminal used to start Django:

```powershell
$env:DJANGO_DEBUG = "true"
$env:PAYMENT_MODE = "demo"
$env:PAYMENT_DEMO_RESULT = "processing" # or "paid" / "failed" to test that outcome
python manage.py runserver
```

The checkout and payment page label demo transactions as simulated. Do not use demo mode for real orders or deploy it.

### MTN/Airtel sandbox

To send real requests to provider test systems, obtain approved sandbox credentials and test-wallet numbers from MTN/Airtel. Set the credentials in the server environment and restart Django. Do not commit credentials or put them in templates:

```powershell
$env:DJANGO_DEBUG = "true"
$env:PAYMENT_MODE = "sandbox"
$env:MTN_MOMO_SUBSCRIPTION_KEY = "<sandbox subscription key>"
$env:MTN_MOMO_API_USER = "<sandbox API user>"
$env:MTN_MOMO_API_KEY = "<sandbox API key>"
$env:AIRTEL_MONEY_CLIENT_ID = "<sandbox client ID>"
$env:AIRTEL_MONEY_CLIENT_SECRET = "<sandbox client secret>"
python manage.py runserver
```

The sandbox endpoint defaults are MTN `https://sandbox.momodeveloper.mtn.com` and Airtel `https://openapiuat.airtel.africa`. Customers approve a prompt; the status page polls the provider server-to-server. Tests mock provider HTTP calls and do not prove that a merchant account is approved or that a real sandbox wallet transaction succeeded.

### Signed callbacks

The callback routes are `/payment/webhook/mtn_momo/` and `/payment/webhook/airtel_money/`. Set a high-entropy `PAYMENT_WEBHOOK_SECRET`; the endpoint accepts an `X-Payment-Signature` lowercase hexadecimal HMAC-SHA256 of the exact raw JSON body. The body must contain the internal UUID reference (`reference` or provider `externalId`). After validating the signature, Django queries the provider API itself and verifies the transaction reference, amount, and currency before changing status. Replayed events are idempotent.

Configure callbacks over HTTPS only. If a provider does not support this signature header/body format, route its callback through a trusted signing relay or use the authenticated customer status check; do not accept unsigned status fields from a browser or webhook.

### PythonAnywhere live deployment

Real payments require provider production approval, live API credentials, correct account-issued production endpoints, and successful live/sandbox validation. In the PythonAnywhere WSGI configuration, set environment variables **before** calling `get_wsgi_application()`. Keep the WSGI file private and never commit it:

```python
import os

os.environ["DJANGO_DEBUG"] = "false"
os.environ["DJANGO_SECRET_KEY"] = "<long random Django secret>"
os.environ["DJANGO_ALLOWED_HOSTS"] = "<your-account>.pythonanywhere.com"
os.environ["DJANGO_CSRF_TRUSTED_ORIGINS"] = "https://<your-account>.pythonanywhere.com"
os.environ["PAYMENT_MODE"] = "production"
os.environ["PAYMENT_LIVE_ENABLED"] = "true"
os.environ["MTN_MOMO_BASE_URL"] = "<production URL from MTN>"
os.environ["MTN_MOMO_TARGET_ENVIRONMENT"] = "<production target from MTN>"
os.environ["MTN_MOMO_SUBSCRIPTION_KEY"] = "<live subscription key>"
os.environ["MTN_MOMO_API_USER"] = "<live API user>"
os.environ["MTN_MOMO_API_KEY"] = "<live API key>"
os.environ["AIRTEL_MONEY_BASE_URL"] = "<production URL from Airtel>"
os.environ["AIRTEL_MONEY_CLIENT_ID"] = "<live client ID>"
os.environ["AIRTEL_MONEY_CLIENT_SECRET"] = "<live client secret>"
os.environ["PAYMENT_WEBHOOK_SECRET"] = "<independent random webhook secret>"

from django.core.wsgi import get_wsgi_application
application = get_wsgi_application()
```

Set `DJANGO_DEBUG=false`, a secret key, allowed host, and HTTPS trusted origin as shown. Production settings enable secure session/CSRF cookies and HTTPS redirects; live mobile-money mode is rejected unless `DEBUG` is false and `PAYMENT_LIVE_ENABLED=true`. Use the production API URLs issued for your merchant account; do not guess or reuse sandbox URLs. After updating the WSGI file, run `python manage.py migrate` in the PythonAnywhere console and reload the web app.

No additional Python packages are needed for these payment flows.