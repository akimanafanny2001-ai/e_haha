from django.contrib import admin
from django.utils.html import format_html
from .models import (
    Category,
    CustomerProfile,
    HomepageImage,
    Order,
    OrderItem,
    Payment,
    PaymentStatusHistory,
    Product,
    StorePaymentSettings,
)
from .payments import PaymentTransitionError, transition_payment


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ['name', 'slug', 'created_at']
    prepopulated_fields = {'slug': ('name',)}


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = [
        'name',
        'image_preview',
        'category',
        'price',
        'unit',
        'stock',
        'stock_alert',
        'is_available',
        'is_featured',
    ]
    list_filter = ['is_available', 'is_featured', 'category']
    list_editable = ['price', 'stock', 'is_available', 'is_featured']
    readonly_fields = ['image_preview']
    prepopulated_fields = {'slug': ('name',)}
    search_fields = ['name', 'description']

    @admin.display(description='Product photo')
    def image_preview(self, product):
        if not product or not product.image:
            return 'No photo uploaded'
        return format_html(
            '<img src="{}" alt="{}" style="max-width:80px;max-height:60px;object-fit:contain">',
            product.image.url,
            product.name,
        )

    @admin.display(description='Stock alert', ordering='stock')
    def stock_alert(self, product):
        if product.stock_status == 'out_of_stock':
            return format_html(
                '<strong style="color:{}">{}</strong>',
                '#b91c1c',
                'Out of stock',
            )
        if product.stock_status == 'low_stock':
            return format_html(
                '<strong style="color:{}">{}</strong>',
                '#b45309',
                'Low stock',
            )
        return 'In stock'


@admin.register(HomepageImage)
class HomepageImageAdmin(admin.ModelAdmin):
    list_display = ['alt_text', 'is_active', 'sort_order']
    list_editable = ['is_active', 'sort_order']
    list_filter = ['is_active']
    ordering = ['sort_order', 'id']


@admin.register(CustomerProfile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ['user', 'phone', 'district', 'sector']


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = [
        'id',
        'user',
        'full_name',
        'email',
        'payment_method',
        'total_price',
        'status',
        'created_at',
    ]
    list_filter = ['status', 'created_at']
    inlines = [OrderItemInline]

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('user', 'payment')

    @admin.display(description='Payment method')
    def payment_method(self, order):
        try:
            return order.payment.get_method_display()
        except Payment.DoesNotExist:
            return 'Not selected'


class PaymentStatusHistoryInline(admin.TabularInline):
    model = PaymentStatusHistory
    extra = 0
    can_delete = False
    fields = ['old_status', 'new_status', 'changed_by', 'source', 'note', 'created_at']
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = [
        'order',
        'customer',
        'method',
        'status',
        'amount',
        'reference',
        'provider_transaction_id',
        'mobile_number',
        'bank_transfer_reference',
        'created_at',
        'paid_at',
    ]
    list_filter = ['method', 'status', 'created_at']
    search_fields = [
        'order__id',
        'order__user__username',
        'order__user__email',
        'reference',
        'provider_transaction_id',
        'bank_transfer_reference',
    ]
    actions = [
        'mark_cash_on_delivery_received',
        'approve_bank_transfer',
        'reject_bank_transfer',
        'record_refund',
    ]
    inlines = [PaymentStatusHistoryInline]
    readonly_fields = [
        'order',
        'method',
        'status',
        'amount',
        'reference',
        'provider_transaction_id',
        'mobile_number',
        'bank_transfer_reference',
        'created_at',
        'updated_at',
        'paid_at',
    ]

    @admin.display(description='Customer')
    def customer(self, payment):
        return payment.order.user

    def _transition_selected(self, request, queryset, expected_status, new_status, note):
        updated = 0
        skipped = 0
        for payment in queryset.select_related('order'):
            if payment.status != expected_status:
                skipped += 1
                continue
            try:
                _payment, changed = transition_payment(
                    payment,
                    new_status,
                    changed_by=request.user,
                    source='admin',
                    note=note,
                )
            except PaymentTransitionError:
                skipped += 1
                continue
            updated += int(changed)
        self.message_user(
            request,
            f'Updated {updated} payment(s); skipped {skipped} payment(s) in other states.',
        )

    @admin.action(description='Confirm selected cash-on-delivery payments')
    def mark_cash_on_delivery_received(self, request, queryset):
        self._transition_selected(
            request,
            queryset.filter(method='cash_on_delivery'),
            'pending',
            'paid',
            'Cash received by staff.',
        )

    @admin.action(description='Approve selected bank transfers after bank reconciliation')
    def approve_bank_transfer(self, request, queryset):
        self._transition_selected(
            request,
            queryset.filter(method='bank_transfer'),
            'pending_verification',
            'paid',
            'Transfer verified against the bank statement.',
        )

    @admin.action(description='Reject selected bank transfer submissions')
    def reject_bank_transfer(self, request, queryset):
        self._transition_selected(
            request,
            queryset.filter(method='bank_transfer'),
            'pending_verification',
            'failed',
            'Transfer could not be verified against the bank statement.',
        )

    @admin.action(description='Record selected paid payments as refunded')
    def record_refund(self, request, queryset):
        self._transition_selected(
            request,
            queryset,
            'paid',
            'refunded',
            'Refund was recorded by an administrator; provider refund must be issued separately.',
        )


@admin.register(StorePaymentSettings)
class StorePaymentSettingsAdmin(admin.ModelAdmin):
    fieldsets = [
        ('Bank transfer details', {
            'fields': [
                'bank_name',
                'bank_account_name',
                'bank_account_number',
                'bank_branch',
                'bank_instructions',
            ],
        }),
        ('Delivery', {'fields': ['delivery_fee']}),
    ]

    def has_add_permission(self, request):
        return not StorePaymentSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False