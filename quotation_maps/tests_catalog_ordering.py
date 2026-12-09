from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIRequestFactory
from rest_framework.request import Request
from budgeting.models import Supply, ServiceComposition, ServiceCompositionVersion
from .catalog_ordering import catalog_sort_key
from .views import PurchaseOrderDeliveryView


class CatalogOrderingTests(SimpleTestCase):
    def test_global_order_case_accents_and_identity(self):
        entries = [('Zinco', 'supply', 1), ('Água', 'composition', 1),
                   ('brita', 'supply', 2), ('Aço', 'supply', 3),
                   ('Cimento', 'supply', 5), ('Cimento', 'composition', 5)]
        self.assertEqual(sorted(entries, key=catalog_sort_key), [entries[3], entries[1], entries[2], entries[5], entries[4], entries[0]])


class CatalogPaginationTests(TestCase):
    def test_combined_pages_and_active_filters(self):
        Supply.objects.create(description='Zinco teste', unit='KG')
        Supply.objects.create(description='Água teste', unit='L')
        Supply.objects.create(description='Aço teste', unit='KG')
        Supply.objects.create(description='Abacate teste', is_active=False)
        comp = ServiceComposition.objects.create(name='Brita teste')
        ServiceCompositionVersion.objects.create(composition=comp, number=1, unit='UN')
        ServiceCompositionVersion.objects.create(composition=comp, number=2, unit='M3')
        ServiceComposition.objects.create(name='Alvenaria teste')  # Sem versão.
        factory = APIRequestFactory()
        results = []
        for page in (1, 2):
            request = Request(factory.get('/options/', {'kind': 'catalog', 'search': 'teste', 'page': page, 'page_size': 2}))
            view = PurchaseOrderDeliveryView()
            view.request = request
            response = view.order_options(request)
            self.assertEqual(response.data['count'], 4)
            results.extend(response.data['results'])
        self.assertEqual([r['name'] for r in results], ['Aço teste', 'Água teste', 'Brita teste', 'Zinco teste'])
        self.assertEqual(results[2]['kind'], 'composition')
        self.assertEqual(results[2]['unit'], 'M3')
