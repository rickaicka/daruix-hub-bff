from django.urls import path, include
from rest_framework.routers import SimpleRouter
from .views import PaymentOrderViewSet, LegacyOrdersView, CatalogView
from .legacy_reconciliation import LegacyReconciliationView
from .legacy_responsibility import LegacyOCResponsibilityView
from .legacy_balance import LegacyInvoiceBalanceView
from .consolidation_views import ConsolidatedOrdersView
from .central_ledger_views import CentralOrdersView, CentralOrderDetailView
from .central_ledger_create_view import CentralOrderCreateView
from .central_workflow_views import CentralWorkflowView, CentralDecisionView, CentralSettlementView
from .central_proof_views import CentralProofListView, CentralProofDownloadView, CentralProofVoidView
from .payment_configuration import PayerSuggestionView, PayerDefaultsView, OCResponsibilityView

router = SimpleRouter()
router.register('', PaymentOrderViewSet, basename='payment-order')
urlpatterns = [path('central/', CentralOrdersView.as_view()),
               path('central/create/', CentralOrderCreateView.as_view()),
               path('central/<int:codconta>/', CentralOrderDetailView.as_view()),
               path('central/<int:codconta>/workflow/', CentralWorkflowView.as_view()),
               path('central/<int:codconta>/approve/', CentralDecisionView.as_view(approve=True)),
               path('central/<int:codconta>/reject/', CentralDecisionView.as_view()),
               path('central/<int:codconta>/settle/', CentralSettlementView.as_view()),
               path('central/<int:codconta>/attachments/', CentralProofListView.as_view()),
               path('central/<int:codconta>/attachments/<int:attachment_id>/void/', CentralProofVoidView.as_view()),
               path('central/<int:codconta>/attachments/<int:attachment_id>/', CentralProofDownloadView.as_view()),
               path('consolidated/', ConsolidatedOrdersView.as_view()),
               path('legacy-reconciliation/', LegacyReconciliationView.as_view()),
               path('legacy-oc-responsibility/', LegacyOCResponsibilityView.as_view()),
               path('legacy-invoice-balance/', LegacyInvoiceBalanceView.as_view()),
               path('payer-suggestion/', PayerSuggestionView.as_view()),
               path('payer-defaults/', PayerDefaultsView.as_view()),
               path('oc-responsibility/<int:oc_id>/', OCResponsibilityView.as_view()),
               path('legacy/', LegacyOrdersView.as_view()),
               path('catalogs/<slug:resource>/', CatalogView.as_view()),
               path('', include(router.urls))]
