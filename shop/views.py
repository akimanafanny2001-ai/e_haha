from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth import login, logout, authenticate
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.http import JsonResponse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST
from decimal import Decimal
import json
import uuid

from .models import (
    Category,
    CustomerProfile,
    HomepageImage,
    Order,
    OrderItem,
    Payment,
    Product,
    StorePaymentSettings,
)
from .forms import RegisterForm, LoginForm, CheckoutForm, PaymentMethodForm, ProfileForm
from .payments import (
    PaymentConfigurationError,
    PaymentGatewayError,
    PaymentProviderUnavailable,
    PaymentTransitionError,
    get_mobile_payment_status,
    initiate_mobile_payment,
    is_payment_demo_mode,
    is_payment_sandbox_mode,
    record_initial_payment_status,
    transition_payment,
    validate_payment_request,
    verify_webhook_signature,
)


def home(request):
    categories = Category.objects.all()
    featured_products = Product.objects.filter(is_available=True, is_featured=True)[:8]
    latest_products = Product.objects.filter(is_available=True)[:8]
    hero_products = Product.objects.filter(
        is_available=True,
        image__isnull=False,
    ).exclude(image='')[:4]
    homepage_images = HomepageImage.objects.filter(is_active=True)[:4]
    return render(request, 'shop/home.html', {
        'categories': categories,
        'featured_products': featured_products,
        'latest_products': latest_products,
        'hero_products': hero_products,
        'homepage_images': homepage_images,
    })


def product_list(request):
    category_slug = request.GET.get('category')
    search = request.GET.get('q', '')
    sort = request.GET.get('sort', '-created_at')

    products = Product.objects.filter(is_available=True)
    categories = Category.objects.all()
    active_category = None

    if category_slug:
        active_category = get_object_or_404(Category, slug=category_slug)
        products = products.filter(category=active_category)

    if search:
        products = products.filter(Q(name__icontains=search) | Q(description__icontains=search))

    allowed_sorts = {'price', '-price', 'name', '-name', '-created_at'}
    if sort in allowed_sorts:
        products = products.order_by(sort)

    return render(request, 'shop/product_list.html', {
        'products': products,
        'categories': categories,
        'active_category': active_category,
        'search': search,
        'sort': sort,
    })


def category_detail(request, slug):
    category = get_object_or_404(Category, slug=slug)
    products = category.products.filter(is_available=True)
    return render(request, 'shop/category_detail.html', {
        'category': category,
        'products': products,
    })


def product_detail(request, slug):
    product = get_object_or_404(Product, slug=slug, is_available=True)
    related = Product.objects.filter(category=product.category, is_available=True).exclude(id=product.id)[:4]
    return render(request, 'shop/product_detail.html', {
        'product': product,
        'related_products': related,
    })


# ---------- CART (session based) ----------
def _get_cart(request):
    cart = request.session.setdefault('cart', {})
    cleaned = {}
    for pid, qty in cart.items():
        try:
            pid_int = int(pid)
            qty_int = int(qty)
        except (TypeError, ValueError):
            continue
        if pid_int > 0 and qty_int > 0:
            cleaned[str(pid_int)] = qty_int
    if cleaned != cart:
        request.session['cart'] = cleaned
        request.session.modified = True
    elif 'cart' not in request.session:
        request.session['cart'] = cleaned
        request.session.modified = True
    else:
        request.session['cart'] = cleaned
    return cleaned


def _build_cart_items(cart):
    items = []
    total = Decimal('0.00')
    for pid, qty in cart.items():
        try:
            product = Product.objects.get(id=int(pid), is_available=True)
        except (Product.DoesNotExist, ValueError, TypeError):
            continue
        qty = min(qty, product.stock)
        if qty <= 0:
            continue
        subtotal = product.price * qty
        total += subtotal
        items.append({'product': product, 'qty': qty, 'subtotal': subtotal})
    return items, total


def _sync_cart_with_stock(request, items):
    valid_cart = {str(item['product'].id): item['qty'] for item in items}
    if valid_cart != request.session.get('cart', {}):
        request.session['cart'] = valid_cart
        request.session.modified = True
        messages.warning(request, 'Your cart was updated to reflect current product availability.')


def cart_view(request):
    cart = _get_cart(request)
    items, total = _build_cart_items(cart)
    _sync_cart_with_stock(request, items)
    return render(request, 'shop/cart.html', {'items': items, 'total': total})

@require_POST
def add_to_cart(request, product_id):
    product = get_object_or_404(Product, id=product_id, is_available=True)
    if product.stock <= 0:
        messages.error(request, f"'{product.name}' is currently out of stock.")
        return redirect(request.META.get('HTTP_REFERER') or product.get_absolute_url())
    try:
        qty = int(request.POST.get('quantity', 1))
    except (TypeError, ValueError):
        qty = 0
    if qty < 1:
        messages.error(request, 'Please choose a valid quantity.')
        return redirect(product.get_absolute_url())
    cart = _get_cart(request)
    pid = str(product.id)
    new_qty = cart.get(pid, 0) + qty
    if new_qty > product.stock:
        new_qty = product.stock
        cart[pid] = new_qty
        request.session.modified = True
        messages.warning(
            request,
            f"Only {product.stock} {product.unit} of '{product.name}' are available; "
            'your cart quantity was adjusted.',
        )
    else:
        cart[pid] = new_qty
        request.session.modified = True
        messages.success(request, f"Added '{product.name}' to cart.")
    return redirect(request.META.get('HTTP_REFERER', 'shop:product_list'))

@require_POST
def update_cart(request, product_id):
    cart = _get_cart(request)
    pid = str(product_id)
    try:
        qty = int(request.POST.get('quantity', 1))
    except (TypeError, ValueError):
        qty = 0
    if qty <= 0:
        cart.pop(pid, None)
    else:
        product = Product.objects.filter(id=product_id, is_available=True).first()
        if product and product.stock > 0:
            cart[pid] = min(qty, product.stock)
            if qty > product.stock:
                messages.warning(
                    request,
                    f"Only {product.stock} {product.unit} of '{product.name}' are available; "
                    'your cart quantity was adjusted.',
                )
        else:
            cart.pop(pid, None)
            messages.warning(request, 'This product is no longer available and was removed from your cart.')
    request.session.modified = True
    return redirect('shop:cart')

@require_POST
def remove_from_cart(request, product_id):
    cart = _get_cart(request)
    cart.pop(str(product_id), None)
    request.session.modified = True
    messages.info(request, 'Item removed from cart.')
    return redirect('shop:cart')


# ---------- CHECKOUT / ORDERS ----------
def _delivery_profile_data(user, profile):
    return {
        'full_name': user.get_full_name() or user.username,
        'email': user.email,
        'phone': profile.phone,
        'district': profile.district,
        'sector': profile.sector,
        'cell': profile.cell,
        'village': profile.village,
        'address': profile.address,
    }


def _save_delivery_profile(user, profile, details):
    name_parts = details['full_name'].split(maxsplit=1)
    user.first_name = name_parts[0]
    user.last_name = name_parts[1] if len(name_parts) > 1 else ''
    user.email = details['email']
    user.save(update_fields=['first_name', 'last_name', 'email'])

    profile.phone = details['phone']
    profile.district = details['district']
    profile.sector = details['sector']
    profile.cell = details['cell']
    profile.village = details['village']
    profile.address = details['address']
    profile.save(update_fields=['phone', 'district', 'sector', 'cell', 'village', 'address'])


def _restore_payment_cart(request, payment):
    cart = _get_cart(request)
    restored = False
    for item in payment.order.items.all():
        if not item.product_id:
            continue
        product = Product.objects.filter(
            pk=item.product_id,
            is_available=True,
            stock__gt=0,
        ).first()
        if product:
            product_id = str(product.id)
            cart[product_id] = max(
                cart.get(product_id, 0),
                min(item.quantity, product.stock),
            )
            restored = True
    request.session['cart'] = cart
    request.session.modified = True
    return restored


def _redirect_to_order(order):
    payment = Payment.objects.filter(order=order).first()
    if payment and payment.status in ('pending', 'processing', 'pending_verification'):
        return redirect('shop:payment_status', payment_id=payment.reference)
    return redirect('shop:order_success', order_id=order.id)


@login_required
def checkout(request):
    checkout_token = request.POST.get('checkout_token') if request.method == 'POST' else None
    checkout_token = checkout_token or request.session.get('checkout_token')
    if checkout_token:
        try:
            checkout_token = uuid.UUID(str(checkout_token))
        except (ValueError, TypeError, AttributeError):
            messages.error(request, 'Your checkout session expired. Please review your cart and try again.')
            return redirect('shop:cart')
    else:
        checkout_token = uuid.uuid4()
    if request.method == 'POST':
        existing_order = Order.objects.filter(checkout_token=checkout_token).first()
        if existing_order:
            if existing_order.user_id == request.user.id:
                request.session['cart'] = {}
                request.session.pop('checkout_token', None)
                request.session.modified = True
                return _redirect_to_order(existing_order)
            checkout_token = uuid.uuid4()

    request.session['checkout_token'] = str(checkout_token)
    cart = _get_cart(request)
    if not cart:
        messages.warning(request, 'Your cart is empty.')
        return redirect('shop:product_list')

    items, total = _build_cart_items(cart)
    _sync_cart_with_stock(request, items)
    if not items:
        messages.warning(request, 'Your cart no longer contains available products.')
        return redirect('shop:product_list')

    profile, _ = CustomerProfile.objects.get_or_create(user=request.user)
    payment_settings = StorePaymentSettings.objects.first()
    delivery_fee = payment_settings.delivery_fee if payment_settings else Decimal('0.00')
    profile_data = _delivery_profile_data(request.user, profile)
    saved_details_form = CheckoutForm(data=profile_data)
    has_complete_profile = saved_details_form.is_valid()
    form = CheckoutForm(initial=profile_data)
    payment_form = PaymentMethodForm(initial={
        'method': 'cash_on_delivery',
        'mobile_number': profile.phone,
    })
    editing = not has_complete_profile
    delivery_details = None
    payment_method = None
    save_profile = False

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'edit_details':
            editing = True
            payment_form = PaymentMethodForm(request.POST)
        elif action == 'continue':
            payment_form = PaymentMethodForm(request.POST)
            if has_complete_profile and payment_form.is_valid():
                delivery_details = saved_details_form.cleaned_data
                payment_method = payment_form.cleaned_data['method']
            else:
                editing = not has_complete_profile
                if not has_complete_profile:
                    messages.error(request, 'Please complete all delivery details before continuing.')
        elif action == 'save_and_continue':
            form = CheckoutForm(request.POST)
            payment_form = PaymentMethodForm(request.POST)
            editing = True
            if form.is_valid() and payment_form.is_valid():
                delivery_details = form.cleaned_data
                payment_method = payment_form.cleaned_data['method']
                save_profile = True
        else:
            editing = True
            messages.error(request, 'Choose whether to edit or continue with your saved delivery details.')

    if delivery_details is not None:
        mobile_number = payment_form.cleaned_data.get('mobile_number', '')
        bank_transfer_reference = payment_form.cleaned_data.get('bank_transfer_reference', '')
        try:
            validate_payment_request(
                payment_method,
                total + delivery_fee,
                mobile_number,
            )
        except PaymentConfigurationError as error:
            messages.error(request, str(error))
            if 'valid Rwanda mobile number' in str(error):
                editing = True
            delivery_details = None

    if delivery_details is not None:
        try:
            with transaction.atomic():
                locked_products = {
                    product.id: product
                    for product in Product.objects.select_for_update().filter(
                        id__in=[item['product'].id for item in items],
                        is_available=True,
                    )
                }
                stock_error = None
                for item in items:
                    product = locked_products.get(item['product'].id)
                    if product is None:
                        stock_error = item['product'].name
                        break
                    reserved = Product.objects.filter(
                        id=product.id,
                        is_available=True,
                        stock__gte=item['qty'],
                    ).update(
                        stock=F('stock') - item['qty'],
                        updated_at=timezone.now(),
                    )
                    if not reserved:
                        stock_error = item['product'].name
                        break

                if stock_error:
                    transaction.set_rollback(True)
                else:
                    if save_profile:
                        _save_delivery_profile(request.user, profile, delivery_details)

                    order = Order.objects.create(
                        user=request.user,
                        full_name=delivery_details['full_name'],
                        email=delivery_details['email'],
                        phone=delivery_details['phone'],
                        address=delivery_details['address'],
                        city=profile.city,
                        district=delivery_details['district'],
                        sector=delivery_details['sector'],
                        cell=delivery_details['cell'],
                        village=delivery_details['village'],
                        total_price=total + delivery_fee,
                        delivery_fee=delivery_fee,
                        checkout_token=checkout_token,
                    )

                    for item in items:
                        product = locked_products[item['product'].id]
                        OrderItem.objects.create(
                            order=order,
                            product=product,
                            product_name=product.name,
                            price=product.price,
                            quantity=item['qty'],
                        )

                    initial_status = {
                        'cash_on_delivery': 'pending',
                        'bank_transfer': 'pending_verification',
                    }.get(payment_method, 'pending')
                    payment = Payment.objects.create(
                        order=order,
                        method=payment_method,
                        amount=order.total_price,
                        status=initial_status,
                        mobile_number=mobile_number if payment_method in ('mtn_momo', 'airtel_money') else '',
                        bank_transfer_reference=(
                            bank_transfer_reference if payment_method == 'bank_transfer' else ''
                        ),
                    )
                    if payment_method in ('mtn_momo', 'airtel_money'):
                        payment.provider_transaction_id = payment.reference.hex
                        payment.save(update_fields=['provider_transaction_id', 'updated_at'])
                    record_initial_payment_status(
                        payment,
                        note='Payment record created at checkout.',
                    )
        except IntegrityError:
            existing_order = Order.objects.filter(checkout_token=checkout_token).first()
            if existing_order is None:
                raise
            if existing_order.user_id != request.user.id:
                request.session['checkout_token'] = str(uuid.uuid4())
                messages.error(request, 'Your checkout session changed. Please review and submit again.')
                return redirect('shop:checkout')
            request.session['cart'] = {}
            request.session.pop('checkout_token', None)
            request.session.modified = True
            return _redirect_to_order(existing_order)

        if stock_error:
            messages.error(
                request,
                f"'{stock_error}' does not have enough stock. Please update your cart.",
            )
            return redirect('shop:cart')

        request.session['cart'] = {}
        request.session.pop('checkout_token', None)
        request.session.modified = True
        if payment_method in ('mtn_momo', 'airtel_money'):
            try:
                provider_transaction_id = initiate_mobile_payment(payment, mobile_number)
            except PaymentGatewayError:
                transition_payment(
                    payment,
                    'failed',
                    source='provider',
                    note='The provider rejected the payment request.',
                )
                _restore_payment_cart(request, payment)
                messages.error(
                    request,
                    'The payment provider rejected the request. Your stock has been released and your cart restored.',
                )
                return redirect('shop:payment_status', payment_id=payment.reference)
            except PaymentProviderUnavailable:
                messages.warning(
                    request,
                    'Payment status is not confirmed yet. Approve the request on your phone, then check its status.',
                )
                return redirect('shop:payment_status', payment_id=payment.reference)

            payment.provider_transaction_id = provider_transaction_id
            payment.save(update_fields=['provider_transaction_id', 'updated_at'])
            transition_payment(
                payment,
                'processing',
                source='provider',
                note='Provider accepted the payment request.',
            )
            messages.info(request, 'Approve the mobile-money payment request on your phone.')
            return redirect('shop:payment_status', payment_id=payment.reference)

        if payment_method == 'bank_transfer':
            messages.info(
                request,
                'Bank transfer submitted. Your payment will remain pending until an administrator verifies it.',
            )
            return redirect('shop:payment_status', payment_id=payment.reference)

        messages.success(request, f'Order #{order.id} placed successfully!')
        return redirect('shop:order_success', order_id=order.id)

    return render(request, 'shop/checkout.html', {
        'form': form,
        'items': items,
        'editing': editing,
        'has_complete_profile': has_complete_profile,
        'delivery_details': profile_data,
        'payment_form': payment_form,
        'payment_settings': payment_settings,
        'delivery_fee': delivery_fee,
        'subtotal': total,
        'total': total + delivery_fee,
        'checkout_token': checkout_token,
    })


@login_required
def order_success(request, order_id):
    order = get_object_or_404(Order, id=order_id, user=request.user)
    payment = Payment.objects.filter(order=order).first()
    return render(request, 'shop/order_success.html', {'order': order, 'payment': payment})


@login_required
def payment_receipt(request, payment_id):
    payment = get_object_or_404(
        Payment.objects.select_related('order', 'order__user'),
        reference=payment_id,
        order__user=request.user,
        status='paid',
    )
    return render(request, 'shop/payment_receipt.html', {'payment': payment})


@login_required
@require_POST
def retry_failed_payment(request, payment_id):
    payment = get_object_or_404(
        Payment.objects.select_related('order'),
        reference=payment_id,
        order__user=request.user,
        status='failed',
    )
    if not _restore_payment_cart(request, payment):
        messages.error(request, 'The products from this order are no longer available.')
        return redirect('shop:my_payments')
    request.session.pop('checkout_token', None)
    request.session.modified = True
    messages.info(request, 'Review your cart and choose a payment method to retry this order.')
    return redirect('shop:checkout')


@login_required
@require_http_methods(['GET', 'POST'])
def payment_status(request, payment_id):
    payment = get_object_or_404(
        Payment.objects.select_related('order'),
        reference=payment_id,
        order__user=request.user,
    )
    if (
        request.method == 'POST'
        and request.POST.get('action') == 'check_status'
        and payment.method != 'cash_on_delivery'
        and payment.method != 'bank_transfer'
        and payment.status in ('pending', 'processing')
    ):
        try:
            provider_status = get_mobile_payment_status(payment)
        except (PaymentConfigurationError, PaymentGatewayError, PaymentProviderUnavailable) as error:
            messages.warning(request, str(error))
        else:
            if provider_status in ('paid', 'failed', 'processing'):
                try:
                    payment, status_changed = transition_payment(
                        payment,
                        provider_status,
                        source='provider_poll',
                        note='Status verified by a server-side provider query.',
                    )
                except PaymentTransitionError:
                    payment.refresh_from_db()
                    messages.warning(request, 'The payment status changed while being checked.')
                else:
                    if provider_status == 'failed' and status_changed:
                        _restore_payment_cart(request, payment)
                    if payment.status == 'paid':
                        messages.success(request, 'Payment has been verified successfully.')
                    elif payment.status == 'failed':
                        messages.error(request, 'Payment failed. Your reserved stock has been released.')
                    else:
                        messages.info(request, 'The payment is still being processed by the provider.')
            else:
                messages.info(request, 'The provider has not confirmed the payment yet.')
        return redirect('shop:payment_status', payment_id=payment.reference)

    return render(request, 'shop/payment_status.html', {
        'payment': payment,
        'payment_settings': StorePaymentSettings.objects.first(),
        'payment_demo_mode': is_payment_demo_mode(),
        'payment_sandbox_mode': is_payment_sandbox_mode(),
    })


@csrf_exempt
@require_POST
def payment_webhook(request, provider):
    if provider not in ('mtn_momo', 'airtel_money'):
        return JsonResponse({'error': 'Unsupported provider.'}, status=404)
    if not verify_webhook_signature(
        request.body,
        request.headers.get('X-Payment-Signature', ''),
    ):
        return JsonResponse({'error': 'Invalid webhook signature.'}, status=403)

    try:
        event = json.loads(request.body.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse({'error': 'Invalid JSON payload.'}, status=400)
    if not isinstance(event, dict):
        return JsonResponse({'error': 'Invalid webhook payload.'}, status=400)
    transaction = event.get('transaction')
    if not isinstance(transaction, dict):
        transaction = {}
    reference = event.get('reference') or event.get('externalId') or transaction.get('id')
    if not isinstance(reference, str):
        return JsonResponse({'error': 'Payment reference is required.'}, status=400)
    try:
        payment_reference = uuid.UUID(reference)
    except ValueError:
        try:
            payment_reference = uuid.UUID(hex=reference)
        except ValueError:
            return JsonResponse({'error': 'Invalid payment reference.'}, status=400)

    payment = Payment.objects.filter(reference=payment_reference).first()
    if payment is None or payment.method != provider:
        return JsonResponse({'error': 'Payment not found.'}, status=404)
    if payment.status not in ('pending', 'processing'):
        return JsonResponse({'status': payment.status, 'duplicate': True})

    try:
        provider_status = get_mobile_payment_status(payment)
    except (PaymentConfigurationError, PaymentGatewayError, PaymentProviderUnavailable):
        return JsonResponse({'error': 'Provider status could not be verified.'}, status=503)

    if provider_status in ('paid', 'failed', 'processing'):
        try:
            payment, _changed = transition_payment(
                payment,
                provider_status,
                source='signed_webhook',
                note='Webhook received; final state verified with provider API.',
            )
        except PaymentTransitionError:
            return JsonResponse({'error': 'Payment status has already changed.'}, status=409)
    return JsonResponse({'status': payment.status})


@login_required
def my_payments(request):
    payments = Payment.objects.filter(
        order__user=request.user,
    ).select_related(
        'order',
    ).prefetch_related(
        'status_history',
    )
    return render(request, 'shop/my_payments.html', {'payments': payments})


@login_required
def my_orders(request):
    orders = Order.objects.filter(user=request.user)
    return render(request, 'shop/my_orders.html', {'orders': orders})


@login_required
def order_detail(request, order_id):
    order = get_object_or_404(Order, id=order_id, user=request.user)
    payment = Payment.objects.filter(order=order).first()
    return render(request, 'shop/order_detail.html', {'order': order, 'payment': payment})


# ---------- ACCOUNTS ----------
def register_view(request):
    if request.user.is_authenticated:
        return redirect('shop:home')
    if request.method == 'POST':
        form = RegisterForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user)
            messages.success(request, f'Welcome, {user.username}!')
            return redirect('shop:home')
    else:
        form = RegisterForm()
    return render(request, 'accounts/register.html', {'form': form})


def login_view(request):
    if request.user.is_authenticated:
        return redirect('shop:home')
    if request.method == 'POST':
        form = LoginForm(request.POST)
        if form.is_valid():
            user = authenticate(
                request,
                username=form.cleaned_data['username'],
                password=form.cleaned_data['password']
            )
            if user:
                login(request, user)
                messages.success(request, 'Logged in successfully.')
                next_url = request.GET.get('next')
                if next_url and url_has_allowed_host_and_scheme(
                    next_url,
                    allowed_hosts={request.get_host()},
                    require_https=request.is_secure(),
                ):
                    return redirect(next_url)
                return redirect('shop:home')
            messages.error(request, 'Invalid credentials.')
    else:
        form = LoginForm()
    return render(request, 'accounts/login.html', {'form': form})


@require_POST
def logout_view(request):
    logout(request)
    messages.info(request, 'Logged out.')
    return redirect('shop:home')


@login_required
def profile_view(request):
    profile, _ = CustomerProfile.objects.get_or_create(user=request.user)
    if request.method == 'POST':
        form = ProfileForm(request.POST, request.FILES, instance=profile, user=request.user)
        if form.is_valid():
            with transaction.atomic():
                form.save()
            messages.success(request, 'Profile updated.')
            return redirect('shop:profile')
    else:
        form = ProfileForm(instance=profile, user=request.user)
    return render(request, 'accounts/profile.html', {'form': form, 'profile': profile})