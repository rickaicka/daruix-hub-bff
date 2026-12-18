"""Manual creation pilot on the single official PostgreSQL ledger.

No state or money is duplicated in PaymentOrder. No Access/Bridge connection,
automatic approval, settlement or fiscal allocation in this pilot.
"""
import hashlib
import json
from decimal import Decimal

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, transaction
from rest_framework import serializers
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError

from commercial.models import Proposal
from fiscal_invoices.crud_serializers import StrictSerializer
from quotation_maps.models import Supplier
from .central_ledger_read import LEDGER, MAX_ID, get_central_order
from .central_payment_methods import ALL_FLAGS, METHODS
from .central_workflow_state import record_event, row_snapshot
from .fiscal_payments import validate_dates
from .models import Bank, BankAccount, Beneficiary, CentralPaymentOrderRequest, CostCenter, Payer, PaymentOrder
from .policy import CREATE_ROLES, HR, administrative_pc_codes, can_see, normalize_pc, role_of


REQUESTS = 'public.payment_orders_central_order_request'
MAX_DJANGO_ID = 9223372036854775807


class CentralUnavailable(APIException):
    status_code = 503
    default_detail = 'Criação central indisponível. Nenhum lançamento alternativo será criado.'


class RequestConflict(APIException):
    status_code = 409
    default_detail = 'Identificador da solicitação já utilizado ou indisponível.'


class CentralCreateInput(StrictSerializer):
    request_id = serializers.UUIDField()
    pc = serializers.CharField(max_length=20)
    payer = serializers.IntegerField(min_value=1, max_value=MAX_DJANGO_ID)
    beneficiary = serializers.IntegerField(min_value=1, max_value=MAX_DJANGO_ID)
    supplier = serializers.IntegerField(min_value=1, max_value=MAX_DJANGO_ID, required=False, allow_null=True, default=None)
    cost_center = serializers.IntegerField(min_value=1, max_value=MAX_DJANGO_ID, required=False, allow_null=True, default=None)
    amount = serializers.DecimalField(max_digits=16, decimal_places=2, min_value=Decimal('0.01'))
    due_date = serializers.DateField()
    description = serializers.CharField(max_length=45)
    reference = serializers.CharField(max_length=5000, required=False, allow_blank=True, default='')
    notes = serializers.CharField(max_length=5000, required=False, allow_blank=True, default='')
    payment_method = serializers.ChoiceField(choices=tuple(METHODS))
    # Optional fields intentionally have no defaults. Omitting them preserves
    # the original Stage 3B.1 idempotency fingerprint.
    bank_account = serializers.IntegerField(min_value=1, max_value=MAX_DJANGO_ID,
                                            required=False, allow_null=True)
    pix_mode = serializers.ChoiceField(choices=('KEY', 'ACCOUNT'), required=False, allow_null=True)

    def validate(self, attrs):
        return validate_destination_input(attrs)

    def validate_pc(self, value):
        return normalize_pc(value)


def validate_destination_input(attrs):
    for name in ('bank_account', 'pix_mode'):
        if attrs.get(name) is None:
            attrs.pop(name, None)
    method = attrs['payment_method']
    if method in {'DEPOSITO', 'PIX'} and 'bank_account' not in attrs:
        raise ValidationError({'bank_account': 'Selecione uma conta cadastrada do favorecido.'})
    if method == 'PIX' and 'pix_mode' not in attrs:
        raise ValidationError({'pix_mode': 'Informe se o PIX será pela chave ou pelos dados bancários.'})
    if method != 'PIX' and 'pix_mode' in attrs:
        raise ValidationError({'pix_mode': 'Modalidade exclusiva de PIX.'})
    return attrs


def reject_old_write_during_pilot():
    """When testing the central writer, reject legacy-Hub mutation endpoints."""
    if settings.PAYMENT_ORDER_CENTRAL_WRITE_ENABLED:
        raise CentralUnavailable('Gravações na estrutura antiga do Hub desabilitadas durante o piloto central.')


def require_central_enabled():
    if not (settings.PAYMENT_ORDER_CENTRAL_READ_ENABLED and settings.PAYMENT_ORDER_CENTRAL_WRITE_ENABLED):
        raise CentralUnavailable('Criação central ainda não habilitada.')


def legacy_id(value, field):
    if type(value) is not int or not 1 <= value <= MAX_ID:
        raise ValidationError({field: 'Cadastro sem identificador legado válido. Revise o vínculo.'})
    return value


def label(value, max_length, field):
    value = str(value or '').strip()
    if not value or len(value) > max_length:
        raise ValidationError({field: f'Nome obrigatório, com no máximo {max_length} caracteres para o legado.'})
    return value


def catalog(model, pk, field):
    obj = model.objects.select_for_update().filter(pk=pk, is_active=True).first()
    if obj is None:
        raise ValidationError({field: 'Cadastro inexistente ou inativo.'})
    legacy_id(obj.legacy_id, field)
    return obj


def supplier_legacy_id(supplier):
    try:
        source = json.loads(supplier.source_key)
    except (ValueError, TypeError):
        source = None
    if not isinstance(source, list) or len(source) != 2 or source[0] != 'Cadastro  Fornecedores':
        raise ValidationError({'supplier': 'Fornecedor sem vínculo de origem Access confirmado.'})
    return legacy_id(source[1], 'supplier')


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, cls=DjangoJSONEncoder, sort_keys=True,
                                    separators=(',', ':')).encode('utf-8')).hexdigest()


def request_lock(request_id):
    # Distinct namespace; signed bigint accepted by PostgreSQL. Collisions
    # only serialize unrelated requests; uniqueness is enforced by the PK.
    key = hashlib.sha256(b'daruix:central-op:' + request_id.bytes).digest()
    return int.from_bytes(key[:8], 'big', signed=True)


def bank_text(value, maximum, field, *, required=True):
    """Fail closed on placeholders/overflow; error never includes bank data."""
    value = str(value or '').strip()
    absent = value in {'', '-', '0'}
    if (absent and required) or len(value) > maximum:
        raise ValidationError({'bank_account': f'Cadastro bancário incompleto ou incompatível: {field}.'})
    return None if absent else value


def bank_snapshot(data, beneficiary):
    """Copy only the chosen registered destination inside the insert transaction.

    Do not use historical matches as authorization or mutate the catalog.
    The user selects an account belonging to the beneficiary; the API reads
    the registered details instead of accepting account/PIX text from clients.
    """
    account_pk = data.get('bank_account')
    if account_pk is None:
        return {}

    account = catalog(BankAccount, account_pk, 'bank_account')
    if account.beneficiary_id != beneficiary.pk:
        raise ValidationError({'bank_account': 'Conta não pertence ao favorecido informado.'})

    values = {'contaBancariaId': account.legacy_id}
    if data['payment_method'] == 'PIX' and data.get('pix_mode') == 'KEY':
        # Only the selected PIX destination. Do not fill unused account
        # coordinates or guess the meaning of the registered key type.
        values.update({
            'pixTipo': bank_text(account.pix_type, 255, 'tipo da chave PIX'),
            'pixChave': bank_text(account.pix_key, 255, 'chave PIX'),
        })
        return values

    # Deposit, PIX by account, or an explicitly selected account for another
    # method: require complete coordinates and an active linked bank.
    bank = Bank.objects.select_for_update().filter(pk=account.bank_id, is_active=True).first()
    if bank is None:
        raise ValidationError({'bank_account': 'Banco do cadastro não está vinculado ou está inativo.'})
    number = bank_text(account.account_number, 50, 'número da conta')
    # Zero is a valid account digit or operation; preserve it, unlike
    # placeholders for the principal coordinates.
    digit = str(account.account_digit or '').strip()
    if digit == '-':
        digit = ''
    if digit:
        number = f'{number}-{digit}'
    operation = str(account.operation or '').strip()
    values.update({
        'ag': bank_text(account.branch, 50, 'agência'),
        'cc': bank_text(number, 50, 'conta e dígito'),
        'nombanco': bank_text(bank.name, 50, 'nome do banco'),
        'numbanco': bank_text(bank.code, 50, 'código do banco'),
        'contatipo': bank_text(account.account_type, 255, 'tipo da conta'),
        'operacaoNumero': bank_text(operation, 255, 'operação', required=False) if operation != '0' else '0',
    })
    # bc, c-c, poup remain unmodified: their legacy report semantics have not
    # been established. PIX by account must not carry an unused PIX key.
    return values


def proposal_legacy_id(pc):
    proposals = list(Proposal.objects.select_for_update().filter(code__iexact=pc).order_by('pk')[:2])
    if len(proposals) > 1:
        raise ValidationError({'pc': 'PC ambíguo.'})
    if not proposals and pc not in administrative_pc_codes():
        raise ValidationError({'pc': 'PC não cadastrado.'})
    return legacy_id(proposals[0].legacy_id, 'pc') if proposals else None

def destination_values(data):
    beneficiary = catalog(Beneficiary, data['beneficiary'], 'beneficiary')
    supplier = None
    supplier_id = None
    if data['supplier'] is not None:
        supplier = Supplier.objects.select_for_update().filter(pk=data['supplier'], active=True).first()
        if supplier is None:
            raise ValidationError({'supplier': 'Fornecedor inexistente ou inativo.'})
        supplier_id = supplier_legacy_id(supplier)
        if not beneficiary.suppliers.filter(pk=supplier.pk).exists():
            raise ValidationError({'beneficiary': 'Favorecido sem vínculo com o fornecedor informado.'})
    values = {
        'favorecidoID': beneficiary.legacy_id,
        'favorecido': label(beneficiary.name, 255, 'beneficiary'),
        'fornecedorID': supplier_id,
        'fornec': label(supplier.name, 255, 'supplier') if supplier else None,
        # Explicit reset when replacing a destination; never carry over an
        # old PIX key/account to a different beneficiary or method.
        'contaBancariaId': None, 'ag': '-', 'cc': '-', 'nombanco': '-', 'numbanco': '-',
        'contatipo': None, 'operacaoNumero': None, 'pixTipo': None, 'pixChave': None,
    }
    flag = METHODS[data['payment_method']]
    values.update({name: name == flag for name in ALL_FLAGS})
    values.update(bank_snapshot(data, beneficiary))
    return values


def _prepare(data, user, kind):
    pc = data['pc']
    proposal_id = proposal_legacy_id(pc)
    payer = catalog(Payer, data['payer'], 'payer')
    destination = destination_values(data)
    center = catalog(CostCenter, data['cost_center'], 'cost_center') if data['cost_center'] is not None else None

    # Explicit, fail-closed mapping. No truncation of identifiers or labels.
    validate_dates([data['due_date']])
    values = {
        'TIPO': 'D',
        'pc': pc,
        'propostaID': proposal_id,
        'lancamentoTipo': 'rh' if kind == 'RH' else 'comum',
        'pagadorID': payer.legacy_id,
        'pagador': label(payer.name, 20, 'payer'),
        'centronome': label(center.name, 50, 'cost_center') if center else None,
        'LANÇAMENTO': data['description'],
        'SOLICITANTE': label(user.name, 50, 'solicitante'),
        'VALORD': data['amount'],
        'VALORC': Decimal('0.0000'),
        'VALOR QUITADO': Decimal('0.0000'),
        'VENCIMENTO': data['due_date'],
        'ref': data['reference'],
        'OBS': data['notes'],
        'AUT': 'Não',
        'statusD': 'Em Aberto',
        'cancelada': False,
        'opDescartada': False,
        'ocultarRegistro': 0,
        'permitirEdicao': 0,
    }
    values.update(destination)
    # Date of issue is the existing database default (civil Sao Paulo time).
    # PAGAMENTO/authorization dates and NF/OC references remain NULL.
    return values


@transaction.atomic
def create_central_order(data, user):
    require_central_enabled()
    role = role_of(user)
    if role not in CREATE_ROLES:
        raise PermissionDenied('Criação de solicitação não autorizada.')
    data = dict(data)
    request_id = data.pop('request_id')
    kind = 'RH' if role == HR else 'COMUM'
    if not can_see(role, data['pc'], kind):
        raise PermissionDenied('PC indisponível para criação de OP.')
    digest = fingerprint(data)
    with connection.cursor() as cursor:
        cursor.execute('SELECT pg_advisory_xact_lock(%s)', [request_lock(request_id)])
        previous = CentralPaymentOrderRequest.objects.filter(pk=request_id).values_list(
            'codconta', 'actor_id', 'fingerprint').first()
        if previous is not None:
            codconta, actor_id, saved_digest = previous
            if actor_id != user.pk or saved_digest != digest:
                raise RequestConflict()
            row = get_central_order(role, codconta)
            if row is None:
                raise RequestConflict()
            return row, True

        # This pilot is intentionally not a migration of previously created
        # Hub OPs. If such rows exist, stop instead of running two writers.
        if PaymentOrder.objects.exists():
            raise CentralUnavailable('Existem OPs na estrutura antiga do Hub. Reconciliação necessária.')
        values = _prepare(data, user, kind)
        columns = ', '.join(f'"{name}"' for name in values)
        placeholders = ', '.join(['%s'] * len(values))
        # No MAX()+1, OVERRIDING SYSTEM VALUE, setval or explicit key.
        cursor.execute(f'INSERT INTO {LEDGER} ({columns}) VALUES ({placeholders}) RETURNING "CODCONTA"',
                       list(values.values()))
        codconta = cursor.fetchone()[0]
        snapshot, row_digest = row_snapshot(cursor, codconta)
        if snapshot is None:
            raise CentralUnavailable()
        metadata = CentralPaymentOrderRequest.objects.create(
            request_id=request_id, codconta=codconta, actor=user, fingerprint=digest,
            ledger_fingerprint=row_digest,
        )
        record_event(metadata, user, 'CREATED', pc_before='', pc_after=data['pc'], kind=kind)
        row = get_central_order(role, codconta)
        if row is None:
            raise CentralUnavailable()
        return row, False
