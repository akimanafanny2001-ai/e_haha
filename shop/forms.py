from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User
from django.core.validators import RegexValidator
from .payments import (
    is_payment_demo_mode,
    is_payment_method_configured,
    is_payment_sandbox_mode,
)
from .models import CustomerProfile, Order, StorePaymentSettings


PHONE_VALIDATOR = RegexValidator(
    regex=r'^\+?[0-9]{9,15}$',
    message='Enter a phone number with 9 to 15 digits, optionally starting with +.',
)


class PhoneNumberInput(forms.TextInput):
    input_type = 'tel'


PHONE_WIDGET = PhoneNumberInput(attrs={
    'inputmode': 'numeric',
    'pattern': r'\+?[0-9]{9,15}',
    'maxlength': '16',
    'autocomplete': 'tel',
    'oninput': "this.value=this.value.replace(/[^0-9+]/g,'').replace(/(?!^)\\+/g,'')",
})


class RegisterForm(UserCreationForm):
    email = forms.EmailField(required=True)
    first_name = forms.CharField(max_length=50)
    last_name = forms.CharField(max_length=50)
    phone = forms.CharField(
        max_length=16,
        required=True,
        validators=[PHONE_VALIDATOR],
        widget=PHONE_WIDGET,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['username'].help_text = ''

    class Meta:
        model = User
        fields = ['username', 'first_name', 'last_name', 'email', 'phone', 'password1', 'password2']

    def clean_email(self):
        email = self.cleaned_data['email']
        if User.objects.filter(email=email).exists():
            raise forms.ValidationError("This email is already registered.")
        return email

    def save(self, commit=True):
        user = super().save(commit=False)
        user.email = self.cleaned_data['email']
        user.first_name = self.cleaned_data['first_name']
        user.last_name = self.cleaned_data['last_name']
        if commit:
            user.save()
            CustomerProfile.objects.create(
                user=user,
                phone=self.cleaned_data.get('phone', '')
            )
        return user


class LoginForm(forms.Form):
    username = forms.CharField(max_length=150)
    password = forms.CharField(widget=forms.PasswordInput)


class CheckoutForm(forms.Form):
    full_name = forms.CharField(max_length=200, label='Full name')
    email = forms.EmailField(label='Email address')
    phone = forms.CharField(
        max_length=16,
        label='Phone number',
        validators=[PHONE_VALIDATOR],
        widget=PHONE_WIDGET,
    )
    district = forms.CharField(max_length=100)
    sector = forms.CharField(max_length=100)
    cell = forms.CharField(max_length=100)
    village = forms.CharField(max_length=100)
    address = forms.CharField(
        max_length=255,
        label='Detailed delivery address',
        widget=forms.Textarea(attrs={'rows': 3, 'placeholder': 'Street, house number, or directions'}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        placeholders = {
            'full_name': 'Full name',
            'email': 'Email address',
            'phone': 'Phone number',
            'district': 'District',
            'sector': 'Sector',
            'cell': 'Cell',
            'village': 'Village',
        }
        for field_name, placeholder in placeholders.items():
            self.fields[field_name].widget.attrs['placeholder'] = placeholder


class PaymentMethodForm(forms.Form):
    payment_methods = (
        ('mtn_momo', 'MTN Mobile Money'),
        ('airtel_money', 'Airtel Money'),
        ('cash_on_delivery', 'Cash on delivery'),
        ('bank_transfer', 'Bank transfer'),
    )
    method = forms.ChoiceField(
        choices=(),
        widget=forms.RadioSelect(attrs={'class': 'payment-method-input'}),
        initial='cash_on_delivery',
    )
    mobile_number = forms.CharField(
        required=False,
        max_length=16,
        label='Mobile-money phone number',
        validators=[PHONE_VALIDATOR],
        widget=PhoneNumberInput(attrs={
            **PHONE_WIDGET.attrs,
            'placeholder': '0781234567',
        }),
    )
    bank_transfer_reference = forms.CharField(
        required=False,
        max_length=100,
        label='Bank transfer reference',
        widget=forms.TextInput(attrs={'placeholder': 'Reference from your bank'}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        available_methods = []
        self.unavailable_methods = []
        self.bank_transfer_unavailable = False
        for method, label in self.payment_methods:
            if is_payment_demo_mode() and method in ('mtn_momo', 'airtel_money'):
                available_methods.append((method, f'{label} (Demo)'))
                continue
            if method == 'cash_on_delivery' or (
                method in ('mtn_momo', 'airtel_money')
                and is_payment_method_configured(method)
            ):
                if is_payment_sandbox_mode() and method in ('mtn_momo', 'airtel_money'):
                    label = f'{label} (Sandbox)'
                available_methods.append((method, label))
            elif method == 'bank_transfer' and StorePaymentSettings.objects.exclude(
                bank_name='',
            ).exclude(
                bank_account_name='',
            ).exclude(
                bank_account_number='',
            ).exists():
                available_methods.append((method, label))
            elif method == 'bank_transfer':
                self.bank_transfer_unavailable = True
            else:
                self.unavailable_methods.append(label)
        self.fields['method'].choices = available_methods

    def clean(self):
        cleaned_data = super().clean()
        method = cleaned_data.get('method')
        if (
            method in ('mtn_momo', 'airtel_money')
            and not cleaned_data.get('mobile_number')
            and 'mobile_number' not in self.errors
        ):
            self.add_error('mobile_number', 'Enter the phone number for this mobile-money account.')
        if method == 'bank_transfer' and not cleaned_data.get('bank_transfer_reference'):
            self.add_error(
                'bank_transfer_reference',
                'Enter the bank transfer reference so your payment can be verified.',
            )
        return cleaned_data


class ProfileForm(forms.ModelForm):
    first_name = forms.CharField(max_length=150, label='First name')
    last_name = forms.CharField(max_length=150, label='Last name')
    email = forms.EmailField(label='Email address')
    phone = forms.CharField(
        max_length=16,
        required=False,
        validators=[PHONE_VALIDATOR],
        widget=PHONE_WIDGET,
    )

    class Meta:
        model = CustomerProfile
        fields = [
            'first_name',
            'last_name',
            'email',
            'phone',
            'address',
            'city',
            'district',
            'sector',
            'cell',
            'village',
            'avatar',
        ]
        labels = {'address': 'Detailed delivery address'}

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)
        if self.user is None and self.instance.pk:
            self.user = self.instance.user
        if self.user is not None:
            self.fields['first_name'].initial = self.user.first_name
            self.fields['last_name'].initial = self.user.last_name
            self.fields['email'].initial = self.user.email

    def clean_email(self):
        email = self.cleaned_data['email']
        users_with_email = User.objects.filter(email__iexact=email)
        if self.user is not None:
            users_with_email = users_with_email.exclude(pk=self.user.pk)
        if users_with_email.exists():
            raise forms.ValidationError('This email is already registered.')
        return email

    def save(self, commit=True):
        profile = super().save(commit=False)
        if self.user is not None:
            profile.user = self.user
        if commit:
            profile.save()
            self.save_m2m()
            profile.user.first_name = self.cleaned_data['first_name']
            profile.user.last_name = self.cleaned_data['last_name']
            profile.user.email = self.cleaned_data['email']
            profile.user.save(update_fields=['first_name', 'last_name', 'email'])
        return profile