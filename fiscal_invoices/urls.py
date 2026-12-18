from django.urls import include, path
from rest_framework.routers import SimpleRouter
from .views import LegacyFiscalInvoicesView
from .crud_views import FiscalInvoiceViewSet
from .extensions_views import HistoricalFiscalInvoicesView, FiscalTaxRatesView
from .search_views import FiscalSearchView

router = SimpleRouter()
router.register('', FiscalInvoiceViewSet, basename='fiscal-invoice')

urlpatterns = [
    path('legacy/', LegacyFiscalInvoicesView.as_view(), name='legacy-fiscal-invoices'),
    path('historical/', HistoricalFiscalInvoicesView.as_view(), name='fiscal-historical'),
    path('tax-rates/', FiscalTaxRatesView.as_view(), name='fiscal-tax-rates'),
    path('search/', FiscalSearchView.as_view(), name='fiscal-search'),
    path('', include(router.urls)),
]
