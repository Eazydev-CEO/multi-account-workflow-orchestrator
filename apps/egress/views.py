from django import forms
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from apps.audits.services import record_audit
from apps.core.rbac import Perm, org_permission_required
from apps.egress.models import EgressProfile
from apps.egress.tasks import check_profile
from apps.providers.registry import provider_choices


class EgressProfileForm(forms.ModelForm):
    assigned = forms.MultipleChoiceField(
        required=False, widget=forms.CheckboxSelectMultiple, label="Assigned providers"
    )

    class Meta:
        model = EgressProfile
        fields = ["name", "region", "route_type", "health_check_url", "is_active", "notes"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["assigned"].choices = provider_choices()
        if self.instance.pk:
            self.fields["assigned"].initial = self.instance.assigned_providers


@org_permission_required(Perm.VIEW_DASHBOARD)
def profile_list(request):
    profiles = EgressProfile.objects.filter(organization=request.organization)
    return render(request, "egress/profile_list.html", {"profiles": profiles})


@org_permission_required(Perm.MANAGE_EGRESS)
@require_http_methods(["GET", "POST"])
def profile_create(request):
    return _profile_form(request, None)


@org_permission_required(Perm.MANAGE_EGRESS)
@require_http_methods(["GET", "POST"])
def profile_edit(request, pk):
    profile = get_object_or_404(EgressProfile, pk=pk, organization=request.organization)
    return _profile_form(request, profile)


def _profile_form(request, profile):
    form = EgressProfileForm(request.POST or None, instance=profile)
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        obj.organization = request.organization
        obj.assigned_providers = form.cleaned_data.get("assigned", [])
        obj.save()
        record_audit(
            actor=request.user, organization=request.organization,
            action="egress.profile_saved", target=obj,
            metadata={"route_type": obj.route_type, "providers": obj.assigned_providers},
        )
        messages.success(request, f"Egress profile '{obj.name}' saved.")
        return redirect("egress:list")
    return render(request, "egress/profile_form.html", {"form": form, "profile": profile})


@org_permission_required(Perm.MANAGE_EGRESS)
@require_http_methods(["POST"])
def profile_check(request, pk):
    profile = get_object_or_404(EgressProfile, pk=pk, organization=request.organization)
    check_profile(profile)
    messages.info(request, f"Health check: {profile.health_status} — {profile.last_check_detail}")
    return redirect("egress:list")


@org_permission_required(Perm.MANAGE_EGRESS)
@require_http_methods(["POST"])
def profile_delete(request, pk):
    profile = get_object_or_404(EgressProfile, pk=pk, organization=request.organization)
    record_audit(
        actor=request.user, organization=request.organization,
        action="egress.profile_deleted", target=profile, metadata={"name": profile.name},
    )
    profile.delete()
    messages.success(request, "Egress profile deleted.")
    return redirect("egress:list")
