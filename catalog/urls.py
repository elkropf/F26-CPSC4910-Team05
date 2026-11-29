from django.urls import path
from django.views.generic import RedirectView
from . import views

app_name = "catalog"
urlpatterns = [
    # Driver functions
    path('driver/', RedirectView.as_view(url="/app/driver/stores", permanent=False), name='driver_catalog'),
    path('driver/addcart/', RedirectView.as_view(url="/app/driver/stores", permanent=False), name='add_to_cart'),
    path('driver/order/', RedirectView.as_view(url="/app/driver/stores", permanent=False), name='driver_cart'),
    path('driver/removeitem/<int:item_id>', RedirectView.as_view(url="/app/driver/stores", permanent=False), name='remove_from_cart'),
    path('driver/orderstatus/', RedirectView.as_view(url="/app/driver/orders", permanent=False), name='order_status'),
    path('driver/placeorder/', RedirectView.as_view(url="/app/driver/stores", permanent=False), name='place_order'),
    path('driver/cancel/<int:order_id>/', RedirectView.as_view(url="/app/driver/orders", permanent=False), name='cancel_order'),
    # Sponsor functions
    path('sponsor/', RedirectView.as_view(url="/app/sponsor/stores", permanent=False), name='sponsor_catalog'),
    path('sponsor/search/', RedirectView.as_view(url="/app/sponsor/stores", permanent=False), name='search_page'),
    path('sponsor/searching/', RedirectView.as_view(url="/app/sponsor/stores", permanent=False), name='search'),
    path('sponsor/addcatalog/', RedirectView.as_view(url="/app/sponsor/stores", permanent=False), name='add_to_catalog'),
    path('sponsor/removecatalog/<int:item_id>/', RedirectView.as_view(url="/app/sponsor/stores", permanent=False), name='remove_from_catalog'),
]