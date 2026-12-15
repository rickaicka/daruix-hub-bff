from django.urls import path
from .views import LegacyFiscalInvoicesView

urlpatterns = [
    path('legacy/', LegacyFiscalInvoicesView.as_view(), name='legacy-fiscal-invoices'),
]
