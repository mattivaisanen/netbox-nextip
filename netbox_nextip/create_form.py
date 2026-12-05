"""
An "IP address" section in NetBox's own device and virtual machine create
forms, so the address is added in the same step as the object.

NetBox has no way for a plugin to add fields to a core form, so install()
swaps the form of DeviceEditView and VirtualMachineEditView for a subclass
with the extra fields (with_ip_section()). The section only appears when
creating, for users who may use Add IP; editing is left as it is.

The section asks the same as the Add IP popup and hands its answers to
assign.assign() once the object is saved, so the IP rules, address checks,
change log and change approval batch are exactly those of Add IP:

- Interface: a new one (name empty: as the rule says, Vlan{vid} by
  default) or, for a device, one its device type's interface templates
  create.
- VLAN: empty means the VLAN of the IP rule that matches the new object.
- Address: empty means the next free one; or one typed; or an existing
  address of the VLAN that is not in use.

When the address can't be added, the object is not created either: the
form comes back with the reason.
"""
from django import forms
from django.contrib import messages
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import IntegrityError
from django.urls import reverse
from django.utils.translation import gettext as _, gettext_lazy as _lazy

from dcim.models import InterfaceTemplate
from ipam.models import IPAddress, VLAN
from netbox.context import current_request
from utilities.exceptions import AbortRequest
from utilities.forms.fields import DynamicModelChoiceField
from utilities.forms.rendering import FieldSet, TabbedGroups

from . import naming
from .allocation import containing_prefixes, parse_address
from .assign import assign, permissions_for
from .models import IPRule
from .plan import is_device, rule_for_vlan

# Every field of the section; prefixed so they never clash with NetBox's own.
FIELDS = (
    'nextip_add', 'nextip_interface_name', 'nextip_interface_template', 'nextip_vlan',
    'nextip_ip_address', 'nextip_existing_ip',
)
# The fields whose value means "add an address" (all but the checkbox).
ANSWERS = FIELDS[1:]


class IPSectionMixin(forms.Form):
    """
    The section's fields, mixed into NetBox's DeviceForm or
    VirtualMachineForm by with_ip_section(). nextip_fieldset is the
    section for the template, None when it is not shown.
    """
    nextip_add = forms.BooleanField(
        required=False, label=_lazy('Add IP address'),
        help_text=_lazy('Add an IP address once created, as Add IP would, and make it the primary IP.'),
    )
    nextip_interface_name = forms.CharField(
        required=False, max_length=64, label=_lazy('Interface name'),
        help_text=_lazy('Empty: as the IP rule says (Vlan{vid} by default).'),
    )
    nextip_interface_template = DynamicModelChoiceField(
        queryset=InterfaceTemplate.objects.all(), required=False, label=_lazy('Interface'),
        query_params={'device_type_id': '$device_type'},
        help_text=_lazy('One of the interfaces the device type creates.'),
    )
    nextip_vlan = DynamicModelChoiceField(
        queryset=VLAN.objects.all(), required=False, label=_lazy('VLAN'),
        query_params={'available_at_site': '$site'},
        help_text=_lazy('Empty: the VLAN of the IP rule that matches.'),
    )
    nextip_ip_address = forms.CharField(
        required=False, label=_lazy('IP address'),
        help_text=_lazy('Empty: the next free address of the VLAN.'),
    )
    nextip_existing_ip = DynamicModelChoiceField(
        queryset=IPAddress.objects.all(), required=False, label=_lazy('IP address'),
        query_params={'vlan_id': '$nextip_vlan'},
        help_text=_lazy('Addresses that exist in the VLAN but are not in use. Pick the VLAN first.'),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.nextip_fieldset = None
        request = current_request.get()
        user = getattr(request, 'user', None)
        if self.instance.pk or user is None or not user.has_perms(permissions_for(self.instance)):
            # Editing, or a user who may not add addresses: no section.
            for name in FIELDS:
                del self.fields[name]
            return

        self.fields['nextip_ip_address'].widget.attrs['placeholder'] = _('next free')
        self.fields['nextip_interface_name'].widget.attrs['placeholder'] = 'Vlan{vid}'
        # Unused addresses come from the plugin's API (api.views.UnassignedAddressViewSet), not NetBox's list.
        self.fields['nextip_existing_ip'].widget.attrs['data-url'] = reverse(
            'plugins-api:netbox_nextip-api:unassigned-address-list',
        )

        new_interface = FieldSet('nextip_interface_name', name=_('New interface'))
        if is_device(self.instance):
            interface = TabbedGroups(
                new_interface, FieldSet('nextip_interface_template', name=_('Existing interface')),
            )
        else:
            # Virtual machines have no interface templates: the interface is always a new one.
            del self.fields['nextip_interface_template']
            interface = 'nextip_interface_name'
        address = TabbedGroups(
            FieldSet('nextip_ip_address', name=_('New address')),
            FieldSet('nextip_existing_ip', name=_('Existing address')),
        )
        self.nextip_fieldset = FieldSet(
            'nextip_add', interface, 'nextip_vlan', address, name=_('IP Address'), html_id='nextip-section',
        )
        # A form shown again after an error opens the tabs that were filled in (NetBox picks the tab
        # from the initial values).
        for name in ('nextip_interface_template', 'nextip_existing_ip'):
            if self.data.get(self.add_prefix(name)):
                self.initial[name] = self.data[self.add_prefix(name)]

    def clean(self):
        # NetBox's device form's clean() returns nothing, so read cleaned_data instead.
        super().clean()
        data = self.cleaned_data
        if self.nextip_fieldset is None:
            return data
        filled = [name for name in ANSWERS if data.get(name)]
        if filled and not data.get('nextip_add'):
            self.add_error('nextip_add', _('Tick this to add the address, or clear the IP address fields.'))
        if data.get('nextip_interface_name') and data.get('nextip_interface_template'):
            self.add_error('nextip_interface_template', _('Choose a new or an existing interface, not both.'))
        if data.get('nextip_ip_address') and data.get('nextip_existing_ip'):
            self.add_error('nextip_existing_ip', _('Type an address or pick an existing one, not both.'))
        template = data.get('nextip_interface_template')
        if template and template.device_type_id != getattr(data.get('device_type'), 'pk', None):
            self.add_error('nextip_interface_template', _('Not an interface of the chosen device type.'))
        return data

    def save(self, *args, **kwargs):
        obj = super().save(*args, **kwargs)
        if self.nextip_fieldset is not None and self.cleaned_data.get('nextip_add'):
            add_ip(obj, self.cleaned_data)
        return obj


def add_ip(obj, data):
    """
    Add the section's address to the just saved obj with assign.assign().
    Raises AbortRequest when it can't, which makes NetBox roll back the
    whole create and show the reason on the form.
    """
    request = current_request.get()
    vlan = data.get('nextip_vlan') or vlan_of_address(address_text(data))
    choice = {
        'vlan': vlan,
        'ip_address': address_text(data),
        'interface': None,
        'interface_name': (data.get('nextip_interface_name') or '').strip(),
    }
    template = data.get('nextip_interface_template')
    if template is not None:
        # The interface the device type's template just created on the device.
        choice['interface'] = obj.interfaces.filter(name=template.name).first()
        if choice['interface'] is None:
            raise AbortRequest(_('No IP address added: interface {name} was not created.').format(name=template.name))
    elif not choice['interface_name']:
        # A new interface named by the rule, even when the device type made exactly one interface
        # (Add IP's own default would put the address there).
        rule = rule_for_vlan(obj, vlan) if vlan else IPRule.for_object(obj)
        if rule is None:
            raise AbortRequest(_('No IP address added: no IP rule matches, so pick the VLAN.'))
        if not naming.check_interface_name(rule.interface_name):
            existing = set(obj.interfaces.values_list('name', flat=True))
            choice['interface_name'] = naming.interface_name(rule, existing) or ''

    try:
        ip = assign(obj, request.user, choice)
    except (ValidationError, PermissionDenied, IntegrityError, ObjectDoesNotExist) as error:
        raise AbortRequest(_('No IP address added: {reason}').format(reason=reason(error)))
    if ip is None:
        if vlan is None and IPRule.for_object(obj) is None:
            raise AbortRequest(_('No IP address added: no IP rule matches, so pick the VLAN.'))
        raise AbortRequest(_('No IP address added: no address is free in the VLAN.'))

    text = _('Added {address} on {interface}.').format(address=ip.address, interface=ip.assigned_object)
    if getattr(ip, 'primary_held', False):
        messages.warning(request, text + ' ' + _('Making it the primary IP is waiting for approval.'))
    else:
        messages.success(request, text)


def address_text(data):
    """The address the section asks for as text ('' for the next free one): typed, or the picked existing one."""
    existing = data.get('nextip_existing_ip')
    if existing is not None:
        return str(existing.address.ip)
    return (data.get('nextip_ip_address') or '').strip()


def vlan_of_address(text):
    """
    The VLAN of the smallest active prefix that holds a typed address, or
    None: like the Add IP popup, a typed address with no VLAN picked brings
    its own VLAN (assign() still checks the object may use it).
    """
    address = parse_address(text) if text else None
    prefixes = containing_prefixes(address) if address else []
    smallest = [prefix for prefix in prefixes if prefix.prefix.prefixlen == prefixes[0].prefix.prefixlen]
    vlans = {prefix.vlan_id: prefix.vlan for prefix in smallest if prefix.vlan_id}
    # Several prefixes (VRFs) with different VLANs: leave it to the rule or the user.
    return next(iter(vlans.values())) if len(vlans) == 1 else None


def reason(error):
    """Why assign() failed, in words for the form."""
    if isinstance(error, ValidationError):
        return '; '.join(error.messages)
    if isinstance(error, IntegrityError):
        return _('the address was taken in the meantime, try again')
    if isinstance(error, ObjectDoesNotExist):
        return _('an object it needs was deleted in the meantime')
    return _('permission denied')


def with_ip_section(form_class):
    """NetBox's form_class with the IP address section mixed in."""
    return type(form_class.__name__, (IPSectionMixin, form_class), {'__module__': __name__})


class VirtualMachineSection:
    """
    VirtualMachineForm is drawn from its fieldsets (also when NetBox redraws
    it with htmx), so the section goes in there, after Management.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.nextip_fieldset is None:
            return
        fieldsets = list(self.fieldsets)
        names = [str(fieldset.name) for fieldset in fieldsets]
        at = names.index(str(_('Management'))) + 1 if str(_('Management')) in names else len(fieldsets)
        fieldsets.insert(at, self.nextip_fieldset)
        self.fieldsets = tuple(fieldsets)


def install():
    """Put the section into NetBox's device and VM edit views (create only, see IPSectionMixin)."""
    from dcim.views import DeviceEditView
    from virtualization.views import VirtualMachineEditView

    if getattr(DeviceEditView, '_nextip', False):
        return
    DeviceEditView.form = with_ip_section(DeviceEditView.form)
    # dcim/device_edit.html lists its fields by hand; this one adds the section to it.
    DeviceEditView.template_name = 'netbox_nextip/device_edit.html'
    vm_form = VirtualMachineEditView.form
    VirtualMachineEditView.form = type(
        vm_form.__name__, (VirtualMachineSection, IPSectionMixin, vm_form), {'__module__': __name__},
    )
    DeviceEditView._nextip = VirtualMachineEditView._nextip = True
