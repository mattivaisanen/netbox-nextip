"""The IP section of NetBox's create forms, and the rule list's import, bulk edit and filters."""
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import ObjectType
from dcim.models import Device, DeviceRole, DeviceType, Interface, Manufacturer, Region, Site
from ipam.models import VLAN, IPAddress, Prefix
from users.models import ObjectPermission
from virtualization.models import Cluster, ClusterType, VirtualMachine

from ..filtersets import IPRuleFilterSet
from ..models import IPRule


class FormTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.north = Region.objects.create(name='North', slug='north')
        cls.city = Region.objects.create(name='City', slug='city', parent=cls.north)
        cls.site = Site.objects.create(name='Site 1', slug='site-1', region=cls.city)
        maker = Manufacturer.objects.create(name='Maker', slug='maker')
        cls.type = DeviceType.objects.create(manufacturer=maker, model='Switch', slug='switch')
        cls.role = DeviceRole.objects.create(name='Network', slug='network')
        cls.cluster = Cluster.objects.create(
            name='Cluster 1', type=ClusterType.objects.create(name='Type', slug='type'),
        )
        cls.vlan = VLAN.objects.create(vid=110, name='Mgmt')
        Prefix.objects.create(prefix='10.1.10.0/24', vlan=cls.vlan)
        cls.user = get_user_model().objects.create(username='admin', is_superuser=True)
        cls.device_url = reverse('dcim:device_add')

    def setUp(self):
        self.client.force_login(self.user)

    def device_data(self, **fields):
        return {
            'name': 'sw1', 'site': self.site.pk, 'device_type': self.type.pk, 'role': self.role.pk,
            'status': 'active', **fields,
        }

    def limited_user(self, *permissions):
        """Log in as a user with these (model, actions, constraints) permissions."""
        user = get_user_model().objects.create(username='limited')
        for number, (model, actions, constraints) in enumerate(permissions):
            permission = ObjectPermission.objects.create(
                name=f'permission {number}', actions=actions, constraints=constraints,
            )
            permission.object_types.set([ObjectType.objects.get_for_model(model)])
            permission.users.add(user)
        self.client.force_login(user)

    def test_create_with_address(self):
        """Both create forms add the address with the object; without a VLAN they add none."""
        self.assertContains(self.client.get(self.device_url), 'nextip-section')
        self.client.post(self.device_url, self.device_data(nextip_vlan=self.vlan.pk))
        ip = Device.objects.get(name='sw1').primary_ip4
        self.assertEqual((str(ip.address), ip.assigned_object.name), ('10.1.10.2/24', 'Vlan110'))

        self.client.post(self.device_url, self.device_data(name='sw2'))
        self.assertIsNone(Device.objects.get(name='sw2').primary_ip4)

        self.client.post(reverse('virtualization:virtualmachine_add'), {
            'name': 'vm1', 'status': 'active', 'start_on_boot': 'off', 'cluster': self.cluster.pk,
            'site': self.site.pk, 'nextip_vlan': self.vlan.pk,
        })
        self.assertEqual(str(VirtualMachine.objects.get(name='vm1').primary_ip4.address), '10.1.10.3/24')

    def test_taken_address_creates_nothing(self):
        IPAddress.objects.create(address='10.1.10.9/24', status='deprecated')
        page = self.client.post(
            self.device_url, self.device_data(nextip_vlan=self.vlan.pk, nextip_ip_address='10.1.10.9'),
        )
        self.assertContains(page, 'No IP address was added')
        self.assertFalse(Device.objects.exists())

    def test_section_follows_view_permissions(self):
        """The section's hints only come from VLANs and prefixes the user may view."""
        self.limited_user(
            (Device, ['view', 'add', 'change'], None), (Interface, ['add'], None), (IPAddress, ['add'], None),
            (Site, ['view'], None), (VLAN, ['view'], {'vid': 999}), (Prefix, ['view'], None),
        )
        values = {'site': self.site.pk, 'nextip_vlan': self.vlan.pk}
        page = self.client.get(self.device_url, values)
        self.assertContains(page, 'nextip-section')
        self.assertNotContains(page, '10.1.10.2')
        ObjectPermission.objects.filter(constraints={'vid': 999}).update(constraints=None)
        self.assertContains(self.client.get(self.device_url, values), '10.1.10.2')

    def test_odd_values(self):
        """Values that are not IDs, or name nothing, are ignored."""
        for value in ('²', '999999'):
            page = self.client.get(self.device_url, {'site': value, 'device_type': value, 'nextip_vlan': self.vlan.pk})
            self.assertEqual(page.status_code, 200)
            page = self.client.get(self.device_url, {'nextip_vlan': value})
            self.assertEqual(page.status_code, 200)

    def test_import_and_bulk_edit(self):
        """Import fills in the defaults; bulk edit refuses to leave a rule without a scope."""
        VLAN.objects.create(vid=120, name='Other')
        self.client.post(reverse('plugins:netbox_nextip:iprule_bulk_import'), {
            'data': 'name,object_type,region,device_types,vlan\ncity,device,city,switch,110',
            'format': 'csv', 'csv_delimiter': ',', 'import_method': 'direct',
        })
        rule = IPRule.objects.get(name='city')
        self.assertEqual(
            (rule.vlan, rule.enabled, rule.make_primary, rule.priority, rule.interface_name),
            (self.vlan, True, True, 100, 'Vlan{vid}'),
        )
        self.assertEqual(list(rule.device_types.all()), [self.type])

        vms = IPRule.objects.create(name='vms', object_type='virtualmachine', region=self.city, vlan=self.vlan)
        url = reverse('plugins:netbox_nextip:iprule_bulk_edit')
        self.client.post(url, {'pk': [rule.pk, vms.pk], 'priority': 5, '_apply': '1'})
        self.assertEqual(IPRule.objects.filter(priority=5).count(), 2)
        self.client.post(url, {'pk': [vms.pk], '_nullify': 'region', '_apply': '1'})
        vms.refresh_from_db()
        self.assertEqual(vms.region, self.city)

    def test_region_filter_includes_child_regions(self):
        rule = IPRule.objects.create(name='city', region=self.city, vlan=self.vlan)
        found = IPRuleFilterSet({'region_id': [self.north.pk]}, IPRule.objects.all()).qs
        self.assertEqual(list(found), [rule])

    def test_rule_lookup_queries(self):
        """Finding a rule takes the same number of queries with one rule as with many."""
        device = Device.objects.create(name='sw1', site=self.site, device_type=self.type, role=self.role)

        IPRule.objects.create(name='rule 0', region=self.city, vlan=self.vlan)
        with CaptureQueriesContext(connection) as one_rule:
            IPRule.for_object(Device.objects.get(pk=device.pk))
        for number in range(1, 10):
            IPRule.objects.create(name=f'rule {number}', region=self.city, vlan=self.vlan)
        with self.assertNumQueries(len(one_rule)):
            IPRule.for_object(Device.objects.get(pk=device.pk))
