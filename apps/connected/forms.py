from django import forms

from apps.connected.models import AccountGroup, ConnectedAccount
from apps.providers.registry import provider_choices


class ConnectedAccountForm(forms.ModelForm):
    api_token = forms.CharField(
        required=False,
        widget=forms.PasswordInput(render_value=False),
        label="API token / OAuth access token",
        help_text="Stored encrypted. Leave blank when editing to keep the current token.",
    )
    tags_csv = forms.CharField(
        required=False, label="Tags",
        help_text="Comma-separated, e.g. premium, lagos",
    )

    class Meta:
        model = ConnectedAccount
        fields = ["name", "provider", "external_id", "notes"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["provider"] = forms.ChoiceField(choices=provider_choices())
        if self.instance.pk:
            self.fields["provider"].disabled = True
            self.fields["tags_csv"].initial = ", ".join(self.instance.tags or [])

    def clean_tags_csv(self):
        raw = self.cleaned_data.get("tags_csv", "")
        tags = [t.strip().lower() for t in raw.split(",") if t.strip()]
        if len(tags) > 20:
            raise forms.ValidationError("Maximum 20 tags.")
        return tags


class AccountGroupForm(forms.ModelForm):
    class Meta:
        model = AccountGroup
        fields = ["name", "description", "is_dynamic"]

    filter_provider = forms.CharField(required=False)
    filter_status = forms.MultipleChoiceField(
        required=False,
        choices=[
            ("active", "Active"), ("paused", "Paused"),
            ("needs_attention", "Needs Attention"),
            ("disconnected", "Disconnected"), ("archived", "Archived"),
        ],
        widget=forms.CheckboxSelectMultiple,
    )
    filter_health = forms.MultipleChoiceField(
        required=False,
        choices=[("healthy", "Healthy"), ("degraded", "Degraded"), ("failing", "Failing"),
                 ("unknown", "Unknown")],
        widget=forms.CheckboxSelectMultiple,
    )
    filter_tags = forms.CharField(required=False, help_text="Comma-separated tags")
    filter_capability = forms.CharField(required=False)

    def build_filters(self) -> dict:
        spec: dict = {}
        if self.cleaned_data.get("filter_provider"):
            spec["provider"] = self.cleaned_data["filter_provider"]
        if self.cleaned_data.get("filter_status"):
            spec["status"] = self.cleaned_data["filter_status"]
        if self.cleaned_data.get("filter_health"):
            spec["health"] = self.cleaned_data["filter_health"]
        raw_tags = (self.cleaned_data.get("filter_tags") or "").split(",")
        tags = [t.strip().lower() for t in raw_tags if t.strip()]
        if tags:
            spec["tags"] = tags
        if self.cleaned_data.get("filter_capability"):
            spec["capability"] = self.cleaned_data["filter_capability"].strip()
        return spec
