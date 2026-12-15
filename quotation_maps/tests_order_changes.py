from decimal import Decimal
from django.test import TestCase, SimpleTestCase
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient
from accounts.models import UserGroup, GroupPermission, Permission
from commercial.models import Party, Proposal
from .models import PurchaseOrder, PurchaseOrderChange, Supplier, PurchaseOrderDocument
from .order_changes import can_approve
from types import SimpleNamespace
from datetime import date
from unittest.mock import patch


class ApprovalRoleTests(SimpleTestCase):
    def test_only_internal_active_groups(self):
        def user(group, kind='COLABORADOR', active=True):
            return SimpleNamespace(is_authenticated=True,is_active=True,user_type=kind,group_id=1,group=SimpleNamespace(name=group,is_active=active),is_superuser=True)
        self.assertTrue(can_approve(user('ADMINISTRADOR')))
        self.assertTrue(can_approve(user('DIRETORIA')))
        self.assertFalse(can_approve(user('COMPRAS')))
        self.assertFalse(can_approve(user('DIRETORIA','CLIENTE')))
        self.assertFalse(can_approve(user('DIRETORIA',active=False)))


class OrderRevisionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        U=get_user_model()
        def make(name,group):
            g,_=UserGroup.objects.get_or_create(user_type='COLABORADOR',name=group)
            for code in ('purchase_order.view','purchase_order.create'):
                perm,_=Permission.objects.get_or_create(code=code,defaults={'module':'ordens-compra'})
                GroupPermission.objects.get_or_create(group=g,permission=perm)
            return U.objects.create_user(username=name,email=name+'@example.invalid',name=name,password='test-only',group=g,user_type='COLABORADOR')
        cls.buyer=make('buyer','COMPRAS');cls.buyer.approval_limit=Decimal('115.00');cls.buyer.save(update_fields=['approval_limit']);cls.other=make('other','COMPRAS');cls.board=make('board','DIRETORIA');cls.admin=make('admin','ADMINISTRADOR')
        party=Party.objects.create(person_type='COMPANY',party_type='CLIENT',legal_name='Cliente')
        proposal=Proposal.objects.create(origin='LEGACY',code='PC21071',party=party,entry_date=date(2021,1,1),work_name='Obra')
        supplier=Supplier.objects.create(source_key='revision-test',name='Fornecedor')
        cls.order=PurchaseOrder.objects.create(code='OC21071001',origin='MANUAL',proposal=proposal,supplier=supplier,issuer=cls.buyer,supplier_snapshot={'name':'Fornecedor'},lines=[dict(id=1,description='Item',unit='UN',quantity='1',unit_price='100',period=None,period_unit='',total='100.00')],terms={},total=Decimal('100'))
        PurchaseOrderDocument.objects.create(order=cls.order,content=b'%PDF-original')

    def call(self, user, action, body):
        client=APIClient();client.force_authenticate(user)
        return client.post(reverse('quotation-purchase-order-'+action,args=[self.order.pk]),body,format='json')

    def body(self, change_id):
        return dict(change_id=change_id,labor_contract=None,lines=[dict(source_index=0,description='Item',unit='UN',quantity='2',unit_price='100',icms_rate='18',ipi_rate='5')],promised_delivery_at=None,due_date=None,payment='',delivery='',delivery_time='',contact='',phone='',notes='',cno='',warranty='',measurement='',addresses={},freight='10',discount='5',other='0')

    def test_request_approval_then_single_revision(self):
        self.assertEqual(self.order.revision, 0)
        r=self.call(self.buyer,'request-change',{'reason':'Alterar quantidade'});self.assertEqual(r.status_code,200,r.data);cid=r.data['change']['id']
        self.assertEqual(self.call(self.buyer,'request-change',{'reason':'Duplicada'}).status_code,409)
        self.assertEqual(self.call(self.buyer,'apply-change',self.body(cid)).status_code,403)
        self.assertEqual(self.call(self.buyer,'decide-change',{'change_id':cid,'decision':'APPROVE'}).status_code,403)
        r=self.call(self.board,'decide-change',{'change_id':cid,'decision':'APPROVE'});self.assertEqual(r.status_code,200,r.data)
        self.assertEqual(self.call(self.other,'apply-change',self.body(cid)).status_code,403)
        with patch('quotation_maps.order_changes.render',return_value=b'%PDF-revised'):
            r=self.call(self.buyer,'apply-change',self.body(cid))
        self.assertEqual(r.status_code,200,r.data)
        self.order.refresh_from_db();self.assertEqual(self.order.code,'OC21071001');self.assertEqual(self.order.revision,1);self.assertEqual(self.order.total,Decimal('215.00'));self.assertEqual(self.order.terms['icms'],'36.00')
        change=PurchaseOrderChange.objects.get(pk=cid);self.assertEqual(change.base_revision,0);self.assertEqual(change.before['revision'],0);self.assertEqual(change.after['revision'],1);self.assertEqual(change.status,'APPLIED');self.assertEqual(change.before['total'],'100.00');self.assertEqual(change.after['total'],'215.00');self.assertEqual(bytes(change.previous_pdf),b'%PDF-original')
        self.assertEqual(self.call(self.buyer,'apply-change',self.body(cid)).status_code,409)

    def test_legacy_revision_migration_preserves_pending_authorization(self):
        from importlib import import_module
        from django.apps import apps
        from django.db import connection
        from .order_changes import snapshot, ensure_current
        PurchaseOrder.objects.filter(pk=self.order.pk).update(revision=2)
        self.order.refresh_from_db()
        before = snapshot(self.order)
        c = PurchaseOrderChange.objects.create(order=self.order, requester=self.buyer,
            reason='Pendente', base_revision=2, before=before, status='REVIEW',
            proposed=dict(before, revision=3), approval_limit_used=Decimal('115.00'))
        migration = import_module('quotation_maps.migrations.0025_initial_revision_zero')
        migration.renumber(apps, SimpleNamespace(connection=connection))
        self.order.refresh_from_db(); c.refresh_from_db()
        self.assertEqual(self.order.revision, 1)
        self.assertEqual(c.base_revision, 1)
        self.assertEqual(c.before, snapshot(self.order))
        self.assertEqual(c.proposed['revision'], 2)
        self.assertEqual(c.approval_limit_used, Decimal('115.00'))
        ensure_current(self.order, c)
        document = PurchaseOrderDocument.objects.get(order=self.order)
        self.assertTrue(document.legacy_revision_numbering)
        self.assertEqual(bytes(document.content), b'%PDF-original')

    def test_over_limit_notifications_and_approval(self):
        from accounts.models import HubNotification
        self.buyer.approval_limit=Decimal('114.99');self.buyer.save(update_fields=['approval_limit'])
        with self.captureOnCommitCallbacks(execute=True):
            r=self.call(self.buyer,'request-change',{'reason':'Aumentar quantidade'})
        self.assertEqual(r.status_code,200,r.data);cid=r.data['change']['id']
        self.assertTrue(HubNotification.objects.filter(recipient=self.board,event='oc.change.requested',resolved_at__isnull=True).exists())
        with self.captureOnCommitCallbacks(execute=True):
            r=self.call(self.board,'decide-change',{'change_id':cid,'decision':'APPROVE'})
        self.assertEqual(r.status_code,200,r.data)
        self.assertTrue(HubNotification.objects.filter(recipient=self.buyer,event='oc.change.approved',resolved_at__isnull=True).exists())
        with self.captureOnCommitCallbacks(execute=True):
            r=self.call(self.buyer,'apply-change',self.body(cid))
        self.assertEqual(r.status_code,200,r.data);self.assertEqual(r.data['change_status'],'REVIEW')
        self.order.refresh_from_db();self.assertEqual(self.order.total,Decimal('100'));self.assertEqual(self.order.revision,0)
        self.assertEqual(bytes(PurchaseOrderDocument.objects.get(order=self.order).content),b'%PDF-original')
        self.assertTrue(HubNotification.objects.filter(recipient=self.board,event='oc.change.review_requested',resolved_at__isnull=True).exists())
        self.assertTrue(HubNotification.objects.filter(recipient=self.buyer,event='oc.change.review_submitted',resolved_at__isnull=True).exists())
        self.assertEqual(self.call(self.buyer,'decide-change',{'change_id':cid,'decision':'APPROVE','expected_status':'REVIEW'}).status_code,403)
        self.assertEqual(self.call(self.admin,'decide-change',{'change_id':cid,'decision':'APPROVE'}).status_code,409)
        with patch('quotation_maps.order_changes.render',return_value=b'%PDF-revised'), self.captureOnCommitCallbacks(execute=True):
            r=self.call(self.admin,'decide-change',{'change_id':cid,'decision':'APPROVE','expected_status':'REVIEW'})
        self.assertEqual(r.status_code,200,r.data);self.order.refresh_from_db();self.assertEqual(self.order.total,Decimal('215'));self.assertEqual(self.order.revision,1)
        self.assertTrue(HubNotification.objects.filter(recipient=self.buyer,event='oc.change.applied',resolved_at__isnull=True).exists())
        self.assertFalse(HubNotification.objects.filter(event='oc.change.review_requested',resolved_at__isnull=True).exists())
        self.assertEqual(self.call(self.admin,'decide-change',{'change_id':cid,'decision':'APPROVE','expected_status':'REVIEW'}).status_code,409)

    def test_change_summary_uses_requester_limit_and_preserves_submitted_limit(self):
        self.board.approval_limit=Decimal('9999.00');self.board.save(update_fields=['approval_limit'])
        r=self.call(self.buyer,'request-change',{'reason':'Teste de alçada'})
        self.assertEqual(r.status_code,200,r.data)
        cid=r.data['change']['id']
        r=self.call(self.board,'decide-change',{'change_id':cid,'decision':'APPROVE'})
        self.assertEqual(r.status_code,200,r.data)
        self.assertEqual(r.data['change']['requester'],'buyer')
        self.assertEqual(r.data['change']['requester_approval_limit'],'115.00')
        self.assertEqual(r.data['change']['approval_limit_used'],None)
        self.assertEqual(r.data['change']['proposed_total'],None)
        with patch('quotation_maps.order_changes.render',return_value=b'%PDF-revised'):
            r=self.call(self.buyer,'apply-change',self.body(cid))
        self.assertEqual(r.status_code,200,r.data)
        self.buyer.approval_limit=Decimal('999.00');self.buyer.save(update_fields=['approval_limit'])
        client=APIClient();client.force_authenticate(self.board)
        r=client.get(reverse('quotation-purchase-order-detail',args=[self.order.pk]))
        self.assertEqual(r.status_code,200,r.data)
        c=next(c for c in r.data['changes'] if c['id']==cid)
        self.assertEqual(c['approval_limit_used'],'115.00')
        self.assertIsNone(c['requester_approval_limit'])
        self.assertEqual(c['revision_delta'],'115.00')
        self.assertEqual(c['proposed_total'],'215.00')

    def test_rejection_and_delivered(self):
        r=self.call(self.buyer,'request-change',{'reason':'Teste'});cid=r.data['change']['id']
        self.assertEqual(self.call(self.admin,'decide-change',{'change_id':cid,'decision':'REJECT','note':'Não autorizado'}).status_code,200)
        self.assertEqual(self.call(self.buyer,'apply-change',self.body(cid)).status_code,409)
        PurchaseOrder.objects.filter(pk=self.order.pk).update(delivered_at=date.today())
        self.assertEqual(self.call(self.buyer,'request-change',{'reason':'Teste'}).status_code,409)


class LimitMathTests(SimpleTestCase):
    def test_difference_not_total(self):
        from .approval_limit import revision_impact
        for before,after,limit,expected in [('100000','105000','5000',False),('100000','105000.01','5000',True),('100000','97000','5000',False),('100000','90000','5000',True),('100000','100000','0',False),('100000','100000.01','0',True)]:
            with self.subTest(before=before,after=after,limit=limit):
                self.assertEqual(revision_impact(before,after,limit)[2],expected)
