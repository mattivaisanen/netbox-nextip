from django.contrib import messages
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import IntegrityError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.generic import View

from core.signals import clear_events
from dcim.models import Device
from ipam.models import IPAddress
from netbox.views import generic
from utilities.views import ConditionalLoginRequiredMixin, register_model_view
from virtualization.models import VirtualMachine

from . import filtersets, forms, tables
from .allocation import unassigned_addresses
from .assign import assign, permissions_for, urls_for
from .models import SCOPE_ERROR, IPRule
from .plan import plan_for, view_flags

# How many unused addresses the popup lists. Others can be typed.
UNUSED_SHOWN = 100


class AddIPView(ConditionalLoginRequiredMixin, View):
    """
    The Add IP button on a device or VM page, or its popup (always when no
    rule matches, or to pick another VLAN or type the address): add the
    address and go back to the page.
    """
    model = None

    def post(self, request, pk):
        obj = get_object_or_404(self.model.objects.restrict(request.user, 'view'), pk=pk)
        if not request.user.has_perms(permissions_for(obj)):
            raise PermissionDenied
        choice = None
        if IPRule.for_object(obj) is None or request.POST.get('popup'):
            # No rule, or sent from the popup: the popup's answers decide (forms.AddIPForm).
            form = forms.AddIPForm(obj, request.user, data=request.POST, confirm=True)
            if not form.is_valid():
                messages.error(request, _('No address was added: {reason}').format(reason=form.error_text()))
                return redirect(obj.get_absolute_url())
            choice = form.cleaned_data
        try:
            ip = assign(obj, request.user, choice)
        except (PermissionDenied, ValidationError, IntegrityError, ObjectDoesNotExist) as error:
            # Nothing was written, so drop the events queued for the rolled-back objects.
            clear_events.send(sender=self)
            messages.error(request, _('No address was added: {reason}').format(reason=failure_reason(error)))
            return redirect(obj.get_absolute_url())

        if ip is None:
            # A site or role from the popup may have been rolled back.
            clear_events.send(sender=self)
            messages.warning(request, _('No address was added. The object already has a primary IPv4 '
                                        'address, or no address is available.'))
            return redirect(obj.get_absolute_url())
        text = _('Added {address} to {object} on {interface}.').format(
            address=ip.address, object=obj, interface=ip.assigned_object,
        )
        shown = request.POST.get('address')
        if shown and shown != str(ip.address):
            text += ' ' + _('Another user took {shown}.').format(shown=shown)
        if getattr(ip, 'primary_held', False):
            text += ' ' + _(
                'The change to the primary IP is waiting for approval. Until it is approved, Add IP adds '
                'another address.'
            )
            messages.warning(request, text)
        else:
            messages.success(request, text)
        return redirect(obj.get_absolute_url())


def failure_reason(error):
    """Why Add IP failed, in words for the user."""
    if isinstance(error, ValidationError):
        return '; '.join(error.messages)
    if isinstance(error, IntegrityError):
        # Such as an address with the same VRF made at the same moment outside NetBox's lock (a plain API call).
        return _('another user took this address, try again')
    if isinstance(error, ObjectDoesNotExist):
        return _('the object was deleted')
    return _('permission denied')


class DeviceAddIPView(AddIPView):
    model = Device


class VirtualMachineAddIPView(AddIPView):
    model = VirtualMachine


class AddIPPopupView(ConditionalLoginRequiredMixin, View):
    """
    The Add IP popup for a device or VM, as content for NetBox's htmx
    modal: for one no rule matches, or to pick another VLAN or type the
    address. It loads again with the chosen values on every change, and
    shows what Add IP would do with them. Writes nothing.
    """
    model = None

    def get(self, request, pk):
        obj = get_object_or_404(self.model.objects.restrict(request.user, 'view'), pk=pk)
        if not request.user.has_perms(permissions_for(obj)):
            raise PermissionDenied
        form = forms.AddIPForm(obj, request.user, data=request.GET)
        # Plan like Add IP will: with the site saved, at the object's own location. Nothing to plan once
        # the object has a primary IPv4 (the popup was opened from an old page).
        plan = None
        unassigned = []
        if (form.vlan or form.picked_prefix) and not obj.primary_ip4_id:
            # Addresses that exist there but are not in use: offered next to the IP field.
            # One more than is shown, to know whether there are more.
            unassigned = unassigned_addresses(
                vlan=form.vlan, prefix=form.picked_prefix,
                among=IPAddress.objects.restrict(request.user, 'view'), limit=UNUSED_SHOWN + 1,
            )
            plan = plan_for(form.target, vlan=form.vlan, address=form.address, **form.interface_choice())
            if plan.suggestion and plan.suggestion.address and not form.address:
                # Fill the field with the suggested address (also while the interface is still missing);
                # the pencil opens it for another one.
                suggested = plan.suggestion.address.split('/')[0]
                form.data.update(ip_address=suggested, ip_suggested=suggested)
        form.mark_required()
        add_url, popup_url = urls_for(obj)
        return render(request, 'netbox_nextip/add_ip_popup.html', {
            'object': obj,
            'form': form,
            'rule': IPRule.for_object(obj),
            'plan': plan,
            'unassigned': unassigned[:UNUSED_SHOWN],
            'more_unassigned': len(unassigned) > UNUSED_SHOWN,
            'waiting': bool(form.missing()),
            'add_url': add_url,
            'popup_url': popup_url,
            **view_flags(plan, request.user),
        })


class DeviceAddIPPopupView(AddIPPopupView):
    model = Device


class VirtualMachineAddIPPopupView(AddIPPopupView):
    model = VirtualMachine


@register_model_view(IPRule, 'list', path='', detail=False)
class IPRuleListView(generic.ObjectListView):
    queryset = IPRule.objects.select_related('vlan', 'region', 'site_group', 'site', 'location').prefetch_related(
        'device_types', 'roles', 'clusters',
    )
    filterset = filtersets.IPRuleFilterSet
    filterset_form = forms.IPRuleFilterForm
    table = tables.IPRuleTable


@register_model_view(IPRule)
class IPRuleView(generic.ObjectView):
    queryset = IPRule.objects.all()


@register_model_view(IPRule, 'add', detail=False)
@register_model_view(IPRule, 'edit')
class IPRuleEditView(generic.ObjectEditView):
    queryset = IPRule.objects.all()
    form = forms.IPRuleForm
    template_name = 'netbox_nextip/folded_edit.html'
    htmx_template_name = 'netbox_nextip/inc/folded_form.html'


@register_model_view(IPRule, 'bulk_import', path='import', detail=False)
class IPRuleBulkImportView(generic.BulkImportView):
    queryset = IPRule.objects.all()
    model_form = forms.IPRuleImportForm


@register_model_view(IPRule, 'bulk_edit', path='edit', detail=False)
class IPRuleBulkEditView(generic.BulkEditView):
    queryset = IPRule.objects.all()
    filterset = filtersets.IPRuleFilterSet
    table = tables.IPRuleTable
    form = forms.IPRuleBulkEditForm

    def pre_save_operations(self, form, obj):
        super().pre_save_operations(form, obj)
        # The model leaves this check to the form, because a VM rule's clusters are saved after it (IPRule.clean()).
        if not obj.has_scope(has_clusters=obj.clusters.exists()):
            raise ValidationError(f'{obj}: {SCOPE_ERROR}')


@register_model_view(IPRule, 'bulk_rename', path='rename', detail=False)
class IPRuleBulkRenameView(generic.BulkRenameView):
    queryset = IPRule.objects.all()
    filterset = filtersets.IPRuleFilterSet


@register_model_view(IPRule, 'delete')
class IPRuleDeleteView(generic.ObjectDeleteView):
    queryset = IPRule.objects.all()


@register_model_view(IPRule, 'bulk_delete', path='delete', detail=False)
class IPRuleBulkDeleteView(generic.BulkDeleteView):
    queryset = IPRule.objects.all()
    filterset = filtersets.IPRuleFilterSet
    table = tables.IPRuleTable
