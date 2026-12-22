# IP rules

Every field of an IP rule, and what it does. Rules are edited under
*Plugins → IP Rules* or through `/api/plugins/nextip/rules/`.

## Import and bulk edit

*Import* takes CSV, JSON or YAML. A new rule needs `name`, `object_type`
(`device` or `virtualmachine`), `vlan` (the VLAN ID) and a scope; columns
left out get the defaults below. `vlan_group` tells apart VLANs with the
same ID. With an `id` column, existing rules are updated and columns left
out stay as they are.

```csv
name,object_type,region,device_types,vlan_group,vlan
Access switches,device,north,"access-24,access-48",Management,110
```

*Edit Selected* changes every field except the name, *Applies to*, device
types and clusters. It refuses a change that leaves a rule without a scope.

## Rule

| Field | Meaning |
| --- | --- |
| Name | Unique name. |
| Priority | Rules are tried lowest first. Default 100. |
| Enabled | Disabled rules are ignored. |
| Description | Free text. |

## Applies to

| Field | Meaning |
| --- | --- |
| Applies to | *Devices* or *Virtual machines*. The form only shows the fields that kind of rule uses: clusters for VM rules; device types, location, interface type and management only for device rules. |
| Device types | Device rules: only these types. Empty: any. |
| Clusters | VM rules: only VMs in these clusters. Empty: any. |
| Roles | Only devices or VMs with one of these roles. Empty: any. VM rules only offer roles marked for virtual machines. |

## Scope

Every filled-in field must match. A rule needs at least a region, a VLAN
from a VLAN group that has a scope, or (VM rules) clusters.

| Field | Matches |
| --- | --- |
| Region | Devices at a site in this region or a region below it. |
| Site group | Devices at a site in this group or a group below it. |
| Site | Devices at this site. |
| Location | Devices in this location and its child locations. Device rules only. With a site, it must be a location of that site. |

A VM's site is its own site field.

A rule that loses its scope later (its VLAN's group loses its scope, or the
VLAN leaves the group) matches nothing; the rule page says so. A rule whose
last device type, role or cluster is deleted is disabled, so it doesn't turn
into "any type". A region, site group, site or location a rule names can't be
deleted; edit or delete the rule first.

When several enabled rules match, the lowest priority wins. With equal
priority, the narrowest scope wins: location, then site, then site group,
then region (a deeper region or group before its parent), then a rule with
device types or clusters before one without, then a rule with roles before
one without. Then the name. A rule with none
of these place fields counts with the scope of its VLAN's group.

## Interface

| Field | Meaning |
| --- | --- |
| VLAN | The address comes from this VLAN, and it becomes the interface's untagged VLAN. A device that may not use the VLAN (by the VLAN's site or VLAN group scope) never matches. |
| Interface name | Template. Fields: `{vid}`, `{vlan}` (VLAN name) and `{n}`, with optional padding such as `{n:02}` (at most 64 wide). Default `Vlan{vid}`. |
| Interface type | Devices only. Default *Virtual*. |
| Management only | Devices only. Marks the new interface management-only. |

A device or VM with exactly one interface gets the address on that interface
instead, unless the interface is in another VLAN or is a trunk (mode
*Tagged*, *Tagged (All)* or *Q-in-Q*, with no untagged VLAN or another one);
the name template is not used then. A trunk's native VLAN is never changed.

With `{n}` in the name, `{n}` is the lowest number from 0 that gives a name
the device does not have yet, so every click makes a new interface. Without
it, an interface that already has the name is used when it has no untagged
VLAN or the rule's VLAN, and is not a trunk; one in another VLAN or a trunk
blocks the rule (the popup says so).

Examples: `Vlan{vid}` gives `Vlan210` for VLAN 210, `oob{n}` gives `oob0`,
then `oob1`.

## Address

The address comes from the active IPv4 prefixes assigned to the rule's VLAN:

1. Active IP ranges inside those prefixes that are not marked populated. The
   first range with a free address gives it. When every range is full there
   is no address.
2. Without ranges, the prefix itself, leaving out the skipped addresses.

| Field | Meaning |
| --- | --- |
| Order | *Ascending, after the last used address* (default) or *Descending, before the first used address*. |
| Reuse free addresses | Also use available addresses between used addresses. Then upwards takes the lowest free address and downwards the highest. |
| Skip at start / Skip at end | More addresses at the start and end of a prefix that are never handed out. Not used for IP ranges. |

The network address, the gateway (the address after it) and the broadcast
address of a prefix are never handed out, whatever the rule says. A /30 is
a link network: only its network and broadcast address are kept out, so both
hosts can be used. /31 and /32 prefixes are used in full.

## New IP address

| Field | Meaning |
| --- | --- |
| IP status | Status of the new address. Default *Active*. |
| IP role | Role of the new address. Default none. |
| DNS name | Template. Fields: `{device}`, `{interface}`, `{vid}`, `{vlan}`, `{site}` (slug). Each part is made a DNS label (`Gi1/0/1` becomes `gi1-0-1`); a device named as an FQDN keeps its dots; empty labels are dropped. Text between the fields: letters, digits, `.`, `-` and `_`. Empty: no DNS name. |
| Set as primary | The new address becomes the device's or VM's primary IPv4. Default on. |

The address gets the VRF of its prefix and the tenant of its range (or
prefix).

## When the button shows

*Add IP Address* sits next to *Add Components* on a device or VM page while
the device has no primary IPv4, for users who may add IP addresses and
interfaces and change the device. It opens the Add IP popup. With *Set as primary* off, the button stays and offers the next address after each click.

## The Add IP popup

When a rule matches, the popup starts at what the rule says; left as it is,
*Add IP* does that. Every list only holds what the user may view. It has
three steps, and a line next to the *Add IP* button says what will be added
where.

**1 · Interface**, two pills:

- **Existing interface**: pick one of the device's interfaces. Only enabled
  interfaces that are not LAG members or trunks are listed; with none, the
  pill is off. An interface already in a VLAN only offers that VLAN.
- **New interface**: the name is suggested from the VLAN by the rule's
  interface name template (`Vlan{vid}` by default), greyed out, and
  follows the VLAN. The pencil next to it opens it for a name of your own. A name the device already has is refused; pick that
  interface under *Existing interface*.

The pill starts at *Existing* when the device has exactly one such
interface, otherwise at *New*.

**2 · Address source**, two pills:

- **VLAN** (the default): the lists below.
- **Prefix / VRF**: pick the **VRF** (empty is Global) and then the
  **Prefix**, for an address that has no VLAN, such as a link network, or
  one that is tied to a VRF. Only active IPv4 prefixes the device may use
  are listed: those without a scope, or scoped to its location (or one
  above it), site, site group or region. The address follows the default
  settings below. The interface's VLAN is left as it is, a new interface
  gets none, and there is no name suggestion: type the name. A typed
  address with no prefix picked picks the smallest listed prefix that
  holds it.

Then:

1. **Role** and **Site**, only when a VM has none. They are saved on the VM.
2. **Location** (devices with a location): the device's own location and
   the ones above it; starts at its own. Choosing a higher one, or none,
   offers fewer VLANs. It is a filter only and is not saved.
3. **VLAN group**: the groups of the VLANs offered.
4. **VLAN**: the VLANs the device or VM may use at that site and location,
   in that group.

The VLAN starts at the matching rule's, also when the picked site of a VM
makes a rule match, or at the VLAN of the picked existing interface.
Otherwise you pick it.
The VLAN group is picked when it is the only
one offered, or the only one at the narrowest place that has any: the
location (deepest first), then the site, site group and region (deepest
first). With two or more groups there, you pick.

5. **IP address**: holds the next free address, greyed out, and follows
   your choices. The pencil next to it opens it for an address of your own;
   the lock puts the suggestion back. A typed
   address with no VLAN picked sets the VLAN and VLAN group from the
   smallest active prefix that holds it; change the address and they follow
   again, pick a VLAN by hand and it stays. The address must be in an
   active prefix of the VLAN (not in a smaller prefix of another VLAN), have
   no IP address object, not be in a populated range, and not be the
   prefix's network, gateway or broadcast address. It is checked again when
   you add it; if it was taken in the meantime, nothing is added.

   The list next to the field offers up to 100 of the addresses that exist in the VLAN
   (or prefix) but are not in use: status *Active* or *Reserved*, on no interface, and not the NAT
   outside address of another one (never a network, gateway or broadcast
   address, nor one in a populated range). Picking one assigns that address
   to the interface instead of creating a new one; it keeps its VRF,
   tenant, role and DNS name and gets the rule's status.

A VLAN other than the matching rule's uses the default settings below
instead of the rule's.

Every change reloads the popup, and its bottom part shows what *Add IP* will
do: the VLAN, the address, the prefix or range it comes from and the
interface. If a rule matches once site and role are set, that rule is used.
Otherwise every rule field is at its default: after the last used address,
on the only interface or a new `Vlan{vid}` interface, active, made primary.
