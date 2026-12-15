"""Local operator command, not an end-user authorization or API."""
import json
from pathlib import Path
from django.core.management.base import BaseCommand, CommandError
from django.core.exceptions import ValidationError, ObjectDoesNotExist
from django.db import transaction, IntegrityError
from payment_orders.models import Beneficiary, Bank, BankAccount, Payer, CostCenter, CostCenterItem
from quotation_maps.models import Supplier

RESOURCES = {
    'beneficiaries': (Beneficiary, {'name', 'document', 'is_active', 'supplier_ids'}),
    'banks': (Bank, {'name', 'code', 'is_active'}),
    'bank-accounts': (BankAccount, {'name', 'beneficiary_id', 'bank_id', 'bank_label', 'branch', 'account_number', 'account_digit', 'account_type', 'operation', 'pix_type', 'pix_key', 'is_active'}),
    'payers': (Payer, {'name', 'is_active'}),
    'cost-centers': (CostCenter, {'name', 'category', 'code', 'is_active'}),
    'cost-center-items': (CostCenterItem, {'name', 'cost_center_id', 'is_active'}),
}

class Command(BaseCommand):
    help = 'Cria ou atualiza cadastro auxiliar no PostgreSQL; simulação por padrão.'

    def add_arguments(self, parser):
        parser.add_argument('resource', choices=RESOURCES)
        parser.add_argument('file')
        parser.add_argument('--id', type=int)
        parser.add_argument('--apply', action='store_true')

    def handle(self, *args, **options):
        model, fields = RESOURCES[options['resource']]
        try:
            data = json.loads(Path(options['file']).read_text(encoding='utf-8-sig'))
            if not isinstance(data, dict) or not data or set(data)-fields:
                raise ValueError
            suppliers = data.pop('supplier_ids', None)
            with transaction.atomic():
                obj = model.objects.select_for_update().get(pk=options['id']) if options['id'] is not None else model()
                for key, value in data.items():
                    setattr(obj,key,value)
                obj.full_clean()
                obj.save()
                if suppliers is not None:
                    if not isinstance(suppliers,list) or any(type(x) is not int or x < 1 for x in suppliers):
                        raise ValueError
                    qs = Supplier.objects.filter(pk__in=suppliers)
                    if qs.count() != len(set(suppliers)):
                        raise ValueError
                    obj.suppliers.set(qs)
                pk = obj.pk
                if not options['apply']:
                    transaction.set_rollback(True)
            self.stdout.write(f'Cadastro salvo: {pk}' if options['apply'] else 'Simulação válida; nenhuma alteração persistida.')
        except (ValueError,OSError,TypeError,ValidationError,ObjectDoesNotExist,IntegrityError):
            raise CommandError('Cadastro inválido; confira campos, IDs e referências.') from None
