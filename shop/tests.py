import hashlib
import hmac
import json
from decimal import Decimal
from io import BytesIO
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image
from django.contrib import admin
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from unittest.mock import Mock

from .models import (
    Category,
    CustomerProfile,
    HomepageImage,
    Order,
    Payment,
    PaymentStatusHistory,
    Product,
    StorePaymentSettings,
)
from .admin import PaymentAdmin
from .forms import CheckoutForm, PaymentMethodForm, ProfileForm, RegisterForm
from .payments import (
    PaymentProviderUnavailable,
    get_mobile_payment_status,
    initiate_mobile_payment,
)


class ShopTests(TestCase):
    def setUp(self):
        self.category = Category.objects.create(
            name='Fruits',
            slug='fruits',
        )
        self.product = Product.objects.create(
            category=self.category,
            name='Fresh Apples',
            slug='fresh-apples',
            description='Crisp local apples.',
            price=Decimal('5.00'),
            unit='kg',
            stock=3,
            is_available=True,
        )

    def test_home_and_product_pages_work(self):
        response = self.client.get(reverse('shop:home'))
        self.assertEqual(response.status_code, 200)
        response = self.client.get(self.product.get_absolute_url())
        self.assertContains(response, 'Fresh Apples')
        self.assertContains(response, '<div class="ph"></div>', html=True)

    def test_guest_navigation_and_auth_pages_link_signup_and_login(self):
        home = self.client.get(reverse('shop:home'))
        self.assertContains(
            home,
            f'<a href="{reverse("shop:login")}" class="btn-nav">Sign up</a>',
            html=True,
        )
        self.assertNotContains(home, '>Login</a>')

        signup = self.client.get(reverse('shop:register'))
        self.assertContains(signup, 'Already registered?')
        self.assertContains(signup, reverse('shop:login'))

        login = self.client.get(reverse('shop:login'))
        self.assertContains(login, "Don't have an account?")
        self.assertContains(login, 'Create account')
        self.assertContains(login, reverse('shop:register'))

    def test_phone_fields_block_letters_and_accept_numeric_phone_formats(self):
        phone_fields = (
            RegisterForm().fields['phone'],
            CheckoutForm().fields['phone'],
            PaymentMethodForm().fields['mobile_number'],
            ProfileForm().fields['phone'],
        )
        for field in phone_fields:
            with self.subTest(field=field.label):
                self.assertEqual(field.clean('0781234567'), '0781234567')
                self.assertEqual(field.clean('+250781234567'), '+250781234567')
                with self.assertRaises(ValidationError):
                    field.clean('078ABC1234')
                self.assertEqual(field.widget.input_type, 'tel')
                self.assertEqual(field.widget.attrs['inputmode'], 'numeric')
                self.assertIn('oninput', field.widget.attrs)

    def test_home_uses_fallback_when_no_uploaded_images_exist(self):
        response = self.client.get(reverse('shop:home'))

        self.assertContains(
            response,
            '<div class="hero-product-image hero-feature-image"></div>',
            html=True,
        )

    def test_admin_can_upload_and_publish_homepage_image(self):
        image_bytes = BytesIO()
        Image.new('RGB', (1, 1), color='green').save(image_bytes, format='PNG')
        image_bytes.seek(0)

        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                admin_user = User.objects.create_superuser(
                    username='admin',
                    email='admin@example.com',
                    password='strong-pass-123',
                )
                self.client.force_login(admin_user)
                response = self.client.post(reverse('admin:shop_homepageimage_add'), {
                    'alt_text': 'Fresh fruit display',
                    'is_active': 'on',
                    'sort_order': '0',
                    'image': SimpleUploadedFile(
                        'homepage-fruit.png',
                        image_bytes.getvalue(),
                        content_type='image/png',
                    ),
                })
                self.assertEqual(response.status_code, 302)

                homepage_image = HomepageImage.objects.get(alt_text='Fresh fruit display')
                self.assertTrue(homepage_image.image.storage.exists(homepage_image.image.name))
                home_response = self.client.get(reverse('shop:home'))
                self.assertContains(
                    home_response,
                    f'<img src="{homepage_image.image.url}" alt="Fresh fruit display">',
                    html=True,
                )

    def test_admin_uploaded_product_image_is_displayed(self):
        image_bytes = BytesIO()
        Image.new('RGB', (1, 1), color='green').save(image_bytes, format='PNG')
        image_bytes.seek(0)

        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                admin_user = User.objects.create_superuser(
                    username='admin',
                    email='admin@example.com',
                    password='strong-pass-123',
                )
                self.client.force_login(admin_user)
                response = self.client.post(reverse('admin:shop_product_add'), {
                    'category': self.category.id,
                    'name': 'Admin Apples',
                    'slug': 'admin-apples',
                    'description': 'Apples with an uploaded product image.',
                    'price': '4.00',
                    'unit': 'kg',
                    'stock': '5',
                    'is_available': 'on',
                    'image': SimpleUploadedFile(
                        'admin-apples.png',
                        image_bytes.getvalue(),
                        content_type='image/png',
                    ),
                })
                self.assertEqual(response.status_code, 302)

                product = Product.objects.get(slug='admin-apples')
                self.assertTrue(product.image.storage.exists(product.image.name))
                self.assertTrue(product.image.name.startswith('products/'))

                admin_list_response = self.client.get(reverse('admin:shop_product_changelist'))
                self.assertContains(
                    admin_list_response,
                    f'<img src="{product.image.url}" alt="Admin Apples"',
                    html=False,
                )
                admin_change_response = self.client.get(
                    reverse('admin:shop_product_change', args=[product.id]),
                )
                self.assertContains(
                    admin_change_response,
                    f'<img src="{product.image.url}" alt="Admin Apples"',
                    html=False,
                )

                home_response = self.client.get(reverse('shop:home'))
                self.assertContains(
                    home_response,
                    f'<img src="{product.image.url}" alt="Admin Apples">',
                    html=True,
                )
                list_response = self.client.get(reverse('shop:product_list'))
                self.assertContains(
                    list_response,
                    f'<img src="{product.image.url}" alt="Admin Apples">',
                    html=True,
                )
                session = self.client.session
                session['cart'] = {str(product.id): 1}
                session.save()
                cart_response = self.client.get(reverse('shop:cart'))
                self.assertContains(
                    cart_response,
                    f'<img src="{product.image.url}" alt="Admin Apples">',
                    html=True,
                )
                detail_response = self.client.get(product.get_absolute_url())
                self.assertContains(
                    detail_response,
                    f'<img src="{product.image.url}" alt="Admin Apples">',
                    html=True,
                )

    def test_cart_rejects_invalid_and_excess_quantity(self):
        add_url = reverse('shop:add_to_cart', args=[self.product.id])
        response = self.client.post(add_url, {'quantity': '0'})
        self.assertRedirects(response, self.product.get_absolute_url())
        self.assertEqual(self.client.session.get('cart'), None)

        self.client.post(add_url, {'quantity': '99'})
        self.assertEqual(self.client.session['cart'][str(self.product.id)], 3)

        self.client.post(
            reverse('shop:update_cart', args=[self.product.id]),
            {'quantity': '99'},
        )
        self.assertEqual(self.client.session['cart'][str(self.product.id)], 3)

    def test_low_stock_alert_is_displayed_in_catalog_detail_and_cart(self):
        list_response = self.client.get(reverse('shop:product_list'))
        self.assertContains(list_response, 'Low stock: only 3 kg left')

        detail_response = self.client.get(self.product.get_absolute_url())
        self.assertContains(detail_response, 'Low stock: only 3 kg left')

        session = self.client.session
        session['cart'] = {str(self.product.id): 2}
        session.save()
        cart_response = self.client.get(reverse('shop:cart'))
        self.assertContains(cart_response, 'Low stock: only 3 kg left')
        self.assertContains(cart_response, 'max="3"')

    def test_low_stock_alert_starts_below_ten_units(self):
        self.product.stock = 10
        self.product.save(update_fields=['stock', 'updated_at'])
        response = self.client.get(self.product.get_absolute_url())
        self.assertContains(response, 'Available stock: 10 kg')
        self.assertNotContains(response, 'Low stock')

        self.product.stock = 9
        self.product.save(update_fields=['stock', 'updated_at'])
        response = self.client.get(self.product.get_absolute_url())
        self.assertContains(response, 'Low stock: only 9 kg left')

    def test_out_of_stock_products_cannot_be_added(self):
        self.product.stock = 0
        self.product.save(update_fields=['stock', 'updated_at'])

        list_response = self.client.get(reverse('shop:product_list'))
        self.assertContains(list_response, 'Out of stock')
        self.assertNotContains(list_response, 'Available stock: 0 kg')
        self.assertContains(
            self.client.get(self.product.get_absolute_url()),
            'Out of stock',
        )

        response = self.client.post(
            reverse('shop:add_to_cart', args=[self.product.id]),
            {'quantity': '1'},
        )
        self.assertRedirects(response, self.product.get_absolute_url())
        self.assertEqual(self.client.session.get('cart', {}), {})

    def test_admin_header_does_not_show_view_site_link(self):
        admin_user = User.objects.create_superuser(
            username='header-admin',
            email='header-admin@example.com',
            password='strong-pass-123',
        )
        self.client.force_login(admin_user)

        response = self.client.get(reverse('admin:index'))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'View site')

    def test_admin_product_list_identifies_low_and_empty_stock(self):
        admin_user = User.objects.create_superuser(
            username='stock-admin',
            email='stock-admin@example.com',
            password='strong-pass-123',
        )
        self.client.force_login(admin_user)

        low_stock_response = self.client.get(reverse('admin:shop_product_changelist'))
        self.assertContains(low_stock_response, 'Low stock')

        self.product.stock = 0
        self.product.save(update_fields=['stock', 'updated_at'])
        out_of_stock_response = self.client.get(reverse('admin:shop_product_changelist'))
        self.assertContains(out_of_stock_response, 'Out of stock')

    def create_complete_customer(self):
        user = User.objects.create_user(
            username='customer',
            first_name='Test',
            last_name='Customer',
            email='customer@example.com',
            password='strong-pass-123',
        )
        profile = CustomerProfile.objects.create(
            user=user,
            phone='0780000000',
            address='123 Market Road',
            district='Gasabo',
            sector='Kimihurura',
            cell='Rugando',
            village='Village One',
        )
        return user, profile

    def add_product_to_cart(self):
        self.client.post(
            reverse('shop:add_to_cart', args=[self.product.id]),
            {'quantity': '2'},
        )

    def test_checkout_continues_with_saved_details_without_editing(self):
        user, profile = self.create_complete_customer()
        self.client.force_login(user)
        self.add_product_to_cart()

        review = self.client.get(reverse('shop:checkout'))
        self.assertContains(review, 'Would you like to edit your delivery details?')
        self.assertContains(review, 'YES, EDIT DETAILS')
        self.assertContains(review, 'NO, CONTINUE')

        response = self.client.post(reverse('shop:checkout'), {
            'action': 'continue',
            'method': 'cash_on_delivery',
        })
        order = Order.objects.get(user=user)
        payment = Payment.objects.get(order=order)
        self.assertRedirects(
            response,
            reverse('shop:order_success', args=[order.id]),
        )
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 1)
        self.assertEqual(order.items.count(), 1)
        self.assertEqual(order.total_price, Decimal('10.00'))
        self.assertEqual(order.email, 'customer@example.com')
        self.assertEqual(order.district, 'Gasabo')
        self.assertEqual(order.sector, 'Kimihurura')
        self.assertEqual(order.cell, 'Rugando')
        self.assertEqual(order.village, 'Village One')
        self.assertEqual(order.address, '123 Market Road')
        self.assertEqual(payment.method, 'cash_on_delivery')
        self.assertEqual(payment.status, 'pending')
        profile.phone = '0789999999'
        profile.address = 'A different address'
        profile.save()
        order.refresh_from_db()
        self.assertEqual(order.phone, '0780000000')
        self.assertEqual(order.address, '123 Market Road')
        self.assertEqual(self.client.session['cart'], {})

    def test_checkout_reconciles_cart_after_stock_decreases(self):
        user, _profile = self.create_complete_customer()
        self.client.force_login(user)
        self.add_product_to_cart()

        self.product.stock = 1
        self.product.save(update_fields=['stock', 'updated_at'])

        cart_response = self.client.get(reverse('shop:cart'))
        self.assertContains(cart_response, 'Your cart was updated to reflect current product availability.')
        self.assertEqual(self.client.session['cart'][str(self.product.id)], 1)

        response = self.client.post(reverse('shop:checkout'), {
            'action': 'continue',
            'method': 'cash_on_delivery',
        })
        order = Order.objects.get(user=user)
        self.assertRedirects(response, reverse('shop:order_success', args=[order.id]))
        self.assertEqual(order.items.get().quantity, 1)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 0)

    def test_checkout_edit_updates_user_and_profile_and_snapshots_order(self):
        user, profile = self.create_complete_customer()
        self.client.force_login(user)
        self.add_product_to_cart()

        response = self.client.post(reverse('shop:checkout'), {'action': 'edit_details'})
        self.assertContains(response, 'Save changes and continue')

        response = self.client.post(reverse('shop:checkout'), {
            'action': 'save_and_continue',
            'full_name': 'Updated Customer',
            'email': 'updated@example.com',
            'phone': '0781111111',
            'district': 'Kicukiro',
            'sector': 'Kagarama',
            'cell': 'Muyange',
            'village': 'Village Two',
            'address': '456 New Road',
            'method': 'cash_on_delivery',
        })
        order = Order.objects.get(user=user)
        self.assertRedirects(response, reverse('shop:order_success', args=[order.id]))
        user.refresh_from_db()
        profile.refresh_from_db()
        self.assertEqual(user.get_full_name(), 'Updated Customer')
        self.assertEqual(user.email, 'updated@example.com')
        self.assertEqual(profile.district, 'Kicukiro')
        self.assertEqual(profile.address, '456 New Road')
        self.assertEqual(order.email, 'updated@example.com')
        self.assertEqual(order.district, 'Kicukiro')
        self.assertEqual(order.address, '456 New Road')

        profile.phone = '0783333333'
        profile.district = 'Nyarugenge'
        profile.sector = 'Nyamirambo'
        profile.cell = 'Rugarama'
        profile.village = 'Village Four'
        profile.address = 'Changed after order'
        profile.save()
        user.email = 'later@example.com'
        user.save(update_fields=['email'])
        order.refresh_from_db()
        self.assertEqual(order.email, 'updated@example.com')
        self.assertEqual(order.phone, '0781111111')
        self.assertEqual(order.district, 'Kicukiro')
        self.assertEqual(order.sector, 'Kagarama')
        self.assertEqual(order.cell, 'Muyange')
        self.assertEqual(order.village, 'Village Two')
        self.assertEqual(order.address, '456 New Road')

    @override_settings(PAYMENT_MODE='sandbox')
    def test_mobile_payment_is_unavailable_until_provider_credentials_are_configured(self):
        user, _profile = self.create_complete_customer()
        self.client.force_login(user)
        self.add_product_to_cart()

        response = self.client.post(reverse('shop:checkout'), {
            'action': 'continue',
            'method': 'mtn_momo',
        })

        self.assertEqual(response.status_code, 200)
        self.assertFalse(Order.objects.filter(user=user).exists())
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 3)
        self.assertNotContains(response, 'This mobile-money method is not configured.')
        self.assertNotContains(response, 'value="mtn_momo"')
        self.assertNotContains(response, 'value="airtel_money"')
        self.assertNotContains(response, 'value="bank_transfer"')
        self.assertContains(response, 'Cash on delivery')
        self.assertContains(response, 'fa-money-bill-wave')
        self.assertNotContains(response, 'fa-building-columns')

    @override_settings(
        PAYMENT_MODE='sandbox',
        PAYMENT_LIVE_ENABLED=False,
        MTN_MOMO_BASE_URL='https://sandbox.momodeveloper.mtn.com',
        MTN_MOMO_TARGET_ENVIRONMENT='sandbox',
        MTN_MOMO_SUBSCRIPTION_KEY='test-subscription',
        MTN_MOMO_API_USER='test-user',
        MTN_MOMO_API_KEY='test-key',
    )
    @patch('shop.views.initiate_mobile_payment', return_value='provider-reference')
    def test_mtn_checkout_creates_pending_payment_and_reserves_stock(self, _initiate):
        user, _profile = self.create_complete_customer()
        self.client.force_login(user)
        self.add_product_to_cart()

        response = self.client.post(reverse('shop:checkout'), {
            'action': 'continue',
            'method': 'mtn_momo',
            'mobile_number': '0780000000',
        })

        order = Order.objects.get(user=user)
        payment = Payment.objects.get(order=order)
        self.assertRedirects(
            response,
            reverse('shop:payment_status', args=[payment.reference]),
        )
        self.assertEqual(payment.status, 'processing')
        self.assertEqual(payment.provider_transaction_id, 'provider-reference')
        self.assertEqual(order.items.get().quantity, 2)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 1)
        self.assertEqual(self.client.session['cart'], {})

    @override_settings(
        PAYMENT_MODE='sandbox',
        PAYMENT_LIVE_ENABLED=False,
        MTN_MOMO_BASE_URL='https://sandbox.momodeveloper.mtn.com',
        MTN_MOMO_TARGET_ENVIRONMENT='sandbox',
        MTN_MOMO_SUBSCRIPTION_KEY='test-subscription',
        MTN_MOMO_API_USER='test-user',
        MTN_MOMO_API_KEY='test-key',
    )
    @patch('shop.payments._json_request')
    def test_mtn_sandbox_payment_request_uses_rw_phone_and_currency(self, request_json):
        user, _profile = self.create_complete_customer()
        order = Order.objects.create(
            user=user,
            full_name='Test Customer',
            email=user.email,
            phone='0780000000',
            address='Market Road',
            city='',
            total_price=Decimal('5.00'),
        )
        payment = Payment.objects.create(order=order, method='mtn_momo', amount=Decimal('5.00'))
        request_json.side_effect = [
            (200, {'access_token': 'sandbox-token'}),
            (202, {}),
        ]

        result = initiate_mobile_payment(payment, '+250 780 000 000')

        self.assertEqual(result, str(payment.reference))
        request_args = request_json.call_args_list[1].args
        self.assertEqual(request_args[0], 'POST')
        self.assertEqual(request_args[2]['X-Target-Environment'], 'sandbox')
        self.assertEqual(request_args[3]['currency'], 'RWF')
        self.assertEqual(request_args[3]['payer']['partyId'], '250780000000')

    @override_settings(
        PAYMENT_MODE='sandbox',
        MTN_MOMO_BASE_URL='https://sandbox.momodeveloper.mtn.com',
        MTN_MOMO_TARGET_ENVIRONMENT='sandbox',
        MTN_MOMO_SUBSCRIPTION_KEY='test-subscription',
        MTN_MOMO_API_USER='test-user',
        MTN_MOMO_API_KEY='test-key',
    )
    @patch('shop.payments._json_request')
    def test_mtn_status_requires_matching_reference_amount_and_currency(self, request_json):
        user, _profile = self.create_complete_customer()
        order = Order.objects.create(
            user=user,
            full_name='Test Customer',
            email=user.email,
            phone='0780000000',
            address='Market Road',
            city='',
            total_price=Decimal('5.00'),
        )
        payment = Payment.objects.create(
            order=order,
            method='mtn_momo',
            amount=order.total_price,
            provider_transaction_id='provider-ref',
        )
        request_json.side_effect = [
            (200, {'access_token': 'sandbox-token'}),
            (200, {
                'externalId': payment.reference.hex,
                'amount': '5',
                'currency': 'RWF',
                'status': 'SUCCESSFUL',
            }),
        ]

        self.assertEqual(get_mobile_payment_status(payment), 'paid')

        request_json.side_effect = [
            (200, {'access_token': 'sandbox-token'}),
            (200, {
                'externalId': payment.reference.hex,
                'amount': '50',
                'currency': 'RWF',
                'status': 'SUCCESSFUL',
            }),
        ]
        with self.assertRaises(PaymentProviderUnavailable):
            get_mobile_payment_status(payment)

    @override_settings(
        PAYMENT_MODE='sandbox',
        PAYMENT_LIVE_ENABLED=False,
        AIRTEL_MONEY_BASE_URL='https://openapiuat.airtel.africa',
        AIRTEL_MONEY_CLIENT_ID='sandbox-client',
        AIRTEL_MONEY_CLIENT_SECRET='sandbox-secret',
    )
    @patch('shop.payments._json_request')
    def test_airtel_sandbox_payment_request_uses_rw_wallet(self, request_json):
        user, _profile = self.create_complete_customer()
        order = Order.objects.create(
            user=user,
            full_name='Test Customer',
            email=user.email,
            phone='0780000000',
            address='Market Road',
            city='',
            total_price=Decimal('5.00'),
        )
        payment = Payment.objects.create(order=order, method='airtel_money', amount=Decimal('5.00'))
        request_json.side_effect = [
            (200, {'access_token': 'sandbox-token'}),
            (200, {'data': {'transaction': {'id': payment.reference.hex}}}),
        ]

        result = initiate_mobile_payment(payment, '0780000000')

        self.assertEqual(result, payment.reference.hex)
        request_args = request_json.call_args_list[1].args
        self.assertEqual(request_args[0], 'POST')
        self.assertEqual(request_args[2]['X-Country'], 'RW')
        self.assertEqual(request_args[2]['X-Currency'], 'RWF')
        self.assertEqual(request_args[3]['subscriber']['msisdn'], '780000000')

    @patch('shop.views.get_mobile_payment_status', return_value='paid')
    def test_successful_provider_status_marks_payment_paid(self, _get_status):
        user, _profile = self.create_complete_customer()
        order = Order.objects.create(
            user=user,
            full_name='Test Customer',
            email=user.email,
            phone='0780000000',
            address='Market Road',
            city='',
            total_price=Decimal('5.00'),
        )
        payment = Payment.objects.create(
            order=order,
            method='mtn_momo',
            amount=order.total_price,
            provider_transaction_id='provider-ref',
        )
        self.client.force_login(user)

        response = self.client.post(
            reverse('shop:payment_status', args=[payment.reference]),
            {'action': 'check_status'},
        )
        self.assertRedirects(
            response,
            reverse('shop:payment_status', args=[payment.reference]),
        )
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'paid')
        self.assertIsNotNone(payment.paid_at)
        order.refresh_from_db()
        self.assertEqual(order.status, 'processing')

    @patch('shop.views.get_mobile_payment_status', return_value='failed')
    def test_failed_mobile_payment_releases_stock_once(self, _get_status):
        user, _profile = self.create_complete_customer()
        order = Order.objects.create(
            user=user,
            full_name='Test Customer',
            email=user.email,
            phone='0780000000',
            address='Market Road',
            city='',
            total_price=Decimal('5.00'),
        )
        order.items.create(
            product=self.product,
            product_name=self.product.name,
            price=self.product.price,
            quantity=1,
        )
        payment = Payment.objects.create(
            order=order,
            method='mtn_momo',
            amount=order.total_price,
            provider_transaction_id='provider-ref',
        )
        self.product.stock = 2
        self.product.save(update_fields=['stock', 'updated_at'])
        self.client.force_login(user)

        response = self.client.post(
            reverse('shop:payment_status', args=[payment.reference]),
            {'action': 'check_status'},
        )
        self.assertRedirects(
            response,
            reverse('shop:payment_status', args=[payment.reference]),
        )
        payment.refresh_from_db()
        order.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(payment.status, 'failed')
        self.assertEqual(order.status, 'cancelled')
        self.assertEqual(self.product.stock, 3)
        self.assertEqual(self.client.session['cart'][str(self.product.id)], 1)

        self.client.post(
            reverse('shop:payment_status', args=[payment.reference]),
            {'action': 'check_status'},
        )
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 3)
        retry = self.client.post(
            reverse('shop:retry_failed_payment', args=[payment.reference]),
        )
        self.assertRedirects(retry, reverse('shop:checkout'))
        self.assertEqual(self.client.session['cart'][str(self.product.id)], 1)

    def test_mobile_payment_requires_an_explicit_rwanda_number(self):
        user, _profile = self.create_complete_customer()
        self.client.force_login(user)
        self.add_product_to_cart()
        response = self.client.get(reverse('shop:checkout'))

        with override_settings(
            PAYMENT_MODE='sandbox',
            MTN_MOMO_BASE_URL='https://sandbox.momodeveloper.mtn.com',
            MTN_MOMO_TARGET_ENVIRONMENT='sandbox',
            MTN_MOMO_SUBSCRIPTION_KEY='test-subscription',
            MTN_MOMO_API_USER='test-user',
            MTN_MOMO_API_KEY='test-key',
        ):
            response = self.client.post(reverse('shop:checkout'), {
                'checkout_token': response.context['checkout_token'],
                'action': 'continue',
                'method': 'mtn_momo',
                'mobile_number': '12345',
            })

        self.assertEqual(response.status_code, 200)
        self.assertFalse(Order.objects.filter(user=user).exists())
        self.assertContains(response, 'Enter a phone number with 9 to 15 digits')

    def test_new_customer_must_complete_delivery_details(self):
        user = User.objects.create_user(
            username='newcustomer',
            email='new@example.com',
            password='strong-pass-123',
        )
        self.client.force_login(user)
        self.add_product_to_cart()

        response = self.client.get(reverse('shop:checkout'))
        self.assertContains(response, 'Complete these details to place your order.')
        self.assertContains(response, 'name="action" value="save_and_continue"')

        response = self.client.post(reverse('shop:checkout'), {'action': 'continue'})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Order.objects.filter(user=user).exists())
        self.assertContains(response, 'Please complete all delivery details')

        response = self.client.post(reverse('shop:checkout'), {
            'action': 'save_and_continue',
            'full_name': 'New Customer',
            'email': 'new@example.com',
            'phone': '0782222222',
            'district': '',
            'sector': 'Kimironko',
            'cell': 'Bibare',
            'village': 'Village Three',
            'address': '789 New Road',
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Order.objects.filter(user=user).exists())
        self.assertContains(response, 'This field is required.')

    def test_order_cannot_be_viewed_by_another_user(self):
        owner = User.objects.create_user(username='owner', password='strong-pass-123')
        order = Order.objects.create(
            user=owner,
            full_name='Owner',
            phone='123',
            address='Road',
            city='Kigali',
            total_price=Decimal('5.00'),
        )
        other = User.objects.create_user(username='other', password='strong-pass-123')
        self.client.force_login(other)
        response = self.client.get(reverse('shop:order_detail', args=[order.id]))
        self.assertEqual(response.status_code, 404)

    def test_registration_saves_names_and_profile(self):
        registration_page = self.client.get(reverse('shop:register'))
        self.assertNotContains(registration_page, '150 characters or fewer')
        self.assertNotContains(registration_page, 'Letters, digits and @/./+/-/_ only')

        response = self.client.post(reverse('shop:register'), {
            'username': 'newcustomer',
            'first_name': 'New',
            'last_name': 'Customer',
            'email': 'new@example.com',
            'phone': '0781111111',
            'password1': 'Strong-pass-987',
            'password2': 'Strong-pass-987',
        })
        self.assertEqual(response.status_code, 302)
        user = User.objects.get(username='newcustomer')
        self.assertEqual(user.first_name, 'New')
        self.assertEqual(user.last_name, 'Customer')
        profile = CustomerProfile.objects.get(user=user)
        self.assertEqual(profile.phone, '0781111111')

    def test_profile_save_updates_account_credentials_and_delivery_details(self):
        user, profile = self.create_complete_customer()
        self.client.force_login(user)

        page = self.client.get(reverse('shop:profile'))
        self.assertContains(page, 'Save changes')
        response = self.client.post(reverse('shop:profile'), {
            'first_name': 'Updated',
            'last_name': 'Profile',
            'email': 'updated-profile@example.com',
            'phone': '0785555555',
            'address': 'New delivery address',
            'city': 'Kigali',
            'district': 'Nyarugenge',
            'sector': 'Nyamirambo',
            'cell': 'Rugarama',
            'village': 'Village Five',
        })

        self.assertRedirects(response, reverse('shop:profile'))
        user.refresh_from_db()
        profile.refresh_from_db()
        self.assertEqual(user.get_full_name(), 'Updated Profile')
        self.assertEqual(user.email, 'updated-profile@example.com')
        self.assertEqual(profile.phone, '0785555555')
        self.assertEqual(profile.address, 'New delivery address')
        self.assertEqual(profile.district, 'Nyarugenge')

    def test_bank_transfer_submission_includes_delivery_fee_and_requires_verification(self):
        StorePaymentSettings.objects.create(
            bank_name='Rwanda Bank',
            bank_account_name='e_haha Ltd',
            bank_account_number='123456789',
            bank_instructions='Use the order number as the transfer description.',
            delivery_fee=Decimal('2.50'),
        )
        user, _profile = self.create_complete_customer()
        self.client.force_login(user)
        self.add_product_to_cart()
        review = self.client.get(reverse('shop:checkout'))
        self.assertContains(review, 'Bank transfer')
        self.assertContains(review, 'Rwanda Bank')
        self.assertContains(review, 'fa-building-columns')

        response = self.client.post(reverse('shop:checkout'), {
            'checkout_token': review.context['checkout_token'],
            'action': 'continue',
            'method': 'bank_transfer',
            'bank_transfer_reference': 'BANK-REF-9281',
        })

        order = Order.objects.get(user=user)
        payment = Payment.objects.get(order=order)
        self.assertRedirects(
            response,
            reverse('shop:payment_status', args=[payment.reference]),
        )
        self.assertEqual(order.delivery_fee, Decimal('2.50'))
        self.assertEqual(order.total_price, Decimal('12.50'))
        self.assertEqual(payment.amount, order.total_price)
        self.assertEqual(payment.method, 'bank_transfer')
        self.assertEqual(payment.status, 'pending_verification')
        self.assertEqual(payment.bank_transfer_reference, 'BANK-REF-9281')
        self.assertEqual(payment.status_history.count(), 1)

    def test_admin_can_approve_bank_transfer_and_audit_change(self):
        StorePaymentSettings.objects.create(
            bank_name='Rwanda Bank',
            bank_account_name='e_haha Ltd',
            bank_account_number='123456789',
        )
        user, _profile = self.create_complete_customer()
        self.client.force_login(user)
        self.add_product_to_cart()
        response = self.client.get(reverse('shop:checkout'))
        self.client.post(reverse('shop:checkout'), {
            'checkout_token': response.context['checkout_token'],
            'action': 'continue',
            'method': 'bank_transfer',
            'bank_transfer_reference': 'BANK-REF-101',
        })
        payment = Payment.objects.get(order__user=user)
        admin_user = User.objects.create_superuser(
            username='payment-admin',
            email='payment-admin@example.com',
            password='strong-pass-123',
        )
        request = RequestFactory().post('/admin/shop/payment/')
        request.user = admin_user
        request._messages = Mock()

        PaymentAdmin(Payment, admin.site).approve_bank_transfer(
            request,
            Payment.objects.filter(pk=payment.pk),
        )

        payment.refresh_from_db()
        payment.order.refresh_from_db()
        self.assertEqual(payment.status, 'paid')
        self.assertEqual(payment.order.status, 'processing')
        self.assertEqual(payment.status_history.count(), 2)
        self.assertEqual(payment.status_history.first().changed_by, admin_user)
        self.assertIn('bank statement', payment.status_history.first().note)

    def test_admin_rejecting_bank_transfer_releases_stock(self):
        user, _profile = self.create_complete_customer()
        order = Order.objects.create(
            user=user,
            full_name='Test Customer',
            email=user.email,
            phone='0780000000',
            address='Market Road',
            city='',
            total_price=Decimal('5.00'),
        )
        order.items.create(
            product=self.product,
            product_name=self.product.name,
            price=self.product.price,
            quantity=1,
        )
        self.product.stock = 2
        self.product.save(update_fields=['stock', 'updated_at'])
        payment = Payment.objects.create(
            order=order,
            method='bank_transfer',
            status='pending_verification',
            amount=order.total_price,
        )
        admin_user = User.objects.create_superuser(
            username='payment-admin',
            email='payment-admin@example.com',
            password='strong-pass-123',
        )
        request = RequestFactory().post('/admin/shop/payment/')
        request.user = admin_user
        request._messages = Mock()

        PaymentAdmin(Payment, admin.site).reject_bank_transfer(
            request,
            Payment.objects.filter(pk=payment.pk),
        )

        payment.refresh_from_db()
        order.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(payment.status, 'failed')
        self.assertEqual(order.status, 'cancelled')
        self.assertEqual(self.product.stock, 3)

    def test_admin_confirms_cod_and_order_admin_displays_selected_method(self):
        user, _profile = self.create_complete_customer()
        self.client.force_login(user)
        self.add_product_to_cart()
        self.client.post(reverse('shop:checkout'), {
            'action': 'continue',
            'method': 'cash_on_delivery',
        })
        payment = Payment.objects.get(order__user=user)
        admin_user = User.objects.create_superuser(
            username='payment-admin',
            email='payment-admin@example.com',
            password='strong-pass-123',
        )
        request = RequestFactory().post('/admin/shop/payment/')
        request.user = admin_user
        request._messages = Mock()
        PaymentAdmin(Payment, admin.site).mark_cash_on_delivery_received(
            request,
            Payment.objects.filter(pk=payment.pk),
        )
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'paid')
        PaymentAdmin(Payment, admin.site).record_refund(
            request,
            Payment.objects.filter(pk=payment.pk),
        )
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'refunded')
        self.client.force_login(admin_user)
        response = self.client.get(reverse('admin:shop_order_changelist'))
        self.assertContains(response, 'Cash on delivery')

    def test_checkout_token_prevents_duplicate_orders_and_payment_requests(self):
        user, _profile = self.create_complete_customer()
        self.client.force_login(user)
        self.add_product_to_cart()
        checkout = self.client.get(reverse('shop:checkout'))
        payload = {
            'checkout_token': checkout.context['checkout_token'],
            'action': 'continue',
            'method': 'mtn_momo',
            'mobile_number': '0780000000',
        }

        with override_settings(
            PAYMENT_MODE='sandbox',
            MTN_MOMO_BASE_URL='https://sandbox.momodeveloper.mtn.com',
            MTN_MOMO_TARGET_ENVIRONMENT='sandbox',
            MTN_MOMO_SUBSCRIPTION_KEY='test-subscription',
            MTN_MOMO_API_USER='test-user',
            MTN_MOMO_API_KEY='test-key',
        ):
            with patch('shop.views.initiate_mobile_payment', return_value='provider-ref') as initiate:
                first = self.client.post(reverse('shop:checkout'), payload)
                second = self.client.post(reverse('shop:checkout'), payload)

        payment = Payment.objects.get(order__user=user)
        self.assertEqual(Order.objects.filter(user=user).count(), 1)
        self.assertEqual(initiate.call_count, 1)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 1)
        self.assertRedirects(
            first,
            reverse('shop:payment_status', args=[payment.reference]),
        )
        self.assertRedirects(
            second,
            reverse('shop:payment_status', args=[payment.reference]),
        )

    @override_settings(
        DEBUG=True,
        PAYMENT_MODE='demo',
        PAYMENT_DEMO_RESULT='paid',
    )
    @patch('shop.payments._json_request')
    def test_demo_mobile_payment_is_labeled_and_never_calls_provider(self, request_json):
        user, _profile = self.create_complete_customer()
        self.client.force_login(user)
        self.add_product_to_cart()
        checkout = self.client.get(reverse('shop:checkout'))
        self.assertContains(checkout, 'MTN Mobile Money (Demo)')
        self.assertContains(checkout, 'Airtel Money (Demo)')
        self.assertContains(checkout, 'Cash on delivery')
        self.assertNotContains(checkout, 'DEMO MODE: mobile-money results are simulated.')
        self.assertNotContains(checkout, 'Mobile-money requests use the phone number above.')
        self.assertContains(checkout, 'fa-mobile-screen-button')

        response = self.client.post(reverse('shop:checkout'), {
            'checkout_token': checkout.context['checkout_token'],
            'action': 'continue',
            'method': 'mtn_momo',
            'mobile_number': '0780000000',
        })
        payment = Payment.objects.get(order__user=user)
        self.assertRedirects(
            response,
            reverse('shop:payment_status', args=[payment.reference]),
        )
        self.client.post(
            reverse('shop:payment_status', args=[payment.reference]),
            {'action': 'check_status'},
        )
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'paid')
        status_page = self.client.get(reverse('shop:payment_status', args=[payment.reference]))
        self.assertContains(status_page, 'MTN Mobile Money (Demo)')
        self.assertContains(status_page, 'Paid')
        self.assertNotContains(status_page, 'Demo result: paid.')
        self.assertNotContains(status_page, 'DEMO MODE: this is a simulated result.')
        self.assertNotContains(status_page, 'Waiting for payment verification')
        self.assertNotContains(status_page, 'This demo uses the server-side simulated outcome')
        self.assertNotContains(status_page, 'Your payment has been verified.')
        request_json.assert_not_called()

    @override_settings(PAYMENT_WEBHOOK_SECRET='test-webhook-secret')
    @patch('shop.views.get_mobile_payment_status', return_value='paid')
    def test_signed_webhook_verifies_with_provider_and_is_idempotent(self, provider_status):
        user, _profile = self.create_complete_customer()
        order = Order.objects.create(
            user=user,
            full_name='Test Customer',
            email=user.email,
            phone='0780000000',
            address='Market Road',
            city='',
            total_price=Decimal('5.00'),
        )
        payment = Payment.objects.create(
            order=order,
            method='mtn_momo',
            status='processing',
            amount=order.total_price,
            provider_transaction_id='provider-ref',
        )
        body = json.dumps({'externalId': payment.reference.hex}).encode('utf-8')
        signature = hmac.new(
            b'test-webhook-secret',
            body,
            hashlib.sha256,
        ).hexdigest()

        response = self.client.post(
            reverse('shop:payment_webhook', args=['mtn_momo']),
            data=body,
            content_type='application/json',
            HTTP_X_PAYMENT_SIGNATURE=signature,
        )
        self.assertEqual(response.status_code, 200)
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'paid')
        self.assertEqual(provider_status.call_count, 1)

        duplicate = self.client.post(
            reverse('shop:payment_webhook', args=['mtn_momo']),
            data=body,
            content_type='application/json',
            HTTP_X_PAYMENT_SIGNATURE=signature,
        )
        self.assertEqual(duplicate.status_code, 200)
        self.assertTrue(duplicate.json()['duplicate'])
        self.assertEqual(provider_status.call_count, 1)

    def test_webhook_rejects_missing_or_invalid_signature(self):
        response = self.client.post(
            reverse('shop:payment_webhook', args=['mtn_momo']),
            data=b'{}',
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 403)

    def test_paid_payment_receipt_and_customer_payment_history_are_private(self):
        user, _profile = self.create_complete_customer()
        order = Order.objects.create(
            user=user,
            full_name='Test Customer',
            email=user.email,
            phone='0780000000',
            address='Market Road',
            city='',
            total_price=Decimal('5.00'),
        )
        payment = Payment.objects.create(
            order=order,
            method='cash_on_delivery',
            status='paid',
            amount=order.total_price,
        )

        self.client.force_login(user)
        self.assertContains(
            self.client.get(reverse('shop:my_payments')),
            str(payment.reference),
        )
        self.assertEqual(
            self.client.get(reverse('shop:payment_receipt', args=[payment.reference])).status_code,
            200,
        )

        other_user = User.objects.create_user(username='other', password='strong-pass-123')
        self.client.force_login(other_user)
        self.assertEqual(
            self.client.get(reverse('shop:payment_status', args=[payment.reference])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse('shop:payment_receipt', args=[payment.reference])).status_code,
            404,
        )
