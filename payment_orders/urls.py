from django.urls import path, include
from rest_framework.routers import SimpleRouter
from .views import PaymentOrderViewSet, LegacyOrdersView, CatalogView
from .legacy_reconciliation import LegacyReconciliationView
from .legacy_responsibility import LegacyOCResponsibilityView
from .legacy_balance import LegacyInvoiceBalanceView
from .consolidation_views import ConsolidatedOrdersView
from .payment_configuration import PayerSuggestionView, PayerDefaultsView, OCResponsibilityView

router = SimpleRouter()
router.register('', PaymentOrderViewSet, basename='payment-order')
urlpatterns = [path('consolidated/', ConsolidatedOrdersView.as_view()),
               path('legacy-reconciliation/', LegacyReconciliationView.as_view()),
               path('legacy-oc-responsibility/', LegacyOCResponsibilityView.as_view()),
               path('legacy-invoice-balance/', LegacyInvoiceBalanceView.as_view()),
               path('payer-suggestion/', PayerSuggestionView.as_view()),
               path('payer-defaults/', PayerDefaultsView.as_view()),
               path('oc-responsibility/<int:oc_id>/', OCResponsibilityView.as_view()),
               path('legacy/', LegacyOrdersView.as_view()),
               path('catalogs/<slug:resource>/', CatalogView.as_view()),
               path('', include(router.urls))]
