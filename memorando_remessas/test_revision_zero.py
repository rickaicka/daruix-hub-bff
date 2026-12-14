from importlib import import_module
from types import SimpleNamespace
from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, SimpleTestCase
from django.utils import timezone

from memorando_remessas.models import ShipmentMemo, ShipmentMemoStatus, ShipmentMemoHistory, ShipmentMemoHistoryAction
from memorando_remessas.services.memorando_service import create_shipment_memo_revision
from memorando_remessas.services.memorando_email_service import _build_subject, _build_text_body, _build_html_body


class RevisionLabelTests(SimpleTestCase):
    def test_email_original_and_first_revision(self):
        memo = ShipmentMemo(code='MR21065-001', cost_center='PC21065', work_name='Obra', client_name='Cliente')
        self.assertEqual(memo.revision, 0)
        self.assertNotIn('Rev.', str(memo))
        self.assertNotIn('Rev.', _build_subject(memo))
        self.assertNotIn('Revisão', _build_text_body(memo))
        self.assertNotIn('Revisão', _build_html_body(memo))
        memo.revision = 1
        self.assertIn('Rev. 01', str(memo))
        self.assertIn('Rev. 01', _build_subject(memo))
        self.assertIn('Revisão: 01', _build_text_body(memo))
        self.assertIn('Revisão 01', _build_html_body(memo))


class RevisionWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.actor = get_user_model().objects.create_superuser(
            username='revision-test', email='revision-test@example.invalid',
            name='Colaborador', password='test-only')

    def original(self, code='MR21065-001'):
        return ShipmentMemo.objects.create(code=code, sequence_number=1, cost_center='PC21065',
            created_by=self.actor, updated_by=self.actor)

    def mark_sent(self, memo):
        ShipmentMemo.objects.filter(pk=memo.pk).update(status=ShipmentMemoStatus.SENT,
            sent_at=timezone.now(), sent_by=self.actor)
        memo.refresh_from_db()

    def test_draft_edits_do_not_increment_then_first_and_second_revision(self):
        original = self.original()
        self.assertEqual(original.revision, 0)
        original.notes = 'Ajuste de rascunho'; original.save()
        self.assertEqual(original.revision, 0)
        self.mark_sent(original)
        first = create_shipment_memo_revision(original, self.actor)
        self.assertEqual(first.revision, 1)
        self.assertEqual(first.revised_from_id, original.pk)
        self.assertEqual(first.code, original.code)
        self.mark_sent(first)
        second = create_shipment_memo_revision(first, self.actor)
        self.assertEqual(second.revision, 2)
        self.assertEqual(second.revised_from_id, first.pk)

    def test_legacy_renumber_preserves_ids_links_and_history(self):
        # Estado pré-migration: original 1, primeira alteração 2.
        original = self.original()
        ShipmentMemo.objects.filter(pk=original.pk).update(revision=1)
        original.refresh_from_db()
        revised = ShipmentMemo.objects.create(code=original.code, sequence_number=1,
            revision=2, revised_from=original, created_by=self.actor, updated_by=self.actor)
        history = ShipmentMemoHistory.objects.create(shipment_memo=revised, actor=self.actor,
            action=ShipmentMemoHistoryAction.REVISION_CREATED,
            description='Rev. 2 criada a partir de MR21065-001 - Rev. 1.',
            after_data={'id': revised.pk, 'revision': 2},
            metadata={'source_id': original.pk, 'source_code': original.code, 'source_revision': 1})
        migration = import_module('memorando_remessas.migrations.0016_initial_revision_zero')
        migration.renumber(apps, SimpleNamespace(connection=connection))
        original.refresh_from_db(); revised.refresh_from_db(); history.refresh_from_db()
        self.assertEqual((original.revision, revised.revision), (0, 1))
        self.assertEqual(revised.revised_from_id, original.pk)
        self.assertEqual(history.after_data['revision'], 1)
        self.assertEqual(history.metadata['source_revision'], 0)
        self.assertEqual(history.description, 'Rev. 01 criada a partir de MR21065-001.')
        self.assertIn('Rev. 2', history.metadata['description_before_revision_normalization'])
