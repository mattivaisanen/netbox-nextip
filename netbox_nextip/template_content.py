from netbox.plugins import PluginTemplateExtension

from .assign import permissions_for, urls_for


class DeviceNextIP(PluginTemplateExtension):
    """
    "Add IP address" in the button bar of a device or VM without a primary
    IPv4, for users who may add addresses. It opens the Add IP popup
    (views.AddIPPopupView), which shows what the matching rule would do and
    lets the user choose the interface, VLAN and address.
    """
    models = ('dcim.device', 'virtualization.virtualmachine')

    def buttons(self):
        obj = self.context['object']
        if obj.primary_ip4_id or not self.context['request'].user.has_perms(permissions_for(obj)):
            return ''
        _add_url, popup_url = urls_for(obj)
        return self.render('netbox_nextip/inc/add_ip_button.html', extra_context={'popup_url': popup_url})


template_extensions = [DeviceNextIP]
