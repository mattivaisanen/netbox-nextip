"""
What the Add IP button of a device or VM would do: which rule, which
interface and which address. Shown on the device page and done by
assign.py. Reads only.

The interface: a device or VM with exactly one interface gets the address
there, when it can take the rule's VLAN without losing its own (see
takes_vlan()). Otherwise a new interface named by the rule's template (or
the existing one with that name). The Add IP popup can choose instead: an
existing interface, or a new one with a name of the user's own, and take
the address from one prefix instead of a VLAN (a link network, or a prefix
of some VRF): the interface's VLAN is then left as it is.
"""
import copy
from dataclasses import dataclass

from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from dcim.choices import InterfaceModeChoices
from ipam.choices import PrefixStatusChoices
from ipam.models import IPRange, Prefix, VLAN

from . import naming
from .allocation import check_address, suggest, Suggestion, TYPED_PROBLEMS
from .models import IPRule

# Why the interface can't be used.
NO_NAME = 'no-name'                # every {n} name is in use
INTERFACE_IN_USE = 'in-use'        # the named interface is in another VLAN, a trunk, disabled or a LAG member
BAD_TEMPLATE = 'bad-template'      # the rule's name templates fail today's checks (saved before them)
NAME_TAKEN = 'name-taken'          # the new interface's name (typed in the popup) is in use
INTERFACE_GONE = 'gone'            # the interface picked in the popup was deleted
NO_INTERFACE = 'no-interface'      # an address from a prefix, but no interface chosen

# Interface problems, in words: Add IP refuses with these when the popup chose the interface.
INTERFACE_PROBLEMS = {
    INTERFACE_IN_USE: _('the interface is in another VLAN, a trunk, disabled or a LAG member'),
    NAME_TAKEN: _('an interface with that name exists already; pick it under "Existing interface"'),
    INTERFACE_GONE: _('the interface was deleted in the meantime'),
    NO_INTERFACE: _('choose the interface'),
}


@dataclass
class Plan:
    rule: IPRule
    interface_name: str | None
    interface: object | None = None     # the existing interface to use, or None: create one
    suggestion: Suggestion | None = None
    problem: str | None = None      # NO_NAME, INTERFACE_IN_USE or the suggestion's problem

    @property
    def address(self):
        return None if self.problem else self.suggestion.address

    @property
    def problem_text(self):
        """Why a typed address can't be used, in words; None for other problems."""
        return TYPED_PROBLEMS.get(self.problem)

    @property
    def interface_problem_text(self):
        """Why the chosen interface can't be used, in words; None for other problems."""
        return INTERFACE_PROBLEMS.get(self.problem)


def plan_for(obj, vlan=None, address=None, interface=None, interface_name=None, prefix=None):
    """
    The Plan for a device or VM, or None when it has a primary IPv4 or no
    rule matches. With vlan (picked in the Add IP popup), the matching rule
    is used when it has that VLAN, otherwise the default rule for that VLAN
    (default_rule()). With address (typed in the popup), that address is
    checked and used instead of the next free one.

    The popup may also choose the interface: interface, an existing one of
    obj (looked up again, so a stale copy is never written), or
    interface_name, the name of a new one. Without either, the rule decides.

    With prefix (picked in the popup instead of a VLAN), the address comes
    from that prefix, with the default rule's settings and no VLAN; the
    popup must then choose the interface.
    """
    if obj.primary_ip4_id:
        return None
    if prefix is not None:
        rule = default_rule(obj)
    elif vlan is not None:
        rule = rule_for_vlan(obj, vlan)
    else:
        rule = IPRule.for_object(obj)
    if rule is None:
        return None
    interfaces = {interface.name: interface for interface in obj.interfaces.all()}
    if address:
        suggestion = check_address(address, vlan=None if prefix else rule.vlan, prefix=prefix)
    else:
        suggestion = suggest(rule, prefix=prefix)
    chosen = interface is not None or bool(interface_name)
    # A chosen interface makes the rule's interface name template unused; the DNS one still counts.
    if (not chosen and naming.check_interface_name(rule.interface_name)) or naming.check_dns_name(rule.dns_name):
        # A rule saved before the template checks got stricter: say so rather than make a junk name.
        return Plan(rule, None, suggestion=suggestion, problem=BAD_TEMPLATE)

    if interface is not None:
        # An existing interface, picked in the popup.
        current = next((found for found in interfaces.values() if found.pk == interface.pk), None)
        if current is None:
            return Plan(rule, interface.name, suggestion=suggestion, problem=INTERFACE_GONE)
        # From a prefix the interface keeps its VLAN, so any usable one will do.
        fits = takes_vlan(current, rule.vlan_id) if rule.vlan_id else usable_interface(current)
        problem = suggestion.problem if fits else INTERFACE_IN_USE
        return Plan(rule, current.name, interface=current, suggestion=suggestion, problem=problem)
    if interface_name:
        # A new interface with the name typed (or left as suggested) in the popup.
        problem = NAME_TAKEN if interface_name in interfaces else suggestion.problem
        return Plan(rule, interface_name, suggestion=suggestion, problem=problem)
    if not rule.vlan_id:
        # A prefix with nothing chosen: no template to name an interface after.
        return Plan(rule, None, suggestion=suggestion, problem=NO_INTERFACE)

    if len(interfaces) == 1:
        only = next(iter(interfaces.values()))
        if takes_vlan(only, rule.vlan_id):
            return Plan(rule, only.name, interface=only, suggestion=suggestion, problem=suggestion.problem)
    name = naming.interface_name(rule, interfaces)
    plan = Plan(rule, name, interface=interfaces.get(name), suggestion=suggestion)
    if name is None:
        plan.problem = NO_NAME
    elif plan.interface and not takes_vlan(plan.interface, rule.vlan_id):
        plan.problem = INTERFACE_IN_USE
    else:
        plan.problem = plan.suggestion.problem
    return plan


def rule_for_vlan(obj, vlan):
    """The rule Add IP uses for obj with vlan picked in the popup (see plan_for())."""
    rule = IPRule.for_object(obj)
    return rule if rule is not None and rule.vlan_id == vlan.pk else default_rule(obj, vlan)


def usable_interface(interface):
    """
    True when the interface could get an address from some VLAN: enabled,
    not a LAG member and not a trunk (takes_vlan()). The popup only offers
    these under "Existing interface".
    """
    if not interface.enabled or getattr(interface, 'lag_id', None):
        return False
    return interface.mode in ('', None, InterfaceModeChoices.MODE_ACCESS)


def takes_vlan(interface, vlan_id):
    """
    True when the interface may get vlan_id as its untagged VLAN: it has it
    already, or it is not an 802.1Q trunk and has no untagged VLAN yet. A
    trunk (tagged, tagged all, Q-in-Q) is never changed, because setting its
    untagged VLAN would change the native VLAN of an uplink. A disabled
    interface or a LAG member is never used.
    """
    if not interface.enabled or getattr(interface, 'lag_id', None):
        return False
    if interface.untagged_vlan_id == vlan_id:
        return True
    return interface.untagged_vlan_id is None and interface.mode in ('', None, InterfaceModeChoices.MODE_ACCESS)


def default_rule(obj, vlan=None):
    """
    An unsaved rule with every default, for the Add IP popup of a device no
    rule matches: the address after the last used one in the VLAN, on the
    only interface or a new Vlan<vid> interface, made primary. Without vlan
    (an address from a prefix), the rule has no VLAN: rule.vlan_id is None.
    """
    rule = IPRule(name='', object_type=obj._meta.model_name)
    if vlan is not None:
        rule.vlan = vlan
    return rule


def placed(obj, site=None, location=None):
    """
    A copy of obj (not saved) with the given site and location, to ask which
    VLANs it could use there. Unchanged fields stay as they are; obj itself
    is not touched (Django copies the instance state and its cache).
    """
    probe = copy.copy(obj)
    if site is not None:
        probe.site = site
    if location is not None and hasattr(probe, 'location'):
        probe.location = location
    return probe


def view_flags(plan, user):
    """
    Template flags: may the user see the plan's VLAN and the prefix or range
    the address comes from? Object permissions count, not only model ones.
    """
    if plan is None:
        return {'can_view_vlan': False, 'can_view_prefix': False}
    suggestion = plan.suggestion
    source = suggestion and (suggestion.range or suggestion.prefix)
    source_model = IPRange if suggestion and suggestion.range else Prefix
    return {
        'can_view_vlan': VLAN.objects.restrict(user, 'view').filter(pk=plan.rule.vlan_id).exists(),
        'can_view_prefix': bool(source) and source_model.objects.restrict(user, 'view').filter(pk=source.pk).exists(),
    }


def is_device(obj):
    """True for a device, False for a virtual machine."""
    return obj._meta.model_name == 'device'


def available_vlans(obj):
    """The VLANs NetBox lets the device or VM use (by site, location, cluster and VLAN group scope)."""
    if is_device(obj):
        return VLAN.objects.get_for_device(obj)
    return VLAN.objects.get_for_virtualmachine(obj)


def available_prefixes(obj):
    """
    The active IPv4 prefixes a device or VM may take an address from, for
    the popup's prefix source: those with no scope, or scoped to its
    location (or one above it), site, site group or region (or one above
    them). The same reach NetBox gives VLANs by scope.
    """
    prefixes = Prefix.objects.filter(status=PrefixStatusChoices.STATUS_ACTIVE, prefix__family=4)
    reach = Q(scope_type__isnull=True)
    site = obj.site
    if site is not None:
        # A prefix scoped to a location also caches its site, so "the site" means no location.
        reach |= Q(_site=site, _location__isnull=True)
        if site.region_id:
            reach |= Q(_region__in=site.region.get_ancestors(include_self=True), _site__isnull=True)
        if site.group_id:
            reach |= Q(_site_group__in=site.group.get_ancestors(include_self=True), _site__isnull=True)
    location = getattr(obj, 'location', None)
    if location is not None:
        reach |= Q(_location__in=location.get_ancestors(include_self=True))
    return prefixes.filter(reach)
