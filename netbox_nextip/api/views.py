from ipam.api.views import IPAddressViewSet
from ipam.models import VLAN
from netbox.api.viewsets import NetBoxModelViewSet

from ..allocation import unassigned_addresses
from ..filtersets import IPRuleFilterSet
from ..models import IPRule
from .serializers import IPRuleSerializer


class IPRuleViewSet(NetBoxModelViewSet):
    queryset = IPRule.objects.select_related('vlan', 'region', 'site_group', 'site', 'location').prefetch_related(
        'device_types', 'roles', 'clusters', 'tags',
    )
    serializer_class = IPRuleSerializer
    filterset_class = IPRuleFilterSet


class UnassignedAddressViewSet(IPAddressViewSet):
    """
    The IP addresses of a VLAN (?vlan_id=) that exist but are not in use
    (allocation.unassigned_addresses()), in NetBox's own IP address format.
    Read only; it feeds the "Existing address" list of the device and VM
    create forms (create_form.py).
    """
    http_method_names = ['get', 'head', 'options']

    def get_queryset(self):
        queryset = super().get_queryset()
        vlan_id = self.request.query_params.get('vlan_id', '')
        vlans = VLAN.objects.restrict(self.request.user, 'view')
        vlan = vlans.filter(pk=vlan_id).first() if vlan_id.isdecimal() else None
        if vlan is None:
            return queryset.none()
        return queryset.filter(pk__in=[ip.pk for ip in unassigned_addresses(vlan)])
