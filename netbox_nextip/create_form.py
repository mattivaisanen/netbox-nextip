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

- VLAN first; empty (and nothing else filled in) means no address.
- Interface: a new one, its name filled in from the VLAN by the rule
  (Vlan{vid} by default) and editable, or, for a device, one its device
  type's interface templates create.
- Address: the next free one, filled in from the VLAN and editable (empty
  also means the next free one); or an existing address of the VLAN that
  is not in use.

When the address can't be added, the object is not created either: the
form comes back with the reason.
"""
import copy
import logging
import re
import string

from django import forms
from django.contrib import messages
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy

from dcim.models import InterfaceTemplate
from ipam.models import VLAN, IPAddress, Prefix
from netbox.context import current_request
from utilities.exceptions import AbortRequest
from utilities.forms.fields import DynamicModelChoiceField
from utilities.forms.rendering import FieldSet, TabbedGroups

from . import naming
from .allocation import check_address, containing_prefixes, parse_address, suggest
from .assign import assign, permissions_for
from .models import IPRule
from .plan import default_rule, is_device, rule_for_vlan

logger = logging.getLogger(__name__)

# Every field of the section; prefixed so they never clash with NetBox's own.
FIELDS = (
    'nextip_vlan', 'nextip_interface_name', 'nextip_interface_template',
    'nextip_ip_address', 'nextip_existing_ip',
)
# The fields whose value means "add an address". Not the interface name: it is filled in from the VLAN
# and may be left over after the VLAN is cleared.
ANSWERS = ('nextip_vlan', 'nextip_interface_template', 'nextip_ip_address', 'nextip_existing_ip')
# check_address() problems that mean "not an address of the picked VLAN".
NOT_IN_VLAN = ('bad-address', 'not-in-vlan')
# NetBox's templates of the device form, which install() replaces.
DEVICE_TEMPLATE = 'dcim/device_edit.html'
HTMX_TEMPLATE = 'htmx/form.html'
# The new object's fields an IP rule matches on: copied onto a probe to find the rule while the form is open.
RULE_FIELDS = ('site', 'location', 'role', 'device_type', 'cluster')


class SuggestedInput(forms.TextInput):
    """
    A text input the section fills in with suggestion: grayed out and
    locked while it holds it, with a Suggested badge and a pencil to type a
    value of your own (the naming convention plugin's look).
    """
    template_name = 'netbox_nextip/widgets/suggested_input.html'
    suggestion = None

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        text = value.strip() if isinstance(value, str) else ''
        context['suggestion'] = self.suggestion
        context['suggested'] = bool(self.suggestion) and (
            text == self.suggestion or same_address(text, self.suggestion)
        )
        return context


class IPSectionMixin(forms.Form):
    """
    The section's fields, mixed into NetBox's DeviceForm or
    VirtualMachineForm by with_ip_section(). nextip_fieldset is the
    section for the template, None when it is not shown.

    Picking the VLAN redraws the section (htmx, like NetBox's own
    dependent fields): the new interface's name (Vlan{vid} by default) and
    the next free address are filled in from the rule. Both stay editable;
    what the user typed stays.
    """
    nextip_vlan = DynamicModelChoiceField(
        queryset=VLAN.objects.all(), required=False, label=_lazy('VLAN'),
        query_params={'available_at_site': '$site'},
    )
    nextip_interface_name = forms.CharField(
        required=False, max_length=64, label=_lazy('Interface name'), widget=SuggestedInput,
    )
    nextip_interface_template = DynamicModelChoiceField(
        queryset=InterfaceTemplate.objects.all(), required=False, label=_lazy('Interface'),
        query_params={'device_type_id': '$device_type'},
    )
    nextip_ip_address = forms.CharField(required=False, label=_lazy('IP address'), widget=SuggestedInput)
    nextip_existing_ip = DynamicModelChoiceField(
        queryset=IPAddress.objects.all(), required=False, label=_lazy('IP address'),
        query_params={'vlan_id': '$nextip_vlan'},
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.nextip_fieldset = None
        self.nextip_name_template = None   # the rule's interface name template, once a VLAN is picked
        self.nextip_suggested = None       # the next free address of the picked VLAN, filled in
        request = current_request.get()
        user = getattr(request, 'user', None)
        if self.instance.pk or user is None or not user.has_perms(permissions_for(self.instance)):
            # Editing, or a user who may not add addresses: no section.
            for name in FIELDS:
                del self.fields[name]
            return

        # Picking the VLAN redraws only this section (NetBox's partial htmx swap of a fieldset).
        self.fields['nextip_vlan'].widget.attrs.update({
            'hx-get': '.', 'hx-include': '#form_fields', 'hx-target': '#nextip-section',
            'hx-select': '#nextip-section', 'hx-swap': 'outerHTML',
        })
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
            'nextip_vlan', interface, address, name=_('IP Address'), html_id='nextip-section',
        )
        # A form shown again after an error opens the tabs that were filled in (NetBox picks the tab
        # from the initial values).
        for name in ('nextip_interface_template', 'nextip_existing_ip'):
            if self.data.get(self.add_prefix(name)):
                self.initial[name] = self.data[self.add_prefix(name)]
        self.suggest_from_vlan(user)

    def suggest_from_vlan(self, user):
        """
        With a VLAN picked: fill in the new interface's name and show the
        next free address, both as the rule for the new object will make
        them (plan.rule_for_vlan()). Only hints; add_ip() plans again. A VLAN
        or prefix the user may not view gives no hint.
        """
        vlan_id = self.value('nextip_vlan')
        if not str(vlan_id or '').isdecimal():
            return
        vlan = VLAN.objects.restrict(user, 'view').filter(pk=vlan_id).first()
        if vlan is None:
            return
        probe = self.probe()
        # Rules need the site to match (NetBox finds a device's VLANs through it); until then, the defaults.
        rule = rule_for_vlan(probe, vlan) if probe.site_id else default_rule(probe, vlan)
        if not naming.check_interface_name(rule.interface_name):
            self.nextip_name_template = rule.interface_name
            # Don't suggest a name the device type's own interfaces will take.
            suggested = naming.interface_name(rule, set(self.template_names())) or ''
            self.fields['nextip_interface_name'].widget.suggestion = suggested
            typed = (self.value('nextip_interface_name') or '').strip()
            # Only while the form is open (htmx redraw): a submitted name is what the user saw and stays.
            # A name filled in for another VLAN follows the new one; a name of the user's own stays.
            if not self.is_bound and (not typed or made_by(rule.interface_name, typed)):
                self.initial['nextip_interface_name'] = suggested
        suggestion = suggest(rule)
        if suggestion.problem:
            return
        if not Prefix.objects.restrict(user, 'view').filter(pk=suggestion.prefix.pk).exists():
            return
        self.nextip_suggested = suggestion.address
        typed = (self.value('nextip_ip_address') or '').strip()
        # Filled in, but editable. While the form is open, an address that is not in the picked VLAN (such as
        # the one filled in for the VLAN before) follows the VLAN; one the user typed in it stays.
        if not self.is_bound and (not typed or check_address(typed, vlan=vlan).problem in NOT_IN_VLAN):
            self.initial['nextip_ip_address'] = suggestion.address
        self.fields['nextip_ip_address'].widget.suggestion = suggestion.address

    def value(self, name):
        """
        The raw value of field name so far: submitted (bound form) or initial
        (the htmx redraw passes the form's values as initial ones). NetBox's
        get_field_value() skips submitted values of plain text fields.
        """
        if self.is_bound:
            return self.data.get(self.add_prefix(name))
        return self.initial.get(name)

    def probe(self):
        """
        An unsaved copy of the new object with the fields picked so far that
        IP rules match on, to find its rule before it exists.
        """
        probe = copy.copy(self.instance)
        for name in RULE_FIELDS:
            if name in self.fields:
                value = str(self.value(name) or '')
                # Looked up, not only set by ID: the value may name an object that does not exist.
                picked = self.fields[name].queryset.filter(pk=value).first() if value.isdecimal() else None
                setattr(probe, name, picked)
        return probe

    def template_names(self):
        """The interface names the chosen device type will create (none for a VM)."""
        if 'device_type' not in self.fields:
            return []
        device_type = self.value('device_type')
        if not str(device_type or '').isdecimal():
            return []
        return InterfaceTemplate.objects.filter(device_type_id=device_type).values_list('name', flat=True)

    def clean(self):
        # NetBox's device form's clean() returns nothing, so read cleaned_data instead.
        super().clean()
        data = self.cleaned_data
        if self.nextip_fieldset is None:
            return data
        if data.get('nextip_interface_name') and data.get('nextip_interface_template'):
            # The name was filled in from the VLAN: an existing interface picked wins over it.
            if made_by(self.nextip_name_template, data['nextip_interface_name']):
                data['nextip_interface_name'] = ''
            else:
                self.add_error('nextip_interface_template', _('Select either a new or an existing interface, '
                                                              'not both.'))
        if data.get('nextip_ip_address') and data.get('nextip_existing_ip'):
            # The filled-in suggestion gives way to an existing address picked; a typed one doesn't.
            if same_address(data['nextip_ip_address'], self.nextip_suggested):
                data['nextip_ip_address'] = ''
            else:
                self.add_error('nextip_existing_ip', _('Enter a new address or select an existing one, not both.'))
        template = data.get('nextip_interface_template')
        if template and template.device_type_id != getattr(data.get('device_type'), 'pk', None):
            self.add_error('nextip_interface_template', _('This is not an interface of the selected device type.'))
        return data

    def save(self, *args, **kwargs):
        obj = super().save(*args, **kwargs)
        # No VLAN and nothing else filled in: no address.
        if self.nextip_fieldset is not None and any(self.cleaned_data.get(name) for name in ANSWERS):
            add_ip(obj, self.cleaned_data)
        return obj


def same_address(text, address):
    """True when the typed text is address ('10.0.0.4' or '10.0.0.4/24' for '10.0.0.4/24')."""
    parsed = parse_address(text) if text else None
    return parsed is not None and address is not None and str(parsed) == address.split('/')[0]


def made_by(template, name):
    """
    True when name could have come from the interface name template
    ('Vlan100' from 'Vlan{vid}'): the section filled it in, the user didn't
    type it.
    """
    if not template:
        return False
    pattern = ''.join(
        re.escape(literal) + ('.+' if field is not None else '')
        for literal, field, _spec, _conversion in string.Formatter().parse(template)
    )
    return re.fullmatch(pattern, name) is not None


def add_ip(obj, data):
    """
    Add the section's address to the just saved obj with assign.assign().
    Raises AbortRequest when it can't, which makes NetBox roll back the
    whole create and show the reason on the form.
    """
    request = current_request.get()
    vlan = data.get('nextip_vlan') or vlan_of_address(address_text(data), request.user)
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
            raise AbortRequest(_('No IP address was added because interface {name} was not '
                                 'created.').format(name=template.name))
    elif not choice['interface_name']:
        # A new interface named by the rule, even when the device type made exactly one interface
        # (Add IP's own default would put the address there).
        rule = rule_for_vlan(obj, vlan) if vlan else IPRule.for_object(obj)
        if rule is None:
            raise AbortRequest(_('No IP address was added because no IP rule matches. Select the VLAN.'))
        if not naming.check_interface_name(rule.interface_name):
            existing = set(obj.interfaces.values_list('name', flat=True))
            choice['interface_name'] = naming.interface_name(rule, existing) or ''

    try:
        ip = assign(obj, request.user, choice)
    except (ValidationError, PermissionDenied, IntegrityError, ObjectDoesNotExist) as error:
        raise AbortRequest(_('No IP address was added: {reason}').format(reason=reason(error)))
    if ip is None:
        if vlan is None and IPRule.for_object(obj) is None:
            raise AbortRequest(_('No IP address was added because no IP rule matches. Select the VLAN.'))
        raise AbortRequest(_('No IP address was added because the VLAN has no available address.'))

    text = _('Added {address} to {interface}.').format(address=ip.address, interface=ip.assigned_object)
    level = messages.SUCCESS
    if getattr(ip, 'primary_held', False):
        level = messages.WARNING
        text += ' ' + _('The change to the primary IP is waiting for approval.')
    # NetBox may still roll the create back (its own permission check comes after this).
    transaction.on_commit(lambda: messages.add_message(request, level, text))


def address_text(data):
    """The address the section asks for as text ('' for the next free one): typed, or the picked existing one."""
    existing = data.get('nextip_existing_ip')
    if existing is not None:
        return str(existing.address.ip)
    return (data.get('nextip_ip_address') or '').strip()


def vlan_of_address(text, user):
    """
    The VLAN of the smallest active prefix that holds a typed address, or
    None: like the Add IP popup, a typed address with no VLAN picked brings
    its own VLAN (assign() still checks the object may use it). Only VLANs
    and prefixes the user may view count.
    """
    address = parse_address(text) if text else None
    prefixes = containing_prefixes(address, user) if address else []
    smallest = [prefix for prefix in prefixes if prefix.prefix.prefixlen == prefixes[0].prefix.prefixlen]
    vlans = {prefix.vlan_id: prefix.vlan for prefix in smallest if prefix.vlan_id}
    # Several prefixes (VRFs) with different VLANs: leave it to the rule or the user.
    if len(vlans) != 1:
        return None
    return VLAN.objects.restrict(user, 'view').filter(pk__in=vlans).first()


def reason(error):
    """Why assign() failed, in words for the form."""
    if isinstance(error, ValidationError):
        return '; '.join(error.messages)
    if isinstance(error, IntegrityError):
        return _('another user took this address, try again')
    if isinstance(error, ObjectDoesNotExist):
        return _('a required object was deleted')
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
    """
    Put the section into NetBox's device and VM edit views (create only, see
    IPSectionMixin). Steps aside for the device form, with a warning in the
    log, when its templates are not the ones this plugin extends: NetBox
    changed them, or another plugin replaced them first.
    """
    from dcim.views import DeviceEditView
    from virtualization.views import VirtualMachineEditView

    if getattr(VirtualMachineEditView, '_nextip', False):
        return
    vm_form = VirtualMachineEditView.form
    VirtualMachineEditView.form = type(
        vm_form.__name__, (VirtualMachineSection, IPSectionMixin, vm_form), {'__module__': __name__},
    )
    VirtualMachineEditView._nextip = True

    found = (DeviceEditView.template_name, DeviceEditView.htmx_template_name)
    if found != (DEVICE_TEMPLATE, HTMX_TEMPLATE):
        logger.warning(
            'The device form has no IP Address section because its templates are %s, not the expected ones. '
            'Add IP on the device page still works.', ', '.join(map(str, found)),
        )
        return
    DeviceEditView.form = with_ip_section(DeviceEditView.form)
    # dcim/device_edit.html lists its fields by hand; this one adds the section to it.
    DeviceEditView.template_name = 'netbox_nextip/device_edit.html'
    # Picking the VLAN redraws the section with htmx; NetBox's generic partial can't draw the device form.
    DeviceEditView.htmx_template_name = 'netbox_nextip/device_edit_htmx.html'
