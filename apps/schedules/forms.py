import json
from zoneinfo import ZoneInfo

from croniter import croniter
from django import forms
from django.utils import timezone

from apps.connected.models import AccountGroup, ConnectedAccount
from apps.schedules.models import Schedule, ScheduleKind
from apps.workflows.models import WorkflowStatus, WorkflowTemplate


class ScheduleForm(forms.ModelForm):
    variables_json = forms.CharField(
        required=False, widget=forms.Textarea(attrs={"rows": 3}),
        label="Run variables (JSON)", help_text='e.g. {"message": "Weekly sync"}',
    )

    class Meta:
        model = Schedule
        fields = [
            "name", "template", "kind", "run_at", "every_seconds", "cron_expr",
            "timezone_name", "jitter_override_seconds", "target_group",
        ]
        widgets = {"run_at": forms.DateTimeInput(attrs={"type": "datetime-local"})}

    def __init__(self, *args, organization=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.organization = organization
        self.fields["template"].queryset = WorkflowTemplate.objects.filter(
            organization=organization, status=WorkflowStatus.PUBLISHED
        )
        self.fields["target_group"].queryset = AccountGroup.objects.filter(organization=organization)
        self.fields["target_group"].required = False
        if self.instance.pk:
            self.fields["variables_json"].initial = json.dumps(self.instance.variables or {})

    def clean_timezone_name(self):
        name = self.cleaned_data.get("timezone_name") or "UTC"
        try:
            ZoneInfo(name)
        except Exception as exc:
            raise forms.ValidationError(f"Unknown timezone '{name}'.") from exc
        return name

    def clean_variables_json(self):
        raw = self.cleaned_data.get("variables_json") or ""
        if not raw.strip():
            return {}
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise forms.ValidationError(f"Invalid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise forms.ValidationError("Variables must be a JSON object.")
        return data

    def clean(self):
        cleaned = super().clean()
        kind = cleaned.get("kind")
        if kind == ScheduleKind.ONCE:
            run_at = cleaned.get("run_at")
            if not run_at:
                self.add_error("run_at", "One-time schedules need a date/time.")
            elif run_at <= timezone.now():
                self.add_error("run_at", "The time must be in the future.")
        elif kind == ScheduleKind.INTERVAL:
            every = cleaned.get("every_seconds")
            if not every or every < 60:
                self.add_error("every_seconds", "Interval must be at least 60 seconds.")
        elif kind == ScheduleKind.CRON:
            expr = cleaned.get("cron_expr") or ""
            if not expr or not croniter.is_valid(expr):
                self.add_error("cron_expr", "Enter a valid cron expression (e.g. 0 9 * * 1-5).")
        template = cleaned.get("template")
        group = cleaned.get("target_group")
        if template and group and group.organization_id != template.organization_id:
            self.add_error("target_group", "Group belongs to a different organization.")
        return cleaned


def parse_selected_account_ids(request, organization) -> list[ConnectedAccount]:
    ids = request.POST.getlist("target_account_ids")
    return list(ConnectedAccount.objects.filter(organization=organization, id__in=ids))
