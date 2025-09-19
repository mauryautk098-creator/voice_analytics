from django import forms
from django.contrib.auth.models import User
from django.contrib.auth.forms import UserCreationForm
from .models import UserProfile, Company

class LoginForm(forms.Form):
    employee_id = forms.CharField(
        label="Employee ID",
        max_length=30,
        widget=forms.TextInput(attrs={'placeholder': 'Enter your Employee ID'}),
        
    )
    password = forms.CharField(
        widget=forms.PasswordInput(attrs={'class': 'form-control', 'placeholder': 'Enter Password'}),
        label="Password"
    )

class UserSignupForm(UserCreationForm):
   
    employee_id = forms.CharField(
        max_length=12,
        required=True,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Employee ID'})
    )
    otp = forms.CharField(
    max_length=4,
    min_length=4,
    required=True,
    widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'OTP'})
)


    
    def clean_otp(self):
        otp = self.cleaned_data.get('otp')
        if not otp.isdigit():
            raise forms.ValidationError("OTP must be numeric.")
        return otp


    class Meta:
        model = User
        fields = ('employee_id', 'password1', 'password2', 'otp')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        
        for field_name, field in self.fields.items():
            field.widget.attrs.update({'class': 'form-control'})

        
        self.fields['employee_id'].widget.attrs.update({'id': 'id_employee_id', 'placeholder': 'Employee ID'})
        self.fields['password1'].widget.attrs.update({'id': 'id_password1', 'placeholder': 'Password'})
        self.fields['password2'].widget.attrs.update({'id': 'id_password2', 'placeholder': 'Confirm Password'})
        self.fields['otp'].widget.attrs.update({'id': 'id_otp', 'placeholder': 'OTP'})

    def save(self, commit=True, company=None, role='user'):
        user = super().save(commit=False)
        user.username = user.email  # ✅ or any logic you want for username
        if commit:
            user.save()
            profile, created = UserProfile.objects.get_or_create(user=user)

        # ✅ Save employee_id to profile
            profile.employee_id = self.cleaned_data['employee_id']

        # ✅ Save additional optional fields if present
            extra_fields = [
                'designation', 'company', 'phone_number',
                'client_name', 'process', 'sub_process',
                'primary_language', 'secondary_language', 'profile_photo'
            ]
            for field in extra_fields:
                if field in self.cleaned_data:
                    setattr(profile, field, self.cleaned_data[field])

            profile.role = role
            profile.save()
        return user

