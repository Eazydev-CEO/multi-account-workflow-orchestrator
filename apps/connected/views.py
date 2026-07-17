from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from apps.connected import services
from apps.connected.forms import AccountGroupForm, ConnectedAccountForm
from apps.connected.models import AccountGroup, AccountStatus, ConnectedAccount
from apps.core.rbac import Perm, org_permission_required

SORTABLE = {"name": "name", "-name": "-name", "status": "status", "provider": "provider",
            "synced": "last_synced_at", "-synced": "-last_synced_at",
            "created": "created_at", "-created": "-created_at"}


@org_permission_required(Perm.VIEW_ACCOUNTS)
def account_list(request):
    qs = ConnectedAccount.objects.filter(organization=request.organization)
    query = (request.GET.get("q") or "").strip()
    status = request.GET.get("status") or ""
    provider = request.GET.get("provider") or ""
    health = request.GET.get("health") or ""
    sort = request.GET.get("sort") or "name"

    if query:
        qs = qs.filter(Q(name__icontains=query) | Q(external_id__icontains=query) | Q(notes__icontains=query))
    if status:
        qs = qs.filter(status=status)
    if provider:
        qs = qs.filter(provider=provider)
    if health:
        qs = qs.filter(health=health)
    qs = qs.order_by(SORTABLE.get(sort, "name"))

    page = Paginator(qs, 20).get_page(request.GET.get("page"))
    providers = (
        ConnectedAccount.objects.filter(organization=request.organization)
        .values_list("provider", flat=True).distinct()
    )
    return render(
        request,
        "connected/account_list.html",
        {
            "page": page,
            "q": query,
            "status": status,
            "provider": provider,
            "health": health,
            "sort": sort,
            "providers": providers,
            "statuses": AccountStatus.choices,
        },
    )


@org_permission_required(Perm.MANAGE_ACCOUNTS)
@require_http_methods(["GET", "POST"])
def account_create(request):
    form = ConnectedAccountForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        token = form.cleaned_data.get("api_token") or ""
        exists = ConnectedAccount.objects.filter(
            organization=request.organization,
            provider=form.cleaned_data["provider"],
            external_id=form.cleaned_data["external_id"],
        ).exists()
        if exists:
            form.add_error("external_id", "This account is already connected in this organization.")
        else:
            account, ok, detail = services.connect_account(
                organization=request.organization,
                user=request.user,
                name=form.cleaned_data["name"],
                provider=form.cleaned_data["provider"],
                external_id=form.cleaned_data["external_id"],
                credentials={"api_token": token} if token else {},
                notes=form.cleaned_data.get("notes", ""),
                tags=form.cleaned_data.get("tags_csv", []),
            )
            level = messages.success if ok else messages.warning
            level(request, f"Account added. Connection check: {detail}")
            return redirect("connected:detail", pk=account.pk)
    return render(request, "connected/account_form.html", {"form": form, "is_create": True})


@org_permission_required(Perm.VIEW_ACCOUNTS)
def account_detail(request, pk):
    account = get_object_or_404(ConnectedAccount, pk=pk, organization=request.organization)
    jobs = account.jobs.select_related("run", "run__template").order_by("-created_at")[:15]
    return render(request, "connected/account_detail.html", {"account": account, "jobs": jobs})


@org_permission_required(Perm.MANAGE_ACCOUNTS)
@require_http_methods(["GET", "POST"])
def account_edit(request, pk):
    account = get_object_or_404(ConnectedAccount, pk=pk, organization=request.organization)
    form = ConnectedAccountForm(request.POST or None, instance=account)
    if request.method == "POST" and form.is_valid():
        account = form.save(commit=False)
        account.tags = form.cleaned_data.get("tags_csv", [])
        token = form.cleaned_data.get("api_token") or ""
        if token:
            creds = account.get_credentials()
            creds["api_token"] = token
            account.set_credentials(creds)
        account.save()
        from apps.audits.services import record_audit

        record_audit(
            actor=request.user, organization=request.organization,
            action="account.updated", target=account,
            metadata={"token_rotated": bool(token)},
        )
        messages.success(request, "Account updated.")
        return redirect("connected:detail", pk=account.pk)
    return render(
        request, "connected/account_form.html",
        {"form": form, "is_create": False, "account": account},
    )


def _account_action(request, pk):
    return get_object_or_404(ConnectedAccount, pk=pk, organization=request.organization)


@org_permission_required(Perm.MANAGE_ACCOUNTS)
@require_http_methods(["POST"])
def account_check(request, pk):
    account = _account_action(request, pk)
    ok, detail = services.run_connection_check(account)
    (messages.success if ok else messages.warning)(request, f"Connection check: {detail}")
    return redirect("connected:detail", pk=pk)


@org_permission_required(Perm.MANAGE_ACCOUNTS)
@require_http_methods(["POST"])
def account_reconnect(request, pk):
    account = _account_action(request, pk)
    token = request.POST.get("api_token") or ""
    ok, detail = services.reconnect_account(
        account, request.user, credentials={"api_token": token} if token else None
    )
    (messages.success if ok else messages.warning)(request, f"Reconnect: {detail}")
    return redirect("connected:detail", pk=pk)


@org_permission_required(Perm.MANAGE_ACCOUNTS)
@require_http_methods(["POST"])
def account_disconnect(request, pk):
    account = _account_action(request, pk)
    services.disconnect_account(account, request.user)
    messages.success(request, f"'{account.name}' disconnected and local credentials removed.")
    return redirect("connected:detail", pk=pk)


@org_permission_required(Perm.MANAGE_ACCOUNTS)
@require_http_methods(["POST"])
def account_set_status(request, pk):
    account = _account_action(request, pk)
    status = request.POST.get("status")
    allowed = {AccountStatus.ACTIVE, AccountStatus.PAUSED, AccountStatus.ARCHIVED}
    if status not in allowed:
        messages.error(request, "Invalid status change.")
    else:
        services.set_account_status(account, request.user, status)
        messages.success(request, f"Status set to {status}.")
    return redirect("connected:detail", pk=pk)


# ------------------------------------------------------------------ groups
@org_permission_required(Perm.VIEW_ACCOUNTS)
def group_list(request):
    groups = AccountGroup.objects.filter(organization=request.organization).prefetch_related("accounts")
    rows = [{"group": g, "count": g.resolve_accounts().count()} for g in groups]
    return render(request, "connected/group_list.html", {"rows": rows})


@org_permission_required(Perm.MANAGE_GROUPS)
@require_http_methods(["GET", "POST"])
def group_create(request):
    return _group_form(request, group=None)


@org_permission_required(Perm.MANAGE_GROUPS)
@require_http_methods(["GET", "POST"])
def group_edit(request, pk):
    group = get_object_or_404(AccountGroup, pk=pk, organization=request.organization)
    return _group_form(request, group=group)


def _group_form(request, group):
    form = AccountGroupForm(request.POST or None, instance=group)
    org_accounts = ConnectedAccount.objects.filter(organization=request.organization).order_by("name")
    if group and not form.is_bound:
        spec = group.filters or {}
        form.fields["filter_provider"].initial = spec.get("provider", "")
        form.fields["filter_status"].initial = spec.get("status", [])
        form.fields["filter_health"].initial = spec.get("health", [])
        form.fields["filter_tags"].initial = ", ".join(spec.get("tags", []))
        form.fields["filter_capability"].initial = spec.get("capability", "")
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        obj.organization = request.organization
        if obj.created_by_id is None:
            obj.created_by = request.user
        obj.filters = form.build_filters() if form.cleaned_data.get("is_dynamic") else {}
        obj.save()
        if not obj.is_dynamic:
            ids = request.POST.getlist("member_ids")
            members = ConnectedAccount.objects.filter(organization=request.organization, id__in=ids)
            obj.accounts.set(members)
        else:
            obj.accounts.clear()
        from apps.audits.services import record_audit

        record_audit(
            actor=request.user, organization=request.organization,
            action="group.saved", target=obj,
            metadata={"dynamic": obj.is_dynamic, "members": obj.resolve_accounts().count()},
        )
        messages.success(request, f"Group '{obj.name}' saved.")
        return redirect("connected:groups")
    selected_ids = set(group.accounts.values_list("id", flat=True)) if group else set()
    return render(
        request,
        "connected/group_form.html",
        {"form": form, "group": group, "org_accounts": org_accounts, "selected_ids": selected_ids},
    )


@org_permission_required(Perm.MANAGE_GROUPS)
@require_http_methods(["POST"])
def group_delete(request, pk):
    group = get_object_or_404(AccountGroup, pk=pk, organization=request.organization)
    from apps.audits.services import record_audit

    record_audit(
        actor=request.user, organization=request.organization,
        action="group.deleted", target=group, metadata={"name": group.name},
    )
    group.delete()
    messages.success(request, "Group deleted.")
    return redirect("connected:groups")
