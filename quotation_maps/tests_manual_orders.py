from datetime import date
from decimal import Decimal
from uuid import uuid4
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import TestCase, SimpleTestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient
from rest_framework.exceptions import ValidationError
from accounts.models import GroupPermission, Permission, UserGroup
from budgeting.models import BudgetSheet
from commercial.models import Party, Proposal
from material_requisitions.models import MaterialRequisition, MaterialRequisitionRevision
from .models import PurchaseOrder, QuotationMap, Supplier, LaborContract, PurchaseOrderDocument
from .manual_orders import amounts


class ManualAmountTests(SimpleTestCase):
    def test_rounds_each_line_and_uses_icms_only_as_information(self):
        line = dict(quantity=Decimal('3'), unit_price=Decimal('1.005'), period=None)
        terms = dict(freight=Decimal('1.00'), other=Decimal('0.50'), ipi=Decimal('0.10'), discount=Decimal('0.02'), icms=Decimal('0.50'))
        rows, total = amounts([line], terms)
        self.assertEqual(rows[0]['total'], '3.02')
        self.assertEqual(total, Decimal('4.60'))
        with self.assertRaises(ValidationError):
            amounts([line], {**terms, 'discount': Decimal('99')})


@override_settings(OC_LEGACY_LAST_BY_PC={'PC21071': 9, 'PC25017': 0})
class ManualOrderIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_superuser(username='oc-test-admin', email='oc-test@example.invalid', password='test-only', name='Comprador')
        party = Party.objects.create(person_type='COMPANY', party_type='CLIENT', legal_name='Cliente teste')
        cls.proposal = Proposal.objects.create(origin='LEGACY',code='PC21071',party=party,entry_date=date(2021,1,1),work_name='Obra teste')
        cls.other_pc = Proposal.objects.create(origin='LEGACY',code='PC25017',party=party,entry_date=date(2025,1,1),work_name='Outra obra')
        cls.supplier = Supplier.objects.create(source_key='manual-oc-test',name='Fornecedor')
        cls.provider = Supplier.objects.create(source_key='manual-provider-test',name='Prestador diferente',contact='Prestador')
        cls.contract = LaborContract.objects.create(proposal=cls.proposal,supplier=cls.provider,number='21071-Prestador',service='Serviço',initial_amount=1000)
        cls.other_contract = LaborContract.objects.create(proposal=cls.other_pc,supplier=cls.provider,number='25017-Prestador',service='Serviço',initial_amount=1000)
        sheet = BudgetSheet.objects.create(proposal=cls.proposal)
        rm = MaterialRequisition.objects.create(proposal=cls.proposal,sequence=1,number='RM21071-001',requester=cls.user,creation_key=uuid4(),creation_hash='test')
        revision = MaterialRequisitionRevision.objects.create(requisition=rm,owner=cls.user,budget_sheet=sheet,status=1)
        rm.current_revision = rm.approved_revision = revision
        rm.save(update_fields=['current_revision','approved_revision'])
        cls.quotation = QuotationMap.objects.create(requisition=rm,approved_revision=revision,code='MC21071-001',status='FINAL',buyer=cls.user,
            items=[dict(id=1,description='Item',unit='UN',quantity='1.000000',period=None,period_unit='',stage='',notes='')],
            quotes=[dict(supplier=dict(id=cls.supplier.pk,name=cls.supplier.name),offers=[dict(item_id=1,selected=True,unit_price='10.000000',brand='',notes='')],freight='0.00',discount='0.00',payment='',delivery='',notes='')])

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.url = reverse('quotation-purchase-order-list')

    def payload(self, **extra):
        return dict(proposal=self.proposal.pk,supplier=self.supplier.pk,labor_contract=self.contract.pk,
                    lines=[dict(description='Item',unit='UN',quantity='3',unit_price='1.005')], **extra)

    def test_map_then_manual_then_manual_on_other_pc(self):
        url = reverse('quotation-map-generate-orders',args=[self.quotation.pk])
        result = self.client.post(url,{'version':self.quotation.version},format='json')
        self.assertEqual(result.status_code,200,result.data)
        mapped = PurchaseOrder.objects.get(quotation_map=self.quotation)
        self.assertEqual(mapped.code,'OC21071010')
        self.assertEqual(mapped.proposal_id,self.proposal.pk)
        result = self.client.post(self.url,self.payload(),format='json')
        self.assertEqual(result.status_code,201,result.data)
        self.assertEqual(result.data['code'],'OC21071011')
        order = PurchaseOrder.objects.get(pk=result.data['id'])
        self.assertIsNone(order.quotation_map_id)
        self.assertEqual(order.labor_contract_id,self.contract.pk)
        self.assertEqual(order.issuer_id,self.user.pk)
        self.assertEqual(order.total,Decimal('3.02'))
        self.assertTrue(bytes(PurchaseOrderDocument.objects.get(order=order).content).startswith(b'%PDF-'))
        result = self.client.get(self.url,{'origin':'MANUAL','pc':'PC21071'})
        self.assertEqual(result.data['count'],1)
        other = self.payload();other.update(proposal=self.other_pc.pk,labor_contract=None)
        result = self.client.post(self.url,other,format='json')
        self.assertEqual(result.status_code,201,result.data)
        self.assertEqual(result.data['code'],'OC25017001')

    def test_manual_item_tax_persists_and_prevents_double_count(self):
        payload = self.payload(freight='20', discount='10', other='3.50')
        payload['lines'] = [dict(description='Item', unit='UN', quantity='2', unit_price='100', period=3,
                                 period_unit='MES', icms_rate='18', ipi_rate='5')]
        result = self.client.post(self.url, payload, format='json')
        self.assertEqual(result.status_code, 201, result.data)
        order = PurchaseOrder.objects.get(pk=result.data['id'])
        self.assertEqual(order.total, Decimal('643.50'))
        self.assertEqual(order.lines[0]['ipi_value'], '30.00')
        self.assertEqual(order.terms['icms'], '108.00')
        self.assertEqual(order.terms['calculation_version'], 'ITEM_TAX_V1')
        payload['ipi'] = '30'
        self.assertEqual(self.client.post(self.url, payload, format='json').status_code, 400)

    def test_map_item_tax_in_generated_order(self):
        quote = self.quotation.quotes[0]
        quote['offers'][0].update(ipi_rate='5', icms_rate='18')
        quote['other'] = '1.00'
        self.quotation.save(update_fields=['quotes'])
        url = reverse('quotation-map-generate-orders', args=[self.quotation.pk])
        result = self.client.post(url, {'version': self.quotation.version}, format='json')
        self.assertEqual(result.status_code, 200, result.data)
        order = PurchaseOrder.objects.get(quotation_map=self.quotation)
        self.assertEqual(order.total, Decimal('11.50'))
        self.assertEqual(order.terms['icms'], '1.80')
        self.assertEqual(order.lines[0]['ipi_value'], '0.50')

    def test_manual_before_map(self):
        self.assertEqual(self.client.post(self.url,self.payload(),format='json').data['code'],'OC21071010')
        result = self.client.post(reverse('quotation-map-generate-orders',args=[self.quotation.pk]),{'version':1},format='json')
        self.assertEqual(result.status_code,200,result.data)
        self.assertEqual(PurchaseOrder.objects.get(quotation_map=self.quotation).code,'OC21071011')

    def test_contract_of_other_pc_rejected(self):
        data=self.payload();data['labor_contract']=self.other_contract.pk
        self.assertEqual(self.client.post(self.url,data,format='json').status_code,400)
        self.assertFalse(PurchaseOrder.objects.exists())

    def test_bridge_failure_blocks_creation(self):
        with patch('quotation_maps.order_numbering.legacy_last_sequence',side_effect=ValueError('Bridge indisponível')):
            self.assertEqual(self.client.post(self.url,self.payload(),format='json').status_code,409)
        self.assertFalse(PurchaseOrder.objects.exists())

    def test_read_permission_does_not_allow_issue(self):
        group=UserGroup.objects.create(name='Teste leitura OC',user_type='COLABORADOR')
        GroupPermission.objects.create(group=group,permission=Permission.objects.get(code='purchase_order.view'))
        reader=get_user_model().objects.create_user(username='oc-reader',email='oc-reader@example.invalid',password='test-only',name='Leitor',group=group)
        self.client.force_authenticate(reader)
        self.assertEqual(self.client.get(self.url).status_code,200)
        self.assertEqual(self.client.post(self.url,self.payload(),format='json').status_code,403)
