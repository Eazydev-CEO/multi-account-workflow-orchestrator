from django import forms
from django.contrib.auth import password_validation

from apps.accounts.models import User


class RegistrationForm(forms.Form):
    display_name = forms.CharField(max_length=120, label="Your name")
    email = forms.EmailField()
    password1 = forms.CharField(widget=forms.PasswordInput, label="Password")
    password2 = forms.CharField(widget=forms.PasswordInput, label="Confirm password")
    organization_name = forms.CharField(
        max_length=120,
        label="Organization name",
        help_text="Your first workspace. You can create or join more later.",
    )

    def clean_email(self):
        email = self.cleaned_data["email"].lower().strip()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("An account with this email already exists.")
        return email

    def clean(self):
        cleaned = super().clean()
        pw1, pw2 = cleaned.get("password1"), cleaned.get("password2")
        if pw1 and pw2 and pw1 != pw2:
            self.add_error("password2", "Passwords do not match.")
        elif pw1:
            temp_user = User(email=cleaned.get("email", ""), display_name=cleaned.get("display_name", ""))
            password_validation.validate_password(pw1, temp_user)
        return cleaned


class LoginForm(forms.Form):
    email = forms.EmailField()
    password = forms.CharField(widget=forms.PasswordInput)


class ProfileForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ["display_name"]
