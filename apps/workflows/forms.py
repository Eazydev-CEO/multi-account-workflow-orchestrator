import json

from django import forms

from apps.providers.registry import provider_choices
from apps.workflows.models import WorkflowTemplate


class WorkflowTemplateForm(forms.ModelForm):
    definition_json = forms.CharField(
        widget=forms.HiddenInput, required=False,
        help_text="Serialized by the step builder UI.",
    )

    class Meta:
        model = WorkflowTemplate
        fields = [
            "name", "description", "provider", "trigger_type", "requires_approval",
            "max_retries", "backoff_base_seconds", "backoff_max_seconds",
            "per_account_concurrency", "global_concurrency", "jitter_seconds",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["provider"] = forms.ChoiceField(choices=provider_choices(), label="Provider")
        if self.instance.pk:
            self.fields["definition_json"].initial = json.dumps(self.instance.draft_definition or {})

    def clean_max_retries(self):
        value = self.cleaned_data["max_retries"]
        if value > 10:
            raise forms.ValidationError("Maximum 10 retries.")
        return value

    def clean_backoff_base_seconds(self):
        value = self.cleaned_data["backoff_base_seconds"]
        if not (0.1 <= value <= 3600):
            raise forms.ValidationError("Base backoff must be between 0.1 and 3600 seconds.")
        return value

    def clean_backoff_max_seconds(self):
        value = self.cleaned_data["backoff_max_seconds"]
        if not (1 <= value <= 86400):
            raise forms.ValidationError("Max backoff must be between 1 and 86400 seconds.")
        return value

    def clean_per_account_concurrency(self):
        value = self.cleaned_data["per_account_concurrency"]
        if not (1 <= value <= 10):
            raise forms.ValidationError("Per-account concurrency must be 1–10.")
        return value

    def clean_global_concurrency(self):
        value = self.cleaned_data["global_concurrency"]
        if not (1 <= value <= 200):
            raise forms.ValidationError("Global concurrency must be 1–200.")
        return value

    def clean_jitter_seconds(self):
        value = self.cleaned_data["jitter_seconds"]
        if value > 6 * 3600:
            raise forms.ValidationError("Load Distribution Window may be at most 6 hours.")
        return value

    def clean_definition_json(self):
        raw = self.cleaned_data.get("definition_json") or ""
        if not raw.strip():
            return {}
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise forms.ValidationError(f"Definition is not valid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise forms.ValidationError("Definition must be a JSON object.")
        return data
