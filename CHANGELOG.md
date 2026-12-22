# Changelog

## 0.4.0 (2026-12-22)

New:

- `manage.py prepare_nextip_uninstall` removes NetBox's rows about IP
  rules (change log, tags, bookmarks, ...) before the plugin is taken out.
  See "Uninstalling" in the README.
- IP Rules can be limited to device roles (*Roles*, for device and VM
  rules). Empty means any role. A rule with roles wins over one without at
  equal priority and scope. A rule whose last role is deleted is disabled.
  Run `manage.py migrate netbox_nextip`.
- The Add IP popup has *New interface* / *Existing interface* pills at the
  top. *Existing* lists the device's interfaces that can take an address;
  one already in a VLAN only offers that VLAN. *New* suggests the name from
  the rule's template (`Vlan{vid}` by default) and lets you edit it.
- The popup's IP address field holds the next free address, marked
  *Suggested* and locked (as is a suggested interface name); the pencil
  next to it opens it for another one, the lock puts the suggestion back.
  A list next to it offers the addresses that exist in the VLAN but are not
  in use (active or reserved, on no interface, not a NAT outside address).
  Add IP assigns that address instead of creating a new one, and gives it
  the rule's status.
- The popup can take the address from a prefix instead of a VLAN (*Prefix /
  VRF*: VRF, then prefix), for link networks and VRF prefixes with no
  VLAN. The interface's VLAN is then left alone.
- NetBox's *Add device* and *Add virtual machine* forms have an *IP
  Address* section that adds the address as soon as the object is created,
  with the same rules and checks as Add IP. The VLAN comes first (empty: no
  address) and fills in the new interface's name and the next free address,
  both editable.
  Interface: new or, for devices, one from the device type's interface
  templates. Address: next free, typed, or an existing unused one
  (`/api/plugins/nextip/unassigned-addresses/`). When the address can't be
  added, nothing is created.
- IP rules can be imported (CSV, JSON or YAML), edited in bulk and renamed
  in bulk. The *Import* and *Edit Selected* buttons on the rule list did
  nothing before.
- The rule list can be filtered by device type, cluster, site group and
  location.

Changed:

- The *Add IP Address* button is outlined gray, like the buttons other plugins
  add to NetBox's pages, and button texts and headings use NetBox's
  capitalization.
- Python 3.12 or later is required, as in NetBox 4.7.
- Filtering rules by region, site group or location also finds rules for
  the ones below it, as in NetBox's own lists.
- The create forms and the popup only suggest names and addresses from
  VLANs and prefixes the user may view.
- The popup lists at most 100 unused addresses; any other can be typed.
- Finding the rule of a device takes the same time with many rules as with
  one.
- The Add IP popup is laid out in three steps (interface, address source,
  address), with pills of equal width and a one-line summary next to the
  button instead of the preview table.
- The popup marks the fields Add IP needs with NetBox's asterisk instead of
  a red *Required* as soon as it opens. *Add IP* stays disabled until they
  are filled in.
- The *Next IP* card on device and VM pages is gone. *Add IP Address* in
  the button bar now opens the popup, which shows what the rule would do,
  and shows while the device has no primary IPv4.
- In a /30 both hosts can be handed out; only network and broadcast are
  kept out (before: the first host too, as a gateway).
- The rule form shows the needed settings first. More conditions and options
  are behind headings that open on click; a heading opens by itself when
  something in it is set. Tags can now be set on the form.
- An empty list of IP rules says what a rule is for.
- All texts are reviewed and use clear, standard English. *Fill gaps* is now
  *Reuse free addresses*, *Skip first* and *Skip last* are *Skip at start* and
  *Skip at end*, and *Address from* is *Address source*. Stored values,
  settings and API fields keep their names; column headings in exports and
  label texts in the API follow the new texts.

Fixed:

- Add IP checks object permissions on the device or VM, the interface and
  a reused address the same way as NetBox's own edit forms. Users with
  limited permissions may see "permission denied" where Add IP worked
  before.
- Adding an address from the create form while someone else uses Add IP can
  no longer give both the same address.
- The create form no longer says an address was added when NetBox refused
  the new device or VM.
- Odd values in a link to the create form or the popup no longer give a
  server error.
- When another plugin has already replaced the device form's page, the *IP
  Address* section is left out with a warning in the log.
- netbox-change-approval is only used when it is in `PLUGINS`, not merely
  installed.
- The *IP Rules* menu entry and its *Add* button are translated.

## 0.3.0 (2026-11-01)

The plugin is rebuilt around IP rules. Rules and settings of earlier
releases are removed: `manage.py migrate netbox_nextip` drops the old rule
table, and the `PLUGINS_CONFIG` settings are no longer read.

New:

- *IP Rules* (under Plugins): for devices of some device types, or VMs of
  some clusters, in a region, site group, site or location, which VLAN the
  address comes from, the name of the new interface, and how the address is
  picked. The narrowest matching rule wins at equal priority.
- *Add IP* on device and VM pages with no primary IPv4: uses the device's
  only interface, or creates the interface named by the rule (template with `{vid}`, `{vlan}`, `{n}`), puts
  it in the rule's VLAN, creates the address and makes it the primary IP.
- When no rule matches, *Add IP…* opens a popup: site and role (when a VM
  has none), location, VLAN group and VLAN, each narrowing the next, with a
  preview of the address and interface before you confirm. Location starts
  at the device's own. The VLAN group is picked when one group is the
  narrowest fit (location, then site, site group, region); the VLAN is only
  picked when the picked site of a VM makes a rule match.
- A *Next IP* card on device and VM pages shows the rule, VLAN, address and
  interface.
- The popup takes an address you type. Typed alone, the VLAN and VLAN group
  follow from the prefix that holds it. It is refused when it is not in a
  prefix of the VLAN, already in use, or the network, gateway or broadcast
  address. *Other IP…* on the card opens the popup also when a rule matches.
- *Add IP address* in the device and VM button bar, next to *Add Components*,
  while no interface has an IP address.
- Change log entries say which rule (or popup choice) an address came from.
- Per rule: count upwards after the last used address or downwards before
  the first one, fill gaps or not, addresses to skip at either end of a
  prefix, status, role and DNS name of the new address, and whether it
  becomes primary.
- The network address, gateway (the address after it) and broadcast address
  of a prefix are never handed out.
- `/api/plugins/nextip/rules/` for the rules.

Fixed (since the first 0.3.0 builds):

- Clicking *Add IP* twice, or two users at once, no longer adds two
  addresses.
- The popup's location only offers the device's own location and the ones
  above it, so it can no longer hand out a VLAN of another location.
- A device's only interface is not used when it is a trunk port, so its
  native VLAN is never changed.
- The popup preview shows the same rule and interface that *Add IP* uses.
- The popup only lists sites, roles, locations, VLAN groups and VLANs the
  user may view; the card hides the VLAN and prefix from users who may not.
- Interface names with padding such as `oob{n:02}` count up instead of
  reusing one name. Templates with very wide padding, positional fields or
  attribute lookups are rejected.
- A rule whose location is not in its site is rejected.
- An address taken at the same moment outside NetBox now shows a message
  instead of an error page.
- The device page works out the next IP once instead of twice.
- A smaller prefix inside the VLAN's prefix (for example one of another
  VLAN) is no longer handed out from the bigger prefix with the wrong mask.
- DNS names with an empty field, such as `{site}` on a VM without a site,
  no longer make Add IP fail: the empty label is dropped. A device name
  with nothing usable for DNS gives no DNS name instead of the bare domain.
- An IP range inside a smaller prefix of another VLAN no longer makes the
  VLAN's prefix look full.
- DNS name templates are checked for text a DNS name can't have (spaces),
  and both templates reject `!r` conversions and fields inside a padding.
- A rule whose last device type or cluster is deleted is disabled instead of
  quietly matching every type or cluster.
- A rule that lost its scope later (its VLAN group lost its scope) matches
  nothing instead of everything, and its page says so.
- A rule scoped only through its VLAN group (for example to one location)
  now wins ties against broader rules.
- Rules saved with a template the newer checks reject show the problem on
  the card instead of making a broken name.
- A disabled interface or a LAG member is never used as the only interface.
- The card's VLAN and prefix rows follow object permissions, not only model
  permissions.
- The popup only offers sites a VM's cluster (or host device) allows.
- The API can set a rule's device types and clusters (a list of IDs);
  before, it answered with a server error.
- The rule form only shows clusters for VM rules, and device types,
  location, interface type and management only for device rules.
- A popup opened from an old page, after the object got a primary IPv4,
  says so and offers nothing to add.
- When making the address primary waits for approval (another plugin holds
  the change), *Add IP* says so instead of reporting plain success.
- With netbox-change-approval, one *Add IP* is one approval request
  (interface, address and primary IP together) instead of three.
- *Add IP* no longer resets the device's or VM's interface count when it
  creates an interface (it also made an approved Add IP fail with a conflict).

Removed:

- The next-IP API for interfaces, the VLAN page panel, IPv6, cabled switch
  port VLANs and all `PLUGINS_CONFIG` settings.

## 0.2.0 (2026-10-26)

Suggestion rules and a one-click Assign on device pages.

## 0.1.0 (2026-10-24)

A *Next free IP* panel on interfaces.
