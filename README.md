# netbox-nextip

A NetBox plugin that gives a device or virtual machine its management IP
address in one step. Without it, you look up the right VLAN, find a free
address, create an interface, create the address and set it as the primary
IP by hand. With it, you press *Add IP address* and confirm. It is for teams
that add many similar devices and want every one of them numbered by the same
rules.

![The Add IP popup on a device page](docs/add-ip-popup.png)

## What it does

"Device" below means a device or a virtual machine.

- **One popup:** creates the interface, puts it in the VLAN, adds the next
  free address and makes it the primary IP.
- **IP rules:** decide by device type, role and place which VLAN the address
  comes from and what the interface is called.
- **Works without rules:** pick the VLAN, or a prefix of any VRF, yourself.
- **Your own choice:** use an existing interface, type an address, or take
  one that exists in NetBox but is not in use.
- **While creating:** NetBox's *Add device* and *Add virtual machine* forms
  get an *IP Address* section that does the same.
- **Safe addresses:** network, gateway and broadcast addresses and DHCP pools
  (populated ranges) are never handed out, and two people never get the same
  address.
- **Traceable:** the change log says which rule or choice an address came
  from.

IPv4 only. "Free" means that NetBox has no IP address object for it; the
plugin does not ping anything.

## Requirements

- NetBox 4.7 or later (tested on 4.7.0 and 4.7.7). On an older NetBox the
  plugin is skipped with a warning and NetBox starts without it.
- No other plugins.

## Installation

In NetBox's Python environment:

```bash
pip install git+https://github.com/mattivaisanen/netbox-nextip.git@v0.4.0
```

Add it to `configuration.py`:

```python
PLUGINS = [
    'netbox_nextip',
]
```

Create its tables and restart NetBox:

```bash
python manage.py migrate netbox_nextip
```

There are no `PLUGINS_CONFIG` settings; everything is set per rule.

## Getting started

Open **Plugins → IP Rules** and add a rule: what it applies to, where (a
region, for example) and the VLAN. Devices it matches then start with that
VLAN in the popup. The narrowest matching rule wins at equal priority.

Users need NetBox's permissions to add IP addresses and interfaces and to
change the device.

## REST API

- `/api/plugins/nextip/rules/`: the IP rules.
- `/api/plugins/nextip/unassigned-addresses/?vlan_id=<id>`: the addresses of
  a VLAN that exist but are not in use (read only).

## With netbox-change-approval

When
[netbox-change-approval](https://github.com/mattivaisanen/netbox-change-approval)
is also enabled, one *Add IP* is one change request: the interface, the
address and the primary IP are approved together.

## Upgrading

```bash
pip install --upgrade git+https://github.com/mattivaisanen/netbox-nextip.git@v0.4.0
python manage.py migrate netbox_nextip
```

Then restart NetBox. Upgrading from 0.2 removes the old rules and settings;
see the [changelog](CHANGELOG.md).

## Uninstalling

```bash
python manage.py prepare_nextip_uninstall
python manage.py migrate netbox_nextip zero
```

The first command removes what NetBox stores about IP rules, such as change
log entries and tags; `--dry-run` shows it first. The second drops the
plugin's tables. Then take `netbox_nextip` out of `PLUGINS`, restart NetBox
and run `pip uninstall netbox-nextip`. Interfaces and addresses made by *Add
IP* stay.

## Documentation

- [IP rules and the popup](docs/rules.md): every field, and how the address
  is picked.
- [Developer guide](DEVELOPER.md)
- [Changelog](CHANGELOG.md)

## License

Apache License 2.0. See [LICENSE](LICENSE).
