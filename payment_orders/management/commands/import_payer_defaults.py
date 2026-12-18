"""Review and optionally import the official SGO form's default-payer rules."""
import json
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from rest_framework.exceptions import ValidationError

from commercial.models import Party
from payment_orders.models import Payer, PaymentPayerDefault
from payment_orders.payment_configuration import proposal_for_pc
from payment_orders.policy import ADMIN, normalize_pc, role_of


class Command(BaseCommand):
    help = 'Simula a importação de sugestões de pagador. --apply grava somente regras novas.'

    def add_arguments(self, parser):
        parser.add_argument('--file', type=Path, default=Path(__file__).resolve().parents[2] / 'tools' / 'payer_defaults_sgo.json')
        parser.add_argument('--apply', action='store_true')
        parser.add_argument('--actor', help='Username do administrador responsável (obrigatório com --apply).')

    @transaction.atomic
    def handle(self, *args, **options):
        actor = None
        if options['apply']:
            if not options['actor']:
                raise CommandError('Informe --actor com o username de um administrador ativo.')
            actor = get_user_model().objects.filter(username=options['actor']).first()
            if role_of(actor) != ADMIN:
                raise CommandError('O responsável deve pertencer ao grupo ADMINISTRADOR ativo.')
        try:
            data = json.loads(options['file'].read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            raise CommandError('Arquivo de regras inválido.') from exc
        if (not isinstance(data, dict) or set(data) != {'pc', 'client'} or
                any(not isinstance(v, dict) for v in data.values()) or
                any(not isinstance(k, str) or not k.strip() or not isinstance(v, str) or not v.strip()
                    for group in data.values() for k, v in group.items())):
            raise CommandError('Informe dois objetos: pc e client, com nomes de pagador.')
        planned = []
        unresolved = 0
        unchanged = 0
        for scope, rules in data.items():
            for name, payer_name in rules.items():
                label = f'{scope}: {name} -> {payer_name}'
                payers = list(Payer.objects.filter(name__iexact=payer_name.strip(), is_active=True)[:2])
                if len(payers) != 1:
                    self.stdout.write(f'PENDENTE (pagador ausente/ambíguo): {label}')
                    unresolved += 1
                    continue
                if scope == 'pc':
                    pc = normalize_pc(name)
                    try:
                        if len(pc) > 20:
                            raise ValidationError('PC inválido.')
                        proposal_for_pc(pc)
                    except ValidationError:
                        self.stdout.write(f'PENDENTE (PC ausente/ambíguo): {label}')
                        unresolved += 1
                        continue
                    key = {'pc': pc}
                else:
                    parties = list(Party.objects.filter(legal_name__iexact=name.strip(), is_active=True)[:2])
                    if len(parties) != 1:
                        self.stdout.write(f'PENDENTE (cliente ausente/ambíguo): {label}')
                        unresolved += 1
                        continue
                    key = {'party_id': parties[0].pk}
                existing = PaymentPayerDefault.objects.filter(**key).first()
                if existing:
                    if existing.payer_id == payers[0].pk:
                        self.stdout.write(f'JÁ CONFIGURADA: {label}')
                        unchanged += 1
                    else:
                        self.stdout.write(f'PENDENTE (regra existente preservada): {label}')
                        unresolved += 1
                    continue
                if any(old_key == key for old_key, _ in planned):
                    raise CommandError(f'Regra repetida: {label}')
                planned.append((key, payers[0]))
                self.stdout.write(f'NOVA: {label}')
        if options['apply'] and unresolved:
            raise CommandError('Existem pendências; nenhuma regra foi gravada. Revise o arquivo.')
        if options['apply']:
            for key, payer in planned:
                _, created = PaymentPayerDefault.objects.get_or_create(**key, defaults={
                    'payer': payer, 'updated_by': actor})
                if not created:
                    raise CommandError('Regra alterada durante a importação; tente novamente.')
        self.stdout.write(f'Novas: {len(planned)} | Existentes: {unchanged} | Pendentes: {unresolved}')
        self.stdout.write('Importação aplicada.' if options['apply'] else 'Simulação: nenhuma alteração persistida.')
