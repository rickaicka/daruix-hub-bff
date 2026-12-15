"""Import normalized JSON from a read-only export; never connects to Access."""
import json
from pathlib import Path
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction, IntegrityError
from django.core.exceptions import ValidationError
from payment_orders.models import Beneficiary, Bank, Payer, CostCenter, CostCenterItem, BankAccount
from quotation_maps.models import Supplier

CATALOGS = (
    ('beneficiaries', Beneficiary, {'name', 'document', 'is_active'}),
    ('banks', Bank, {'name', 'code', 'is_active'}),
    ('payers', Payer, {'name', 'is_active'}),
    ('cost_centers', CostCenter, {'name', 'category', 'code', 'is_active'}),
    ('cost_center_items', CostCenterItem, {'name', 'cost_center_legacy_id', 'cost_center_category', 'is_active'}),
    ('bank_accounts', BankAccount, {'name', 'beneficiary_legacy_id', 'bank_legacy_id', 'bank_label', 'branch', 'account_number', 'account_digit', 'account_type', 'operation', 'pix_type', 'pix_key', 'is_active'}),
)


def by_legacy(model, legacy_id, **filters):
    if type(legacy_id) is not int or legacy_id < 1:
        raise ValueError('Invalid legacy identity')
    return model.objects.get(legacy_id=legacy_id, **filters)


class Command(BaseCommand):
    help = 'Importa cadastros auxiliares normalizados em JSON (simulação por padrão).'

    def add_arguments(self, parser):
        parser.add_argument('file')
        parser.add_argument('--apply', action='store_true')

    def handle(self, *args, **options):
        section = 'arquivo'
        position = 0
        try:
            data = json.loads(Path(options['file']).read_text(encoding='utf-8-sig'))
            if not isinstance(data, dict) or set(data) - ({x[0] for x in CATALOGS} | {'supplier_links'}):
                raise ValueError('Invalid sections')
            counts = {}
            with transaction.atomic():
                for section, model, fields in CATALOGS:
                    rows = data.get(section, [])
                    if not isinstance(rows, list):
                        raise ValueError('Invalid section')
                    counts[section] = 0
                    seen = set()
                    for position, row in enumerate(rows, 1):
                        if not isinstance(row, dict) or set(row) - (fields | {'legacy_id'}):
                            raise ValueError('Invalid fields')
                        legacy_id = row.get('legacy_id')
                        if type(legacy_id) is not int or legacy_id < 1:
                            raise ValueError('Invalid id')
                        identity = {'legacy_id': legacy_id}
                        if model is CostCenter:
                            identity['category'] = row.get('category')
                        key = tuple(identity.values())
                        if key in seen:
                            raise ValueError('Duplicate identity')
                        seen.add(key)
                        values = dict(row)
                        if model is CostCenterItem:
                            values['cost_center'] = by_legacy(CostCenter, values.pop('cost_center_legacy_id'), category=values.pop('cost_center_category'))
                        if model is BankAccount:
                            values['beneficiary'] = by_legacy(Beneficiary, values.pop('beneficiary_legacy_id'))
                            bank_id = values.pop('bank_legacy_id', None)
                            if bank_id is not None:
                                values['bank'] = by_legacy(Bank, bank_id)
                        obj = model.objects.filter(**identity).first() or model(**identity)
                        for field, value in values.items():
                            setattr(obj, field, value)
                        obj.full_clean()
                        obj.save()
                        counts[section] += 1
                section = 'supplier_links'
                rows = data.get(section, [])
                if not isinstance(rows, list):
                    raise ValueError('Invalid section')
                counts[section] = 0
                counts['supplier_links_unresolved'] = 0
                for position, row in enumerate(rows, 1):
                    if not isinstance(row, dict) or set(row) != {'beneficiary_legacy_id', 'supplier_legacy_id'}:
                        raise ValueError('Invalid link')
                    beneficiary = by_legacy(Beneficiary, row['beneficiary_legacy_id'])
                    supplier_id = row['supplier_legacy_id']
                    if type(supplier_id) is not int or supplier_id < 1:
                        raise ValueError('Invalid supplier id')
                    key = json.dumps(['Cadastro  Fornecedores', supplier_id], ensure_ascii=False, separators=(',', ':'))
                    supplier = Supplier.objects.filter(source_key=key).first()
                    if supplier is None:
                        counts['supplier_links_unresolved'] += 1
                        continue
                    beneficiary.suppliers.add(supplier)
                    counts[section] += 1
                if not options['apply']:
                    transaction.set_rollback(True)
            self.stdout.write(str(counts))
            self.stdout.write('Importação aplicada.' if options['apply'] else 'Simulação: nenhuma alteração persistida.')
        except (OSError, ValueError, ValidationError, KeyError, TypeError, IntegrityError,
                Beneficiary.DoesNotExist, Bank.DoesNotExist, CostCenter.DoesNotExist) as exc:
            # Never expose private bank/PIX values in logs.
            raise CommandError(f'Importação revertida: confira seção {section}, linha {position}.') from None
