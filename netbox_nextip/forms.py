from django import forms
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from dcim.choices import InterfaceTypeChoices
from dcim.models import DeviceRole, DeviceType, Interface, Location, Region, Site, SiteGroup
from ipam.choices import IPAddressRoleChoices, IPAddressStatusChoices
from ipam.models import VLAN, VRF, Prefix, VLANGroup
from netbox.forms import NetBoxModelBulkEditForm, NetBoxModelFilterSetForm, NetBoxModelForm, NetBoxModelImportForm
from utilities.forms import add_blank_choice
from utilities.forms.fields import (
    CSVChoiceField,
    CSVModelChoiceField,
    CSVModelMultipleChoiceField,
    DynamicModelChoiceField,
    DynamicModelMultipleChoiceField,
)
from utilities.forms.rendering import FieldSet
from utilities.forms.utils import get_field_value
from utilities.forms.widgets import BulkEditNullBooleanSelect, HTMXSelect
from virtualization.models import Cluster

from . import naming
from .allocation import containing_prefixes, parse_address
from .choices import AddressOrderChoices, RuleObjectChoices
from .form_sections import FoldedFieldSet, FoldedFormMixin
from .models import IPRule, available_vlans
from .plan import available_prefixes, is_device, placed, rule_for_vlan, usable_interface


def _help(field):
    return IPRule._meta.get_field(field).help_text


class IPRuleForm(FoldedFormMixin, NetBoxModelForm):
    device_types = DynamicModelMultipleChoiceField(
        queryset=DeviceType.objects.all(), required=False, label=_('Device types'), help_text=_help('device_types'),
    )
    roles = DynamicModelMultipleChoiceField(
        queryset=DeviceRole.objects.all(), required=False, label=_('Roles'), help_text=_help('roles'),
    )
    clusters = DynamicModelMultipleChoiceField(
        queryset=Cluster.objects.all(), required=False, label=_('Clusters'), help_text=_help('clusters'),
    )
    region = DynamicModelChoiceField(
        queryset=Region.objects.all(), required=False, label=_('Region'), help_text=_help('region'),
    )
    site_group = DynamicModelChoiceField(
        queryset=SiteGroup.objects.all(), required=False, label=_('Site group'), help_text=_help('site_group'),
    )
    site = DynamicModelChoiceField(
        queryset=Site.objects.all(), required=False, label=_('Site'),
        query_params={'region_id': '$region', 'group_id': '$site_group'},
    )
    location = DynamicModelChoiceField(
        queryset=Location.objects.all(), required=False, label=_('Location'), help_text=_help('location'),
        query_params={'site_id': '$site'},
    )
    vlan = DynamicModelChoiceField(
        queryset=VLAN.objects.all(), label=_('VLAN'), help_text=_help('vlan'),
    )

    fieldsets = (
        FieldSet('name', name=_('Rule')),
        FieldSet('object_type', 'device_types', 'clusters', 'roles', 'site', name=_('Applies To')),
        FieldSet('vlan', 'interface_name', name=_('Address')),
        FoldedFieldSet('region', 'site_group', 'location', name=_('Additional Conditions')),
        FoldedFieldSet(
            'order', 'fill_gaps', 'skip_first', 'skip_last', 'ip_status', 'ip_role', 'dns_name', 'make_primary',
            'interface_type', 'mgmt_only', name=_('Address and Interface Options'),
        ),
        FoldedFieldSet('description', 'enabled', 'priority', 'tags', name=_('Additional Information')),
    )

    # Fields only one kind of rule uses; the form leaves out the other kind's (see __init__).
    DEVICE_ONLY = ('device_types', 'location', 'interface_type', 'mgmt_only')
    VM_ONLY = ('clusters',)

    class Meta:
        model = IPRule
        widgets = {
            # Changing "applies to" reloads the form, so it only shows the fields that kind of rule uses.
            'object_type': HTMXSelect(),
        }
        fields = (
            'name', 'priority', 'enabled', 'description', 'object_type', 'device_types', 'clusters', 'roles', 'region',
            'site_group', 'site', 'location', 'vlan', 'interface_name', 'interface_type', 'mgmt_only', 'order',
            'fill_gaps', 'skip_first', 'skip_last', 'ip_status', 'ip_role', 'dns_name', 'make_primary', 'tags',
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.for_vms = get_field_value(self, 'object_type') == RuleObjectChoices.VIRTUAL_MACHINE
        for name in self.DEVICE_ONLY if self.for_vms else self.VM_ONLY:
            del self.fields[name]
        if self.for_vms:
            # Only offer roles NetBox allows on virtual machines.
            self.fields['roles'].widget.add_query_param('vm_role', 'true')

    def clean(self):
        super().clean()
        data = self.cleaned_data
        if self.for_vms:
            # Hidden for VM rules: drop a location left over from when the rule was for devices.
            self.instance.location = None
        errors = IPRule.related_errors(
            data.get('object_type'), data.get('region'), data.get('vlan'),
            data.get('device_types'), data.get('clusters'),
        )
        if errors:
            raise ValidationError(errors)
        return data

    def _save_m2m(self):
        super()._save_m2m()
        # The hidden list of the other kind of rule is emptied, so nothing is left over after a switch.
        (self.instance.device_types if self.for_vms else self.instance.clusters).clear()


class IPRuleFilterForm(NetBoxModelFilterSetForm):
    model = IPRule
    fieldsets = (
        FieldSet('q', 'filter_id', 'tag'),
        FieldSet('enabled', 'object_type', 'device_type_id', 'cluster_id', 'role_id', 'vlan_id', name=_('Rule')),
        FieldSet('region_id', 'site_group_id', 'site_id', 'location_id', name=_('Scope')),
    )
    enabled = forms.NullBooleanField(required=False, label=_('Enabled'), widget=forms.Select(choices=(
        ('', '---------'), ('true', _('Yes')), ('false', _('No')),
    )))
    object_type = forms.MultipleChoiceField(choices=RuleObjectChoices, required=False, label=_('Applies to'))
    device_type_id = DynamicModelMultipleChoiceField(
        queryset=DeviceType.objects.all(), required=False, label=_('Device type'),
    )
    cluster_id = DynamicModelMultipleChoiceField(queryset=Cluster.objects.all(), required=False, label=_('Cluster'))
    role_id = DynamicModelMultipleChoiceField(queryset=DeviceRole.objects.all(), required=False, label=_('Role'))
    vlan_id = DynamicModelMultipleChoiceField(queryset=VLAN.objects.all(), required=False, label=_('VLAN'))
    region_id = DynamicModelMultipleChoiceField(queryset=Region.objects.all(), required=False, label=_('Region'))
    site_group_id = DynamicModelMultipleChoiceField(
        queryset=SiteGroup.objects.all(), required=False, label=_('Site group'),
    )
    site_id = DynamicModelMultipleChoiceField(queryset=Site.objects.all(), required=False, label=_('Site'))
    location_id = DynamicModelMultipleChoiceField(queryset=Location.objects.all(), required=False, label=_('Location'))


class IPRuleBulkEditForm(NetBoxModelBulkEditForm):
    """
    Every field except the name and the ones only one kind of rule has a
    list for (applies to, device types, clusters): those are edited per rule.
    """
    model = IPRule

    priority = forms.IntegerField(min_value=0, required=False, label=_('Priority'))
    enabled = forms.NullBooleanField(required=False, widget=BulkEditNullBooleanSelect(), label=_('Enabled'))
    description = forms.CharField(max_length=200, required=False, label=_('Description'))
    roles = DynamicModelMultipleChoiceField(queryset=DeviceRole.objects.all(), required=False, label=_('Roles'))
    region = DynamicModelChoiceField(queryset=Region.objects.all(), required=False, label=_('Region'))
    site_group = DynamicModelChoiceField(queryset=SiteGroup.objects.all(), required=False, label=_('Site group'))
    site = DynamicModelChoiceField(queryset=Site.objects.all(), required=False, label=_('Site'))
    location = DynamicModelChoiceField(
        queryset=Location.objects.all(), required=False, label=_('Location'), query_params={'site_id': '$site'},
    )
    vlan = DynamicModelChoiceField(queryset=VLAN.objects.all(), required=False, label=_('VLAN'))
    interface_name = forms.CharField(max_length=64, required=False, label=_('Interface name'))
    interface_type = forms.ChoiceField(
        choices=add_blank_choice(InterfaceTypeChoices), required=False, label=_('Interface type'),
    )
    mgmt_only = forms.NullBooleanField(required=False, widget=BulkEditNullBooleanSelect(), label=_('Management only'))
    order = forms.ChoiceField(choices=add_blank_choice(AddressOrderChoices), required=False, label=_('Order'))
    fill_gaps = forms.NullBooleanField(
        required=False, widget=BulkEditNullBooleanSelect(), label=_('Reuse free addresses'),
    )
    skip_first = forms.IntegerField(min_value=0, required=False, label=_('Skip at start'))
    skip_last = forms.IntegerField(min_value=0, required=False, label=_('Skip at end'))
    ip_status = forms.ChoiceField(
        choices=add_blank_choice(IPAddressStatusChoices), required=False, label=_('IP status'),
    )
    ip_role = forms.ChoiceField(choices=add_blank_choice(IPAddressRoleChoices), required=False, label=_('IP role'))
    dns_name = forms.CharField(max_length=255, required=False, label=_('DNS name'))
    make_primary = forms.NullBooleanField(required=False, widget=BulkEditNullBooleanSelect(), label=_('Set as primary'))

    fieldsets = (
        FieldSet('priority', 'enabled', 'description', 'roles', name=_('Rule')),
        FieldSet('region', 'site_group', 'site', 'location', name=_('Scope')),
        FieldSet('vlan', 'interface_name', 'interface_type', 'mgmt_only', name=_('Interface')),
        FieldSet('order', 'fill_gaps', 'skip_first', 'skip_last', name=_('Address')),
        FieldSet('ip_status', 'ip_role', 'dns_name', 'make_primary', name=_('New IP address')),
    )
    nullable_fields = ('description', 'roles', 'region', 'site_group', 'site', 'location', 'ip_role', 'dns_name')


class IPRuleImportForm(NetBoxModelImportForm):
    """
    Rules from CSV, JSON or YAML. Columns left out get the rule's defaults;
    with an id column, they keep the rule's own values.
    """
    object_type = CSVChoiceField(choices=RuleObjectChoices, label=_('Applies to'))
    priority = forms.IntegerField(min_value=0, required=False, label=_('Priority'))
    device_types = CSVModelMultipleChoiceField(
        queryset=DeviceType.objects.all(), to_field_name='slug', required=False, label=_('Device types'),
        help_text=_('Device type slugs separated by commas, in double quotes'),
    )
    clusters = CSVModelMultipleChoiceField(
        queryset=Cluster.objects.all(), to_field_name='name', required=False, label=_('Clusters'),
        help_text=_('Cluster names separated by commas, in double quotes'),
    )
    roles = CSVModelMultipleChoiceField(
        queryset=DeviceRole.objects.all(), to_field_name='slug', required=False, label=_('Roles'),
        help_text=_('Role slugs separated by commas, in double quotes'),
    )
    region = CSVModelChoiceField(
        queryset=Region.objects.all(), to_field_name='slug', required=False, label=_('Region'),
        help_text=_('Region slug'),
    )
    site_group = CSVModelChoiceField(
        queryset=SiteGroup.objects.all(), to_field_name='slug', required=False, label=_('Site group'),
        help_text=_('Site group slug'),
    )
    site = CSVModelChoiceField(
        queryset=Site.objects.all(), to_field_name='name', required=False, label=_('Site'), help_text=_('Site name'),
    )
    location = CSVModelChoiceField(
        queryset=Location.objects.all(), to_field_name='name', required=False, label=_('Location'),
        help_text=_('Location name. If the rule has a site, the location must be in that site.'),
    )
    vlan_group = CSVModelChoiceField(
        queryset=VLANGroup.objects.all(), to_field_name='name', required=False, label=_('VLAN group'),
        help_text=_('The group of the VLAN. Required when several VLANs have the same ID.'),
    )
    vlan = CSVModelChoiceField(
        queryset=VLAN.objects.all(), to_field_name='vid', label=_('VLAN'), help_text=_('VLAN ID (1 to 4094)'),
    )
    interface_name = forms.CharField(max_length=64, required=False, label=_('Interface name'))
    interface_type = CSVChoiceField(choices=InterfaceTypeChoices, required=False, label=_('Interface type'))
    order = CSVChoiceField(choices=AddressOrderChoices, required=False, label=_('Order'))
    skip_first = forms.IntegerField(min_value=0, required=False, label=_('Skip at start'))
    skip_last = forms.IntegerField(min_value=0, required=False, label=_('Skip at end'))
    ip_status = CSVChoiceField(choices=IPAddressStatusChoices, required=False, label=_('IP status'))
    ip_role = CSVChoiceField(choices=IPAddressRoleChoices, required=False, label=_('IP role'))

    class Meta:
        model = IPRule
        fields = (
            'name', 'priority', 'enabled', 'description', 'object_type', 'device_types', 'clusters', 'roles', 'region',
            'site_group', 'site', 'location', 'vlan_group', 'vlan', 'interface_name', 'interface_type', 'mgmt_only',
            'order', 'fill_gaps', 'skip_first', 'skip_last', 'ip_status', 'ip_role', 'dns_name', 'make_primary', 'tags',
        )

    def __init__(self, data=None, *args, **kwargs):
        super().__init__(data, *args, **kwargs)
        # VLAN IDs and location names repeat, so look them up in the given group and site.
        for name, parent, lookup in (('vlan', 'vlan_group', 'group'), ('location', 'site', 'site')):
            if data and data.get(parent):
                key = f'{lookup}__{self.fields[parent].to_field_name}'
                self.fields[name].queryset = self.fields[name].queryset.filter(**{key: data[parent]})

    def clean_enabled(self):
        # A checkbox left out reads as False, but the default is on.
        return self.cleaned_data['enabled'] if 'enabled' in self.data else True

    def clean_make_primary(self):
        return self.cleaned_data['make_primary'] if 'make_primary' in self.data else True

    def clean(self):
        super().clean()

        def value(name, many=False):
            # Updating a rule: a column left out keeps the rule's own value.
            if name in self.fields or not self.instance.pk:
                return self.cleaned_data.get(name)
            current = getattr(self.instance, name)
            return list(current.all()) if many else current

        errors = IPRule.related_errors(
            value('object_type'), value('region'), value('vlan'),
            value('device_types', many=True), value('clusters', many=True),
        )
        if errors:
            # As plain messages: an update has no form field for a column left out.
            raise ValidationError(list(errors.values()))
        return self.cleaned_data


class AddIPForm(forms.Form):
    """
    The Add IP popup, for a device or VM no rule matches, or to pick another
    VLAN or type the address. Site, location and VLAN group narrow down the
    VLANs; the VLAN gives the address, unless one is typed. Site and
    role are asked only when a VM has none, and saved on it. Every change
    re-renders the popup (views.AddIPPopupView), so each list only offers
    what fits the choices above it, and the preview shows what Add IP will do.

    Built for one object, obj, and the user who adds the address, from the
    submitted values (data). Every list only holds objects the user may
    view. confirm: the values are for adding the address, so the VLAN (and
    a missing site and role) are required.

    Location is a filter, not saved: it offers the device's own location and
    the ones above it, so every VLAN on offer is one the device may use.

    A typed address with no VLAN picked sets the VLAN and VLAN group from
    the smallest prefix that holds it (vlan_from_address()). ip_from keeps
    the address that did so: when the address changes, they follow it
    again; a VLAN the user picks by hand stays. The field itself comes
    filled with the suggested address; ip_suggested keeps it, so an
    address left as filled is not counted as typed.

    The pills at the top choose where the address goes (mode):
    - Existing interface: pick one of the object's interfaces. One that is
      already in a VLAN only offers that VLAN.
    - New interface: the name is suggested from the VLAN by the rule's
      template (Vlan{vid} by default) and may be edited. name_from keeps
      the suggestion: while the name is the suggestion, it follows the
      VLAN; a name the user typed stays.

    A second row of pills chooses where the address comes from (source):
    a VLAN, as above, or one prefix (VRF, then prefix), such as a link
    network with no VLAN. From a prefix, the interface's VLAN is left alone
    and a new interface's name is typed.
    """
    NEW, EXISTING = 'new', 'existing'
    FROM_VLAN, FROM_PREFIX = 'vlan', 'prefix'
    required_fields = ()  # set by mark_required()

    # In the order the popup shows them: each narrows down the ones below.
    role = forms.ModelChoiceField(queryset=DeviceRole.objects.none(), required=False, label=_('Role'))
    site = forms.ModelChoiceField(queryset=Site.objects.none(), required=False, label=_('Site'))
    mode = forms.ChoiceField(
        choices=((NEW, _('New interface')), (EXISTING, _('Existing interface'))), required=False,
        widget=forms.RadioSelect, label=_('Interface'),
    )
    interface = forms.ModelChoiceField(queryset=Interface.objects.none(), required=False, label=_('Interface'))
    source = forms.ChoiceField(
        choices=((FROM_VLAN, _('VLAN')), (FROM_PREFIX, _('Prefix / VRF'))), required=False,
        widget=forms.RadioSelect, label=_('Address'),
    )
    vrf = forms.ModelChoiceField(
        queryset=VRF.objects.none(), required=False, label=_('VRF'), empty_label=_('Global'),
    )
    prefix = forms.ModelChoiceField(queryset=Prefix.objects.none(), required=False, label=_('Prefix'))
    location = forms.ModelChoiceField(queryset=Location.objects.none(), required=False, label=_('Location'))
    vlan_group = forms.ModelChoiceField(queryset=VLANGroup.objects.none(), required=False, label=_('VLAN group'))
    vlan = forms.ModelChoiceField(queryset=VLAN.objects.none(), required=False, label=_('VLAN'))
    interface_name = forms.CharField(required=False, max_length=64, label=_('Interface name'))
    name_from = forms.CharField(required=False, widget=forms.HiddenInput)
    ip_address = forms.CharField(required=False, label=_('IP address'))
    ip_from = forms.CharField(required=False, widget=forms.HiddenInput)
    ip_suggested = forms.CharField(required=False, widget=forms.HiddenInput)
    # The pencils next to the IP and interface name fields: checked, the field is open for typing.
    ip_edit = forms.BooleanField(required=False)
    name_edit = forms.BooleanField(required=False)

    def __init__(self, obj, user, data=None, confirm=False):
        data = data or {}
        # Only the popup's own fields; the CSRF token and shown address are not form data.
        super().__init__(data={key: data.get(key) for key in self.base_fields if key in data})
        self.obj, self.user, self.confirm = obj, user, confirm
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-select no-ts'
        self.fields['ip_address'].widget.attrs.update({'class': 'form-control', 'placeholder': _('next available')})
        self.fields['interface_name'].widget.attrs.update({'class': 'form-control', 'placeholder': _('Interface name')})
        for name in ('mode', 'source'):
            self.fields[name].widget.attrs['class'] = 'btn-check'  # rendered as pills by the template
        # An unused address picked from the list next to the IP field (not a form field): it goes into the
        # field, which opens for it.
        picked = (data.get('unused') or '').strip()
        if picked:
            self.data.update(ip_address=picked, ip_edit='1')
        # Locked (the default), the IP field holds the suggested address, greyed out: views.AddIPPopupView
        # fills it in, it follows the choices and is picked again when Add IP runs. The pencil (ip_edit)
        # opens it; an address typed there is used instead.
        self.ip_locked = not self.data.get('ip_edit')
        typed = (self.data.get('ip_address') or '').strip()
        if self.ip_locked:
            self.data.update(ip_address='', ip_suggested='')
            lock_widget(self.fields['ip_address'])
            self.address = None
        else:
            self.address = typed if typed and typed != self.data.get('ip_suggested') else None
        self.address_note = None  # why the typed address could not set the VLAN

        if obj.role_id:
            del self.fields['role']
        else:
            self.fields['role'].queryset = DeviceRole.objects.restrict(user, 'view').filter(vm_role=True)
        if obj.site_id:
            del self.fields['site']
            site = obj.site
        else:
            self.fields['site'].queryset = possible_sites(obj).restrict(user, 'view')
            site = self.pick('site', self.fields['site'].queryset)

        # Where the object will be once Add IP saves the site: the preview plans for this.
        self.target = placed(obj, site)
        self.mode, self.interface = self.choose_interface(user)

        # Where the address comes from: a VLAN (the default), or one prefix of some VRF.
        self.source = self.data.get('source')
        if self.source not in (self.FROM_VLAN, self.FROM_PREFIX):
            self.source = self.data['source'] = self.FROM_VLAN
        # picked_prefix, not prefix: Form.prefix is Django's field-name prefix.
        if self.source == self.FROM_PREFIX:
            for name in ('location', 'vlan_group', 'vlan'):
                self.fields.pop(name, None)
            self.vlan = None
            self.picked_prefix = self.setup_prefix(user, site)
        else:
            del self.fields['vrf'], self.fields['prefix']
            self.picked_prefix = None
            self.setup_vlan(user, site)
        self.suggest_interface_name()

    def setup_vlan(self, user, site):
        """The location, VLAN group and VLAN lists, and self.vlan: the address comes from a VLAN."""
        # The object at the location picked as filter: the VLANs on offer.
        self.probe = placed(self.obj, site)
        if is_device(self.obj) and self.obj.location_id:
            locations = Location.objects.restrict(user, 'view').filter(
                pk__in=self.obj.location.get_ancestors(include_self=True).values('pk'),
            )
            self.fields['location'].queryset = locations
            # The device's own location until the user picks another one or none.
            own = locations.filter(pk=self.obj.location_id).first()  # None when the user may not view it
            self.probe.location = self.choose('location', locations, default=own)
        else:
            # VMs have no location; a device without one has nothing to narrow down.
            del self.fields['location']

        # A VM without a site first needs one picked.
        vlans = available_vlans(self.probe).restrict(user, 'view') if site else VLAN.objects.none()
        # An interface already in a VLAN only takes that VLAN (plan.takes_vlan()).
        interface_vlan = self.interface.untagged_vlan if self.interface else None
        if interface_vlan is not None:
            vlans = vlans.filter(pk=interface_vlan.pk)
        groups = VLANGroup.objects.restrict(user, 'view').filter(pk__in=vlans.values('group')).order_by('name')
        self.fields['vlan_group'].queryset = groups
        moved = self.data.get('ip_from') and self.data['ip_from'] != self.address
        if self.address and site and (moved or not self.pick('vlan', vlans)):
            self.vlan_from_address(vlans)
        # The VLAN is only picked for the user when a rule matches once the picked site is saved (a VM
        # without one): that rule's VLAN, which Add IP will use anyway. The VLAN group is also picked
        # when one group is the narrowest fit (narrowest_group()).
        rule = IPRule.for_object(self.target) if site else None
        rule_vlan = vlans.filter(pk=rule.vlan_id).first() if rule else None
        if interface_vlan is not None:
            rule_vlan = vlans.first()  # the interface's own VLAN, if the object may use it
            if rule_vlan is None:
                self.address_note = _('Interface {interface} is in VLAN {vlan}, which is not available for '
                                      'this object.').format(
                    interface=self.interface, vlan=interface_vlan,
                )
        default_group = rule_vlan.group if rule_vlan else narrowest_group(groups, self.probe)
        group = self.choose('vlan_group', groups, default=default_group)
        if group:
            vlans = vlans.filter(group=group)
        vlans = vlans.select_related('group').order_by('vid')
        self.fields['vlan'].queryset = vlans
        self.vlan = self.choose('vlan', vlans, default=rule_vlan)

    def setup_prefix(self, user, site):
        """
        The VRF and prefix lists: the address comes from one prefix (a link
        network, or a prefix of a VRF), with or without a VLAN. Returns the
        picked prefix. Only prefixes the object may use are offered
        (plan.available_prefixes()). A typed address with no prefix picked
        picks the smallest offered prefix that holds it (ip_from as for VLANs).
        """
        vrfs = VRF.objects.restrict(user, 'view').order_by('name')
        self.fields['vrf'].queryset = vrfs
        vrf = self.pick('vrf', vrfs)
        prefixes = available_prefixes(self.target).restrict(user, 'view').filter(vrf=vrf).order_by('prefix')
        self.fields['prefix'].queryset = prefixes
        self.fields['prefix'].label_from_instance = prefix_label
        moved = self.data.get('ip_from') and self.data['ip_from'] != self.address
        if self.address and (moved or not self.pick('prefix', prefixes)):
            address = parse_address(self.address)
            holding = [prefix for prefix in prefixes if address is not None and address in prefix.prefix]
            if holding:
                smallest = max(holding, key=lambda prefix: prefix.prefix.prefixlen)
                self.data.update(prefix=str(smallest.pk), ip_from=self.address)
            else:
                self.address_note = _('None of the available prefixes contains {address}. Select the prefix.').format(
                    address=self.address,
                )
        return self.pick('prefix', prefixes)

    def choose_interface(self, user):
        """
        (mode, interface): the pill picked (default: Existing when the
        object has exactly one usable interface, else New) and the picked
        existing interface, or None. Only usable interfaces are offered
        (plan.usable_interface()); with none, the Existing pill is disabled.
        """
        interfaces = self.obj.interfaces.restrict(user, 'view').select_related('untagged_vlan').order_by('name')
        usable = [interface.pk for interface in interfaces if usable_interface(interface)]
        interfaces = interfaces.filter(pk__in=usable)
        self.fields['interface'].queryset = interfaces
        self.fields['interface'].label_from_instance = interface_label
        self.can_pick_interface = bool(usable)

        mode = self.data.get('mode')
        if mode not in (self.NEW, self.EXISTING) or not usable:
            mode = self.EXISTING if len(usable) == 1 else self.NEW
            self.data['mode'] = mode
        if mode == self.NEW:
            return mode, None
        only = interfaces.first() if len(usable) == 1 else None
        return mode, self.choose('interface', interfaces, default=only)

    def suggest_interface_name(self):
        """
        New interface: the name from the rule's template for the picked
        VLAN. Locked (the default) the field holds that suggestion, greyed
        out; the pencil (name_edit) opens it for a name of the user's own,
        which then stays. From a prefix there is no template: the field is
        open.
        """
        self.name_locked = self.name_lockable = False
        if self.mode != self.NEW:
            return
        if self.source == self.FROM_PREFIX:
            if self.data.get('interface_name') == self.data.get('name_from'):
                self.data.update(interface_name='', name_from='')  # a VLAN suggestion left over
            return
        suggested = ''
        if self.vlan is not None:
            rule = rule_for_vlan(self.target, self.vlan)
            existing = set(self.obj.interfaces.values_list('name', flat=True))
            # A rule whose template fails today's checks suggests nothing; the user types the name.
            if not naming.check_interface_name(rule.interface_name):
                suggested = naming.interface_name(rule, existing) or ''
        # Locked while waiting for a VLAN, or with a suggestion; nothing to suggest leaves it open.
        self.name_lockable = self.vlan is None or bool(suggested)
        self.name_locked = self.name_lockable and not self.data.get('name_edit')
        typed = (self.data.get('interface_name') or '').strip()
        if self.name_locked or not typed or typed == self.data.get('name_from'):
            self.data.update(interface_name=suggested, name_from=suggested)
        if self.name_locked:
            lock_widget(self.fields['interface_name'])

    @property
    def name_is_suggested(self):
        """True while the interface name is the locked suggestion (shown with a Suggested badge)."""
        return self.name_locked and bool(self.data.get('interface_name'))

    @property
    def ip_is_suggested(self):
        """True while the IP field holds the locked suggestion (filled in by views.AddIPPopupView)."""
        return self.ip_locked and bool(self.data.get('ip_address'))

    def other_source_values(self):
        """
        (name, value) of the other source's choices, which the popup keeps
        as hidden inputs, so switching between VLAN and prefix loses nothing.
        """
        names = ('location', 'vlan_group', 'vlan', 'vrf', 'prefix')
        return [(name, self.data[name]) for name in names if name not in self.fields and self.data.get(name)]

    def interface_choice(self):
        """The interface and prefix the popup chose, as keyword arguments for plan.plan_for()."""
        if self.mode == self.EXISTING:
            return {'interface': self.interface, 'prefix': self.picked_prefix}
        return {'interface_name': (self.data.get('interface_name') or '').strip() or None, 'prefix': self.picked_prefix}

    def vlan_from_address(self, vlans):
        """
        Pick the VLAN and VLAN group of the smallest prefix that holds the
        typed address, when that VLAN is one of vlans (those on offer).
        Otherwise leave them and say why in address_note.
        """
        address = parse_address(self.address)
        if address is None:
            self.address_note = _('This is not an IPv4 address.')
            return
        prefixes = containing_prefixes(address, self.user)
        if not prefixes:
            self.address_note = _('No active prefix contains {address}. Select the VLAN.').format(address=address)
            return
        # The smallest prefixes that hold it (more than one with VRFs).
        smallest = [prefix for prefix in prefixes if prefix.prefix.prefixlen == prefixes[0].prefix.prefixlen]
        offered = [prefix for prefix in smallest if prefix.vlan_id and vlans.filter(pk=prefix.vlan_id).exists()]
        if len(offered) == 1:
            vlan = offered[0].vlan
            self.data.update(vlan=str(vlan.pk), vlan_group=str(vlan.group_id or ''), ip_from=self.address)
        elif offered:
            self.address_note = _('Several prefixes contain {address}. Select the VLAN.').format(address=address)
        elif any(prefix.vlan_id for prefix in smallest):
            self.address_note = _('The VLAN of prefix {prefix} is not available for this '
                                  'object.').format(prefix=smallest[0])
        else:
            self.address_note = _('Prefix {prefix} has no VLAN. Select the VLAN.').format(prefix=smallest[0])

    def choose(self, name, queryset, default):
        """
        The chosen object of field name. When nothing valid is chosen, default
        (if it is in queryset) is selected, shown as chosen in the popup, and
        returned; but when the user picked the empty choice on purpose, that
        stays: None.
        """
        if found := self.pick(name, queryset):
            return found
        if default is not None and not queryset.filter(pk=default.pk).exists():
            default = None
        if name in self.data and not self.data[name]:
            return None
        if default is not None:
            self.data[name] = str(default.pk)
        return default

    def pick(self, name, queryset):
        """The chosen object of field name when it is in queryset, else None."""
        value = self.data.get(name)
        if not value or not str(value).isdecimal():
            return None
        return queryset.filter(pk=value).first()

    def missing(self):
        """
        Names of the fields the popup still needs before Add IP can do
        anything: required ones (required_names()) still empty.
        """
        names = [
            name for name in ('site', 'role')
            if name in self.fields and not self.pick(name, self.fields[name].queryset)
        ]
        if self.mode == self.EXISTING and self.interface is None:
            names.append('interface')
        if self.source == self.FROM_PREFIX:
            if self.picked_prefix is None:
                names.append('prefix')
        elif self.vlan is None:
            names.append('vlan')
        typed_name = (self.data.get('interface_name') or '').strip()
        if (self.vlan or self.picked_prefix) and self.mode == self.NEW and not typed_name:
            names.append('interface_name')
        return names

    def required_names(self):
        """Names of the fields Add IP needs with the chosen pills."""
        names = [name for name in ('site', 'role') if name in self.fields]
        names.append('interface' if self.mode == self.EXISTING else 'interface_name')
        names.append('prefix' if self.source == self.FROM_PREFIX else 'vlan')
        return names

    def mark_required(self):
        """
        Mark the fields Add IP needs the way NetBox does: an asterisk on the
        label (the template checks required_fields) and the input's required
        attribute, which keeps the Add IP button disabled while one is
        empty. Empty fields show no error; that only comes from Add IP.
        """
        self.required_fields = self.required_names()
        for name in self.required_fields:
            self.fields[name].widget.attrs['required'] = True

    def clean(self):
        data = super().clean()
        if self.confirm:
            for name in self.required_names():
                if not data.get(name):
                    self.add_error(name, _('This field is required.'))
        # Only the chosen pill's answer goes to Add IP.
        if self.mode == self.EXISTING:
            data['interface_name'] = ''
        else:
            data['interface'] = None
        return data

    def error_text(self):
        """The form's errors in one line, for a message: 'VLAN: Required.; Site: ...'."""
        parts = []
        for name, errors in self.errors.items():
            text = ' '.join(errors)
            parts.append(f'{self.fields[name].label}: {text}' if name in self.fields else text)
        return '; '.join(parts)


def lock_widget(field):
    """Grey out a suggested field and make it read-only, like netbox-naming-convention's Name field."""
    field.widget.attrs.update({
        'readonly': True, 'style': 'background-color: var(--tblr-secondary-bg); color: var(--tblr-secondary)',
    })


def interface_label(interface):
    """An interface in the popup's list: 'eth0 (VLAN 100)' when it is in a VLAN."""
    if interface.untagged_vlan_id:
        return f'{interface.name} (VLAN {interface.untagged_vlan.vid})'
    return interface.name


def prefix_label(prefix):
    """A prefix in the popup's list: '10.0.0.0/30 (VLAN 100, uplink)'."""
    notes = [f'VLAN {prefix.vlan.vid}'] if prefix.vlan_id else []
    if prefix.description:
        notes.append(prefix.description)
    return f'{prefix.prefix} ({", ".join(notes)})' if notes else str(prefix.prefix)


def possible_sites(vm):
    """
    The sites a VM without one may get: those its cluster's scope allows (or
    its host device's site), so NetBox doesn't refuse the pick on save.
    """
    sites = Site.objects.all()
    device = getattr(vm, 'device', None)
    if device is not None and device.site_id:
        return sites.filter(pk=device.site_id)
    cluster = vm.cluster
    if cluster is None:
        return sites
    if cluster._site_id:
        return sites.filter(pk=cluster._site_id)
    if cluster._site_group_id:
        return sites.filter(group__in=cluster._site_group.get_descendants(include_self=True))
    if cluster._region_id:
        return sites.filter(region__in=cluster._region.get_descendants(include_self=True))
    return sites


def narrowest_group(groups, obj):
    """
    The VLAN group to pick for obj (placed at the popup's site and location)
    from groups, or None. The only group on offer; otherwise the narrowest
    scope with groups decides: location (deepest first), then site, site
    group and region (deepest first). One group there is picked; several
    there are left for the user.
    """
    found = list(groups[:2])
    if len(found) < 2:
        return found[0] if found else None
    site = obj.site
    location = getattr(obj, 'location', None)
    scopes = []
    if location is not None:
        scopes += list(location.get_ancestors(ascending=True, include_self=True))
    if site is not None:
        scopes.append(site)
        if site.group_id:
            scopes += list(site.group.get_ancestors(ascending=True, include_self=True))
        if site.region_id:
            scopes += list(site.region.get_ancestors(ascending=True, include_self=True))
    for scope in scopes:
        at_scope = list(groups.filter(
            scope_type=ContentType.objects.get_for_model(scope), scope_id=scope.pk,
        )[:2])
        if at_scope:
            return at_scope[0] if len(at_scope) == 1 else None
    return None
