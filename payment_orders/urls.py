from django.urls import path, include
from rest_framework.routers import SimpleRouter
from .views import PaymentOrderViewSet, LegacyOrdersView, CatalogView

router = SimpleRouter()
router.register('', PaymentOrderViewSet, basename='payment-order')
urlpatterns = [path('legacy/', LegacyOrdersView.as_view()),
               path('catalogs/<slug:resource>/', CatalogView.as_view()),
               path('', include(router.urls))]
