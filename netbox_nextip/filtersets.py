import django_filters
from django.db.models import Q

from dcim.models import DeviceRole, DeviceType, Location, Region, Site, SiteGroup
from ipam.models import VLAN
from netbox.filtersets import NetBoxModelFilterSet
from utilities.filters import TreeNodeMultipleChoiceFilter
from virtualization.models import Cluster

from .choices import RuleObjectChoices
from .models import IPRule


class IPRuleFilterSet(NetBoxModelFilterSet):
    object_type = django_filters.MultipleChoiceFilter(choices=RuleObjectChoices)
    role_id = django_filters.ModelMultipleChoiceFilter(field_name='roles', queryset=DeviceRole.objects.all())
    vlan_id = django_filters.ModelMultipleChoiceFilter(field_name='vlan', queryset=VLAN.objects.all())
    device_type_id = django_filters.ModelMultipleChoiceFilter(
        field_name='device_types', queryset=DeviceType.objects.all(),
    )
    cluster_id = django_filters.ModelMultipleChoiceFilter(field_name='clusters', queryset=Cluster.objects.all())
    # Like NetBox's own lists, these include rules for the regions, groups and locations below the picked one.
    region_id = TreeNodeMultipleChoiceFilter(field_name='region', lookup_expr='in', queryset=Region.objects.all())
    site_group_id = TreeNodeMultipleChoiceFilter(
        field_name='site_group', lookup_expr='in', queryset=SiteGroup.objects.all(),
    )
    site_id = django_filters.ModelMultipleChoiceFilter(field_name='site', queryset=Site.objects.all())
    location_id = TreeNodeMultipleChoiceFilter(field_name='location', lookup_expr='in', queryset=Location.objects.all())

    class Meta:
        model = IPRule
        fields = ('id', 'name', 'priority', 'enabled', 'interface_name', 'order', 'fill_gaps')

    def search(self, queryset, name, value):
        if not value.strip():
            return queryset
        return queryset.filter(Q(name__icontains=value) | Q(description__icontains=value))
