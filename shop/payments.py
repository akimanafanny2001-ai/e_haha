import base64
import hashlib
import hmac
import json
import re
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .models import Order, Payment, PaymentStatusHistory, Product


class PaymentConfigurationError(Exception):
    pass


class PaymentGatewayError(Exception):
    pass


class PaymentProviderUnavailable(Exception):
    pass


class PaymentTransitionError(Exception):
    pass


def _setting(name):
    return getattr(settings, name, '').strip()


def validate_payment_configuration(method):
    if method in ('cash_on_delivery', 'bank_transfer'):
        return
    if method not in ('mtn_momo', 'airtel_money'):
        raise PaymentConfigurationError('Select a supported payment method.')

    mode = _setting('PAYMENT_MODE') or 'sandbox'
    if mode == 'demo':
        if not settings.DEBUG:
            raise PaymentConfigurationError('Demo payments are only available in development.')
        return
    if mode not in ('sandbox', 'production'):
        raise PaymentConfigurationError('Payment mode must be sandbox, production, or demo.')
    if mode == 'production' and (
        settings.DEBUG or not getattr(settings, 'PAYMENT_LIVE_ENABLED', False)
    ):
        raise PaymentConfigurationError(
            'Live payments require DEBUG=false and PAYMENT_LIVE_ENABLED=true.'
        )

    if method == 'mtn_momo':
        required = (
            'MTN_MOMO_SUBSCRIPTION_KEY',
            'MTN_MOMO_API_USER',
            'MTN_MOMO_API_KEY',
            'MTN_MOMO_BASE_URL',
            'MTN_MOMO_TARGET_ENVIRONMENT',
        )
    else:
        required = (
            'AIRTEL_MONEY_CLIENT_ID',
            'AIRTEL_MONEY_CLIENT_SECRET',
            'AIRTEL_MONEY_BASE_URL',
        )
    if any(not _setting(name) for name in required):
        raise PaymentConfigurationError(
            'This mobile-money method is not configured. Choose Cash on delivery or contact support.'
        )
    base_url_name = (
        'MTN_MOMO_BASE_URL' if method == 'mtn_momo' else 'AIRTEL_MONEY_BASE_URL'
    )
    if not _setting(base_url_name).startswith('https://'):
        raise PaymentConfigurationError('Payment providers must use HTTPS.')


def is_payment_method_configured(method):
    try:
        validate_payment_configuration(method)
    except PaymentConfigurationError:
        return False
    return True


def is_payment_demo_mode():
    return (_setting('PAYMENT_MODE') or 'sandbox') == 'demo' and settings.DEBUG


def is_payment_sandbox_mode():
    return (_setting('PAYMENT_MODE') or 'sandbox') == 'sandbox'


def normalize_rwanda_phone(phone):
    digits = re.sub(r'\D', '', phone or '')
    if digits.startswith('250'):
        national_number = digits[3:]
    elif digits.startswith('0'):
        national_number = digits[1:]
    else:
        national_number = digits
    if len(national_number) != 9 or not national_number.startswith('7'):
        raise PaymentConfigurationError(
            'Enter a valid Rwanda mobile number, such as 0781234567.'
        )
    return f'250{national_number}', national_number


def _json_request(method, url, headers=None, payload=None):
    request_headers = {'Accept': 'application/json'}
    request_headers.update(headers or {})
    body = json.dumps(payload).encode('utf-8') if payload is not None else None
    request = urllib.request.Request(
        url,
        data=body,
        headers=request_headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            response_body = response.read()
            status_code = response.status
    except urllib.error.HTTPError as error:
        if 400 <= error.code < 500 and error.code not in (408, 409, 425, 429):
            raise PaymentGatewayError(
                'The payment provider rejected the request. Check the payment details and try again.'
            ) from error
        raise PaymentProviderUnavailable(
            'The payment provider is temporarily unavailable.'
        ) from error
    except (urllib.error.URLError, TimeoutError) as error:
        raise PaymentProviderUnavailable(
            'The payment provider could not be reached. Check the payment status before retrying.'
        ) from error

    if not response_body:
        return status_code, {}
    try:
        response_data = json.loads(response_body.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise PaymentProviderUnavailable(
            'The payment provider returned an unreadable response.'
        ) from error
    if not isinstance(response_data, dict):
        raise PaymentProviderUnavailable(
            'The payment provider returned an unexpected response.'
        )
    return status_code, response_data


def _provider_base_url(name):
    base_url = _setting(name).rstrip('/')
    if not base_url.startswith('https://'):
        raise PaymentConfigurationError('Payment providers must use HTTPS.')
    return base_url


def _amount_for_gateway(amount):
    amount = Decimal(amount)
    if amount <= 0 or amount != amount.to_integral_value():
        raise PaymentConfigurationError(
            'Mobile-money payments must use a positive whole-number RWF amount.'
        )
    return int(amount)


def validate_payment_request(method, amount, phone):
    validate_payment_configuration(method)
    if method in ('mtn_momo', 'airtel_money'):
        normalize_rwanda_phone(phone)
        _amount_for_gateway(amount)


def verify_webhook_signature(payload, signature):
    secret = getattr(settings, 'PAYMENT_WEBHOOK_SECRET', '')
    if not secret or not signature:
        return False
    expected = hmac.new(
        secret.encode('utf-8'),
        payload,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


def record_initial_payment_status(payment, source='checkout', note=''):
    PaymentStatusHistory.objects.create(
        payment=payment,
        old_status='',
        new_status=payment.status,
        source=source,
        note=note,
    )


def transition_payment(payment, new_status, changed_by=None, source='system', note=''):
    allowed_transitions = {
        'pending': {'processing', 'paid', 'failed', 'cancelled', 'pending_verification'},
        'processing': {'paid', 'failed', 'cancelled'},
        'pending_verification': {'paid', 'failed', 'cancelled'},
        'paid': {'refunded'},
        'failed': set(),
        'cancelled': set(),
        'refunded': set(),
    }

    with transaction.atomic():
        payment = Payment.objects.select_for_update().select_related('order').get(pk=payment.pk)
        if payment.status == new_status:
            return payment, False
        if new_status not in allowed_transitions.get(payment.status, set()):
            raise PaymentTransitionError(
                f'Cannot change payment from {payment.status} to {new_status}.'
            )

        old_status = payment.status
        payment.status = new_status
        payment.save(update_fields=['status', 'paid_at', 'updated_at'])

        order = Order.objects.select_for_update().get(pk=payment.order_id)
        if new_status == 'paid' and order.status == 'pending':
            order.status = 'processing'
            order.save(update_fields=['status'])
        elif new_status in ('failed', 'cancelled') and order.status != 'cancelled':
            order.status = 'cancelled'
            order.save(update_fields=['status'])
            for item in order.items.all():
                if item.product_id:
                    Product.objects.filter(pk=item.product_id).update(
                        stock=F('stock') + item.quantity,
                        updated_at=timezone.now(),
                    )

        PaymentStatusHistory.objects.create(
            payment=payment,
            old_status=old_status,
            new_status=new_status,
            changed_by=changed_by,
            source=source,
            note=note,
        )
        return payment, True


def _mtn_token():
    credentials = f"{_setting('MTN_MOMO_API_USER')}:{_setting('MTN_MOMO_API_KEY')}"
    encoded_credentials = base64.b64encode(credentials.encode('utf-8')).decode('ascii')
    _, response = _json_request(
        'POST',
        f"{_provider_base_url('MTN_MOMO_BASE_URL')}/collection/token/",
        {
            'Authorization': f'Basic {encoded_credentials}',
            'Ocp-Apim-Subscription-Key': _setting('MTN_MOMO_SUBSCRIPTION_KEY'),
        },
    )
    access_token = response.get('access_token')
    if not access_token:
        raise PaymentProviderUnavailable('MTN MoMo did not return an access token.')
    return access_token


def _airtel_token():
    _, response = _json_request(
        'POST',
        f"{_provider_base_url('AIRTEL_MONEY_BASE_URL')}/auth/oauth2/token",
        {'Content-Type': 'application/json'},
        {
            'client_id': _setting('AIRTEL_MONEY_CLIENT_ID'),
            'client_secret': _setting('AIRTEL_MONEY_CLIENT_SECRET'),
            'grant_type': 'client_credentials',
        },
    )
    access_token = response.get('access_token')
    if not access_token:
        raise PaymentProviderUnavailable('Airtel Money did not return an access token.')
    return access_token


def initiate_mobile_payment(payment, phone):
    validate_payment_configuration(payment.method)
    international_phone, national_phone = normalize_rwanda_phone(phone)
    amount = _amount_for_gateway(payment.amount)
    reference = payment.reference.hex

    if is_payment_demo_mode():
        return f'demo-{reference}'

    if payment.method == 'mtn_momo':
        token = _mtn_token()
        status_code, _ = _json_request(
            'POST',
            f"{_provider_base_url('MTN_MOMO_BASE_URL')}/collection/v1_0/requesttopay",
            {
                'Authorization': f'Bearer {token}',
                'Content-Type': 'application/json',
                'X-Reference-Id': str(payment.reference),
                'X-Target-Environment': _setting('MTN_MOMO_TARGET_ENVIRONMENT'),
                'Ocp-Apim-Subscription-Key': _setting('MTN_MOMO_SUBSCRIPTION_KEY'),
            },
            {
                'amount': str(amount),
                'currency': 'RWF',
                'externalId': reference,
                'payer': {
                    'partyIdType': 'MSISDN',
                    'partyId': international_phone,
                },
                'payerMessage': f'Payment for order {payment.order_id}',
                'payeeNote': f'e_haha order {payment.order_id}',
            },
        )
        if status_code not in (200, 202):
            raise PaymentProviderUnavailable('MTN MoMo did not accept the payment request.')
        return str(payment.reference)

    token = _airtel_token()
    status_code, response = _json_request(
        'POST',
        f"{_provider_base_url('AIRTEL_MONEY_BASE_URL')}/merchant/v1/payments/",
        {
            'Authorization': f'Bearer {token}',
            'Content-Type': 'application/json',
            'X-Country': 'RW',
            'X-Currency': 'RWF',
        },
        {
            'reference': f'e_haha order {payment.order_id}',
            'subscriber': {
                'country': 'RW',
                'currency': 'RWF',
                'msisdn': national_phone,
            },
            'transaction': {
                'amount': amount,
                'country': 'RW',
                'currency': 'RWF',
                'id': reference,
            },
        },
    )
    if status_code not in (200, 202):
        raise PaymentProviderUnavailable('Airtel Money did not accept the payment request.')
    response_data = response.get('data')
    transaction = response_data.get('transaction', {}) if isinstance(response_data, dict) else {}
    if not isinstance(transaction, dict):
        raise PaymentProviderUnavailable('Airtel Money returned no payment reference.')
    provider_reference = transaction.get('id')
    if provider_reference and str(provider_reference) != reference:
        raise PaymentProviderUnavailable('Airtel Money returned a different payment reference.')
    return reference


def _check_amount(actual_amount, expected_amount):
    try:
        amount_matches = (
            actual_amount is not None
            and Decimal(str(actual_amount)) == Decimal(expected_amount)
        )
    except (InvalidOperation, TypeError, ValueError):
        amount_matches = False
    if not amount_matches:
        raise PaymentProviderUnavailable(
            'The provider transaction amount did not match the order.'
        )


def get_mobile_payment_status(payment):
    validate_payment_configuration(payment.method)
    if is_payment_demo_mode():
        result = getattr(settings, 'PAYMENT_DEMO_RESULT', 'processing').lower()
        if result == 'paid':
            return 'paid'
        if result == 'failed':
            return 'failed'
        return 'processing'

    if payment.method == 'mtn_momo':
        token = _mtn_token()
        _, response = _json_request(
            'GET',
            f"{_provider_base_url('MTN_MOMO_BASE_URL')}/collection/v1_0/requesttopay/{payment.provider_transaction_id}",
            {
                'Authorization': f'Bearer {token}',
                'X-Target-Environment': _setting('MTN_MOMO_TARGET_ENVIRONMENT'),
                'Ocp-Apim-Subscription-Key': _setting('MTN_MOMO_SUBSCRIPTION_KEY'),
            },
        )
        if response.get('externalId') != payment.reference.hex:
            raise PaymentProviderUnavailable('MTN MoMo transaction reference did not match.')
        _check_amount(response.get('amount'), payment.amount)
        if response.get('currency') != 'RWF':
            raise PaymentProviderUnavailable('MTN MoMo transaction currency did not match.')
        status = str(response.get('status', '')).upper()
        if status == 'SUCCESSFUL':
            return 'paid'
        if status == 'FAILED':
            return 'failed'
        return 'processing'

    token = _airtel_token()
    _, response = _json_request(
        'GET',
        f"{_provider_base_url('AIRTEL_MONEY_BASE_URL')}/standard/v1/payments/{payment.provider_transaction_id}",
        {
            'Authorization': f'Bearer {token}',
            'X-Country': 'RW',
            'X-Currency': 'RWF',
        },
    )
    response_data = response.get('data')
    transaction = response_data.get('transaction') if isinstance(response_data, dict) else None
    if not isinstance(transaction, dict):
        raise PaymentProviderUnavailable('Airtel Money returned no transaction status.')
    if str(transaction.get('id', '')) != payment.provider_transaction_id:
        raise PaymentProviderUnavailable('Airtel Money transaction reference did not match.')
    _check_amount(transaction.get('amount'), payment.amount)
    if transaction.get('currency') and transaction['currency'] != 'RWF':
        raise PaymentProviderUnavailable('Airtel Money transaction currency did not match.')
    status = str(transaction.get('status', '')).upper()
    if status in ('TS', 'SUCCESS', 'SUCCESSFUL'):
        return 'paid'
    if status in ('TF', 'TE', 'FAILED', 'FAILURE'):
        return 'failed'
    return 'processing'
