from netbox.api.routers import NetBoxRouter

from . import views

router = NetBoxRouter()
router.register('rules', views.IPRuleViewSet)
router.register('unassigned-addresses', views.UnassignedAddressViewSet, basename='unassigned-address')

urlpatterns = router.urls
