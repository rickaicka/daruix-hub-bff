import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from django.core.management import call_command
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from accounts.models import User, UserGroup
from commercial.models import Party, Proposal
from ..models import Payer, PaymentOrder, PaymentOrderEvent, Beneficiary, BankAccount, CostCenter


@override_settings(PAYMENT_ORDER_ADMIN_PCS=['AD00001', 'PC25018'], ALLOWED_HOSTS=['testserver'])
class PaymentOrdersTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.users = {}
        for index, role in enumerate(('ADMINISTRADOR','DIRETORIA','CONTROLADORIA','RH','ADMINISTRATIVO','FINANCEIRO','COMPRAS')):
            group = UserGroup.objects.create(name=role, user_type='COLABORADOR')
            cls.users[role] = User.objects.create_user(username=f'op{index}',email=f'op{index}@example.invalid',name=role,group=group,password='test-only-123')
        cls.root=User.objects.create_superuser(username='oproot',email='oproot@example.invalid',name='Root',password='test-only-123')
        party=Party.objects.create(person_type='COMPANY',legal_name='Empresa teste')
        for code in ('PC25017','PC25018'):
            Proposal.objects.create(origin='LEGACY',code=code,party=party,entry_date='2026-01-01',work_name='Obra teste')
        cls.payer=Payer.objects.create(name='Pagador teste')
        cls.base='/api/payment-orders/'

    def client_for(self, role):
        client=APIClient()
        client.force_authenticate(self.root if role=='ROOT' else self.users[role])
        return client

    def payload(self, pc='PC25017'):
        return {'pc':pc,'payer':self.payer.pk,'amount':'123.45','due_date':'2026-12-20','description':'Serviço teste'}

    def create(self, role='RH', pc='PC25017'):
        response=self.client_for(role).post(self.base,self.payload(pc),format='json')
        self.assertEqual(response.status_code,201,response.data)
        return response.data['id']

    def test_create_and_force_kind(self):
        for role in ('DIRETORIA','CONTROLADORIA','RH'):
            result=self.client_for(role).post(self.base,{**self.payload(),'kind':'RH' if role!='RH' else 'COMUM','status':'APPROVED'},format='json')
            self.assertEqual(result.status_code,201,result.data)
            self.assertEqual(result.data['kind'],'RH' if role=='RH' else 'COMUM')
            self.assertEqual(result.data['status'],'PENDING')
        for role in ('ADMINISTRADOR','ADMINISTRATIVO','FINANCEIRO','COMPRAS','ROOT'):
            self.assertEqual(self.client_for(role).post(self.base,self.payload(),format='json').status_code,403)

    def test_visibility_and_administrative_pc(self):
        hr=self.create(); admin_pc=self.create('DIRETORIA','AD00001'); special=self.create('CONTROLADORIA','PC25018')
        for role in ('ADMINISTRADOR','DIRETORIA','CONTROLADORIA','RH'):
            self.assertEqual(self.client_for(role).get(f'{self.base}{hr}/').status_code,200)
        for role in ('ADMINISTRATIVO','COMPRAS','FINANCEIRO','ROOT'):
            self.assertEqual(self.client_for(role).get(self.base).status_code,403)
        for pk in (admin_pc,special):
            self.assertEqual(self.client_for('RH').get(f'{self.base}{pk}/').status_code,404)
        self.assertEqual(self.client_for('RH').post(self.base,self.payload('AD00001'),format='json').status_code,400)
        self.assertEqual(self.client_for('RH').get(self.base).data['count'],1)

    def test_edit_approval_and_delete(self):
        pk=self.create('RH'); url=f'{self.base}{pk}/'
        hr=self.client_for('RH'); board=self.client_for('DIRETORIA'); admin=self.client_for('ADMINISTRADOR'); control=self.client_for('CONTROLADORIA')
        self.assertEqual(hr.patch(url,{'description':'alterado'},format='json').status_code,200)
        self.assertEqual(control.patch(url,{'amount':'100.00'},format='json').status_code,403)
        self.assertEqual(admin.patch(url,{'amount':'100.00'},format='json').status_code,403)
        self.assertEqual(hr.post(url+'approve/',{},format='json').status_code,403)
        self.assertEqual(admin.post(url+'approve/',{},format='json').status_code,200)
        self.assertEqual(hr.patch(url,{'amount':'100.00'},format='json').status_code,403)
        self.assertEqual(admin.post(url+'reject/',{'reason':'Teste'},format='json').status_code,200)
        self.assertEqual(hr.patch(url,{'amount':'100.00'},format='json').status_code,403)
        self.assertEqual(board.patch(url,{'amount':'100.00'},format='json').status_code,200)
        self.assertEqual(board.delete(url).status_code,403)
        self.assertEqual(admin.delete(url).status_code,204)
        self.assertFalse(PaymentOrder.objects.filter(pk=pk).exists())
        self.assertTrue(PaymentOrderEvent.objects.filter(order_id=pk,action='DELETED').exists())

    def test_legacy_filters_and_readonly(self):
        with patch('payment_orders.views.LegacyBridgeClient') as bridge:
            bridge.return_value.list_payment_orders.return_value={'items':[
                {'CODCONTA':1,'TIPO':'D','pc':'PC25017','lancamentoTipo':'RH','pixChave':'NEVER_EXPOSE'},
                {'CODCONTA':2,'TIPO':'D','pc':'AD00001','lancamentoTipo':'comum'},
                {'CODCONTA':3,'TIPO':'D','pc':'PC25017','lancamentoTipo':'unknown'}], 'next_after_id':4}
            hr=self.client_for('RH'); resp=hr.get(self.base+'legacy/')
            self.assertEqual(resp.status_code,200,resp.data)
            self.assertEqual([r['CODCONTA'] for r in resp.data['items']],[1])
            self.assertNotIn('pixChave',resp.data['items'][0])
            self.assertEqual(resp.data['next_after_id'],4)
            self.assertEqual(len(self.client_for('ADMINISTRADOR').get(self.base+'legacy/').data['items']),3)
            self.assertEqual(self.client_for('COMPRAS').get(self.base+'legacy/').status_code,403)
            self.assertEqual(hr.post(self.base+'legacy/',{},format='json').status_code,405)
        self.assertFalse(PaymentOrder.objects.exists())

    def test_catalog_import_simulation_and_idempotence(self):
        data={'beneficiaries':[{'legacy_id':10,'name':'Teste'}], 'cost_centers':[{'legacy_id':10,'name':'Adm','category':'ADMINISTRATIVE'},{'legacy_id':10,'name':'Obra','category':'WORK'}], 'bank_accounts':[{'legacy_id':20,'beneficiary_legacy_id':10,'name':'Conta teste'}]}
        with TemporaryDirectory() as d:
            file=Path(d)/'catalogs.json'; file.write_text(json.dumps(data),encoding='utf-8')
            call_command('import_payment_catalogs',str(file))
            self.assertFalse(Beneficiary.objects.exists())
            call_command('import_payment_catalogs',str(file),apply=True)
            call_command('import_payment_catalogs',str(file),apply=True)
        self.assertEqual(Beneficiary.objects.count(),1)
        self.assertEqual(CostCenter.objects.count(),2)
        self.assertEqual(BankAccount.objects.count(),1)
