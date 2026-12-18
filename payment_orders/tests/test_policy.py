from itertools import product
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch
from .. import policy as p


class PolicyTests(TestCase):
    def setUp(self):
        patcher = patch.object(p, 'administrative_pc_codes', return_value={'PC25018', 'AD00001'})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_visibility_matrix(self):
        for role, kind, pc in product(('ADMINISTRADOR','DIRETORIA','CONTROLADORIA','RH','ADMINISTRATIVO','FINANCEIRO','COMPRAS',''), ('COMUM','RH','UNKNOWN'), ('PC25017','PC25018','AD00001','')):
            with self.subTest(role=role, kind=kind, pc=pc):
                expected = role == 'ADMINISTRADOR' or (role in {'DIRETORIA','CONTROLADORIA','RH'} and kind in {'COMUM','RH'} and (pc == 'PC25017' or role != 'RH'))
                self.assertEqual(p.can_see(role,pc,kind), expected)

    def test_edit_matrix(self):
        for role, status, owner, approved in product(p.READ_ROLES | {'ADMINISTRATIVO'}, ('PENDING','REJECTED','APPROVED'), (1,2), (None,True)):
            order = NS(pc='PC25017',kind='RH',created_by_id=owner,status=status,first_approved_at=approved)
            expected = role == 'DIRETORIA' or (role in {'CONTROLADORIA','RH'} and owner == 1 and status != 'APPROVED' and not approved)
            with self.subTest(role=role, status=status, owner=owner, approved=approved):
                self.assertEqual(p.can_edit(role,1,order), expected)

    def test_superuser_without_group_cannot_bypass(self):
        user = NS(is_authenticated=True,is_active=True,user_type='COLABORADOR',group_id=None,is_superuser=True)
        self.assertEqual(p.role_of(user),'')

    def test_inactive_and_external_groups(self):
        for user_type, group_active in product(('COLABORADOR','CLIENTE','FORNECEDOR'),(True,False)):
            user=NS(is_authenticated=True,is_active=True,user_type=user_type,group_id=1,group=NS(is_active=group_active,user_type=user_type,name='Diretoria'))
            self.assertEqual(p.role_of(user), 'DIRETORIA' if user_type=='COLABORADOR' and group_active else '')

    def test_role_constants(self):
        self.assertEqual(p.CREATE_ROLES, {'DIRETORIA','CONTROLADORIA','RH'})
        self.assertEqual(p.APPROVAL_ROLES, {'ADMINISTRADOR','DIRETORIA'})
        self.assertEqual(p.ADMIN_PC_ROLES, {'ADMINISTRADOR','DIRETORIA','CONTROLADORIA'})
