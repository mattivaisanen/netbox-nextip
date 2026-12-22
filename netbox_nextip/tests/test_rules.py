"""Which rule a device gets, and what Add IP creates."""
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.urls import reverse

from core.models import ObjectType
from dcim.models import Device, DeviceRole, DeviceType, Interface, Manufacturer, Region, Site
from extras.models import Tag
from ipam.models import VLAN, VRF, IPAddress, Prefix, VLANGroup
from netbox.constants import ADVISORY_LOCK_KEYS
from users.models import ObjectPermission
from virtualization.models import Cluster, ClusterType, VirtualMachine, VMInterface

from ..assign import assign
from ..models import IPRule
from ..plan import plan_for


class RuleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.north = Region.objects.create(name='North', slug='north')
        cls.city = Region.objects.create(name='City', slug='city', parent=cls.north)
        cls.site = Site.objects.create(name='Site 1', slug='site-1', region=cls.city)
        maker = Manufacturer.objects.create(name='Maker', slug='maker')
        cls.ap = DeviceType.objects.create(manufacturer=maker, model='AP', slug='ap')
        cls.switch = DeviceType.objects.create(manufacturer=maker, model='Switch', slug='switch')
        cls.role = DeviceRole.objects.create(name='Network', slug='network')
        cls.device = Device.objects.create(name='ap1', site=cls.site, device_type=cls.ap, role=cls.role)
        cls.vlan = VLAN.objects.create(vid=110, name='Mgmt')
        Prefix.objects.create(prefix='10.1.10.0/24', vlan=cls.vlan)
        IPAddress.objects.create(address='10.1.10.5/24')
        cls.user = get_user_model().objects.create(username='admin', is_superuser=True)

    def rule(self, name, **fields):
        return IPRule.objects.create(name=name, vlan=self.vlan, **fields)

    def test_scope_is_required(self):
        """A rule with no region and a VLAN outside a scoped VLAN group would apply everywhere."""
        with self.assertRaises(ValidationError):
            IPRule(name='everywhere', vlan=self.vlan).full_clean()

    def test_rule_that_lost_its_scope_matches_nothing(self):
        """A rule scoped only by its VLAN group stops matching when the group loses its scope."""
        group = VLANGroup.objects.create(name='Site 1 VLANs', slug='site-1-vlans', scope=self.site)
        VLAN.objects.filter(pk=self.vlan.pk).update(group=group)
        rule = IPRule.objects.create(name='by-group', vlan=VLAN.objects.get(pk=self.vlan.pk))
        self.assertEqual(IPRule.for_object(self.device), rule)
        # update(): no other plugin may hold the change back.
        VLANGroup.objects.filter(pk=group.pk).update(scope_type=None, scope_id=None)
        self.assertIsNone(IPRule.for_object(self.device))

    def test_narrowest_rule_wins(self):
        """Same priority: the rule for the child region beats the parent's; other types never match."""
        self.rule('a-north', region=self.north)
        city = self.rule('city', region=self.city)
        self.rule('switches', region=self.city).device_types.set([self.switch])
        plan = plan_for(self.device)
        self.assertEqual((plan.rule, plan.interface_name, plan.address), (city, 'Vlan110', '10.1.10.6/24'))

    def test_role_rule(self):
        """A rule with roles only matches devices of those roles, and beats one without roles."""
        printers = DeviceRole.objects.create(name='Printer', slug='printer')
        self.rule('any-role', region=self.city)
        network = self.rule('network', region=self.city)
        network.roles.set([self.role])
        self.rule('printers', region=self.city, priority=1).roles.set([printers])
        self.assertEqual(IPRule.for_object(self.device), network)

    @override_settings(LOGIN_REQUIRED=True, EXEMPT_VIEW_PERMISSIONS=['*'])
    def test_add_ip(self):
        """Add IP creates the interface in the rule's VLAN, the address and the primary IP."""
        self.rule('city', region=self.city, dns_name='{device}.example.net')
        self.client.force_login(self.user)
        url = reverse('plugins:netbox_nextip:add_ip_device', args=[self.device.pk])
        self.client.post(url, {'address': '10.1.10.6/24'})

        self.device.refresh_from_db()
        ip = self.device.primary_ip4
        self.assertEqual(str(ip.address), '10.1.10.6/24')
        self.assertEqual((ip.assigned_object.name, ip.assigned_object.untagged_vlan), ('Vlan110', self.vlan))
        self.assertEqual(ip.dns_name, 'ap1.example.net')
        self.assertIsNone(plan_for(self.device))
        self.assertNotContains(self.client.get(self.device.get_absolute_url()), 'Add IP address')

    def test_second_click_adds_nothing(self):
        """A click with a stale page (the primary IP was set after it loaded) adds nothing."""
        self.rule('city', region=self.city)
        stale = Device.objects.get(pk=self.device.pk)
        # The first click's result, written with update() so no other plugin can hold the change back.
        ip = IPAddress.objects.create(address='10.1.10.6/24')
        Device.objects.filter(pk=self.device.pk).update(primary_ip4=ip)
        self.assertIsNone(assign(stale, self.user))
        self.assertEqual(IPAddress.objects.count(), 2)

    def test_change_permission_before_write(self):
        """Add IP needs the user's change permission on each object as it is before the change."""
        cluster = Cluster.objects.create(
            name='Cluster 1', type=ClusterType.objects.create(name='Type', slug='type'),
        )
        vm = VirtualMachine.objects.create(name='vm1', cluster=cluster)
        eth0 = VMInterface.objects.create(virtual_machine=vm, name='eth0')
        reserved = IPAddress.objects.create(address='10.1.10.20/24', status='reserved')
        user = get_user_model().objects.create(username='limited')
        permissions = {}
        for model, actions in (
            (IPAddress, ['add']), (VMInterface, ['add']),
            (VirtualMachine, ['change']), (VMInterface, ['change']), (IPAddress, ['change']),
        ):
            permission = ObjectPermission.objects.create(name=f'{model.__name__} {actions[0]}', actions=actions)
            permission.object_types.set([ObjectType.objects.get_for_model(model)])
            permission.users.add(user)
            permissions[model] = permission   # the change permission, when a model has both

        new_interface = {'vlan': self.vlan, 'interface_name': 'eth1'}
        cases = (
            (VirtualMachine, {'site__name': 'Site 1'}, {**new_interface, 'site': self.site}),
            (VirtualMachine, {'primary_ip4__isnull': False}, new_interface),
            (VMInterface, {'mode': 'access'}, {'vlan': self.vlan, 'interface': eth0}),
            (IPAddress, {'status': 'active'}, {**new_interface, 'ip_address': '10.1.10.20'}),
        )
        for model, constraints, choice in cases:
            with self.subTest(model=model.__name__, constraints=constraints):
                ObjectPermission.objects.filter(pk=permissions[model].pk).update(constraints=constraints)
                # A new user object each time: NetBox caches the permissions on it.
                with self.assertRaises(PermissionDenied):
                    assign(vm, get_user_model().objects.get(pk=user.pk), choice)
                ObjectPermission.objects.filter(pk=permissions[model].pk).update(constraints=None)
                vm.refresh_from_db()
                eth0.refresh_from_db()
                reserved.refresh_from_db()
                self.assertEqual(
                    (vm.site, vm.primary_ip4, eth0.untagged_vlan, reserved.status, vm.interfaces.count()),
                    (None, None, None, 'reserved', 1),
                )

        # Without the limits, the same user may do it.
        ip = assign(vm, get_user_model().objects.get(pk=user.pk), cases[-1][2])
        self.assertEqual((ip.pk, ip.status), (reserved.pk, 'active'))

    def test_lock_is_kept_until_commit(self):
        """In a surrounding transaction (the create forms), the address lock is held until that one ends."""
        self.rule('city', region=self.city)
        assign(self.device, self.user)
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid() AND objid = %s",
                [ADVISORY_LOCK_KEYS['available-ips']],
            )
            self.assertEqual(cursor.fetchone()[0], 1)

    def test_only_interface_is_used(self):
        """A device with one interface gets the address there, unless it is a trunk; with two, a new interface."""
        self.rule('city', region=self.city)
        eth0 = Interface.objects.create(device=self.device, name='eth0', type='1000base-t', mode='tagged')
        self.assertEqual(plan_for(self.device).interface_name, 'Vlan110')
        Interface.objects.filter(pk=eth0.pk).update(mode='')
        self.assertEqual(plan_for(self.device).interface.name, 'eth0')
        Interface.objects.create(device=self.device, name='eth1', type='1000base-t')
        plan = plan_for(self.device)
        self.assertEqual((plan.interface, plan.interface_name), (None, 'Vlan110'))

    @override_settings(LOGIN_REQUIRED=True, EXEMPT_VIEW_PERMISSIONS=['*'])
    def test_popup_without_rule(self):
        """No rule: the popup's VLAN gives the address, on a new Vlan<vid> interface."""
        self.client.force_login(self.user)
        popup = reverse('plugins:netbox_nextip:add_ip_popup_device', args=[self.device.pk])
        page = self.client.get(self.device.get_absolute_url())
        self.assertContains(page, popup)
        self.assertContains(page, 'Add IP address')
        # Nothing is picked for the user without a rule; picking the VLAN shows what Add IP will do.
        empty = self.client.get(popup)
        self.assertNotContains(empty, '10.1.10.6/24')
        # The empty VLAN is marked required (NetBox's asterisk), not shown as an error before Add IP.
        self.assertContains(empty, 'col-form-label required')
        self.assertNotContains(empty, 'is-invalid')
        self.assertContains(self.client.get(popup, {'vlan': self.vlan.pk}), '10.1.10.6/24')
        url = reverse('plugins:netbox_nextip:add_ip_device', args=[self.device.pk])
        self.client.post(url, {'vlan': self.vlan.pk})
        self.device.refresh_from_db()
        self.assertEqual(
            (str(self.device.primary_ip4.address), self.device.primary_ip4.assigned_object.name),
            ('10.1.10.6/24', 'Vlan110'),
        )

    @override_settings(LOGIN_REQUIRED=True, EXEMPT_VIEW_PERMISSIONS=['*'])
    def test_typed_address(self):
        """A typed address alone picks the VLAN from its prefix; taken or reserved ones are refused."""
        self.rule('city', region=self.city)
        # A deprecated address counts as in use (an unused active one could be picked).
        IPAddress.objects.filter(address='10.1.10.5/24').update(status='deprecated')
        self.client.force_login(self.user)
        popup = reverse('plugins:netbox_nextip:add_ip_popup_device', args=[self.device.pk])
        page = self.client.get(popup, {'ip_edit': '1', 'ip_address': '10.1.10.50'})
        self.assertRegex(page.content.decode(), rf'value="{self.vlan.pk}"\s+selected')
        self.assertContains(page, '10.1.10.50/24')
        for taken in ('10.1.10.5', '10.1.10.1', '10.1.10.255', '10.9.9.9'):
            page = self.client.get(popup, {'vlan': self.vlan.pk, 'ip_edit': '1', 'ip_address': taken})
            self.assertNotContains(page, 'name="address"')

        url = reverse('plugins:netbox_nextip:add_ip_device', args=[self.device.pk])
        self.client.post(url, {'popup': '1', 'vlan': self.vlan.pk, 'ip_edit': '1', 'ip_address': '10.1.10.5'})
        self.assertEqual(IPAddress.objects.count(), 1)
        self.client.post(url, {'popup': '1', 'ip_edit': '1', 'ip_address': '10.1.10.50'})
        self.device.refresh_from_db()
        self.assertEqual(str(self.device.primary_ip4.address), '10.1.10.50/24')

    @override_settings(LOGIN_REQUIRED=True, EXEMPT_VIEW_PERMISSIONS=['*'])
    def test_popup_interface_choice(self):
        """
        The popup's pills: a new interface with an edited name, or an existing
        interface; an unused existing address is assigned, not created again.
        """
        self.client.force_login(self.user)
        popup = reverse('plugins:netbox_nextip:add_ip_popup_device', args=[self.device.pk])
        url = reverse('plugins:netbox_nextip:add_ip_device', args=[self.device.pk])
        # New interface: the name is the locked suggestion until the pencil opens it.
        locked = self.client.get(popup, {'mode': 'new', 'vlan': self.vlan.pk, 'interface_name': 'mgmt0'})
        self.assertContains(locked, 'value="Vlan110"')
        page = self.client.get(popup, {'mode': 'new', 'vlan': self.vlan.pk, 'name_edit': '1',
                                       'interface_name': 'mgmt0', 'name_from': 'Vlan110'})
        self.assertContains(page, 'value="mgmt0"')
        # The unused 10.1.10.5 is offered, and assigning it changes that object.
        self.assertContains(page, '<option value="10.1.10.5">')
        self.client.post(url, {'popup': '1', 'mode': 'new', 'vlan': self.vlan.pk, 'name_edit': '1',
                               'interface_name': 'mgmt0', 'ip_edit': '1', 'ip_address': '10.1.10.5'})
        self.device.refresh_from_db()
        ip = self.device.primary_ip4
        self.assertEqual((str(ip.address), ip.assigned_object.name, IPAddress.objects.count()),
                         ('10.1.10.5/24', 'mgmt0', 1))

        # Existing interface: the address goes on the picked one, in its own VLAN.
        other = Device.objects.create(name='ap2', site=self.site, device_type=self.ap, role=self.role)
        eth0 = Interface.objects.create(device=other, name='eth0', type='1000base-t', mode='access',
                                        untagged_vlan=self.vlan)
        Interface.objects.create(device=other, name='eth1', type='1000base-t')
        url = reverse('plugins:netbox_nextip:add_ip_device', args=[other.pk])
        self.client.post(url, {'popup': '1', 'mode': 'existing', 'interface': eth0.pk})
        other.refresh_from_db()
        self.assertEqual((other.primary_ip4.assigned_object, str(other.primary_ip4.address)), (eth0, '10.1.10.6/24'))

    @override_settings(LOGIN_REQUIRED=True, EXEMPT_VIEW_PERMISSIONS=['*'])
    def test_address_from_prefix(self):
        """A link network of a VRF with no VLAN: both /30 hosts are usable and no VLAN is set."""
        vrf = VRF.objects.create(name='Transit')
        linknet = Prefix.objects.create(prefix='192.0.2.0/30', vrf=vrf)
        self.client.force_login(self.user)
        popup = reverse('plugins:netbox_nextip:add_ip_popup_device', args=[self.device.pk])
        # A typed address picks the prefix that holds it in the chosen VRF.
        page = self.client.get(popup, {'source': 'prefix', 'vrf': vrf.pk, 'ip_edit': '1', 'ip_address': '192.0.2.2'})
        self.assertRegex(page.content.decode(), rf'value="{linknet.pk}"\s+selected')

        url = reverse('plugins:netbox_nextip:add_ip_device', args=[self.device.pk])
        self.client.post(url, {'popup': '1', 'mode': 'new', 'source': 'prefix', 'vrf': vrf.pk,
                               'prefix': linknet.pk, 'interface_name': 'uplink'})
        self.device.refresh_from_db()
        ip = self.device.primary_ip4
        self.assertEqual((str(ip.address), ip.vrf, ip.assigned_object.name), ('192.0.2.1/30', vrf, 'uplink'))
        self.assertIsNone(ip.assigned_object.untagged_vlan)

    def test_prepare_uninstall(self):
        """Tag assignments and tags only for IP rules go; the rule and other objects stay."""
        rule = self.rule('city', region=self.city)
        only_rules = Tag.objects.create(name='Rules only', slug='rules-only')
        only_rules.object_types.set([ObjectType.objects.get_for_model(IPRule)])
        shared = Tag.objects.create(name='Shared', slug='shared')
        rule.tags.add(only_rules, shared)
        self.device.tags.add(shared)

        call_command('prepare_nextip_uninstall', interactive=False, stdout=StringIO())

        self.assertFalse(Tag.objects.filter(pk=only_rules.pk).exists())
        self.assertEqual(list(rule.tags.all()), [])
        self.assertEqual(list(self.device.tags.all()), [shared])
        self.assertTrue(IPRule.objects.filter(pk=rule.pk).exists())
