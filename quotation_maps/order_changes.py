"""Approval is a one-use authorization bound to the requester and the OC revision."""
from decimal import Decimal
from datetime import date
from .approval_limit import revision_impact
from django.db import transaction
from django.db.models import F, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.http import HttpResponse
from django.utils.http import content_disposition_header
from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError
from rest_framework.response import Response
from accounts.services.permission_service import user_has_permission
from .models import PurchaseOrder, PurchaseOrderChange, PurchaseOrderDocument, LaborContract
from .order_calculation import RATE_FIELDS, line_amounts, order_amounts, decimal
from .order_pdf import render, order_context

S = PurchaseOrderChange.Status
OPEN = (S.PENDING, S.APPROVED, S.REVIEW)

class ChangeConflict(APIException):
    status_code = 409


def can_approve(user):
    # Group names, not is_staff, a generic permission or a client-supplied role.
    return bool(user.is_authenticated and user.is_active and user.user_type == 'COLABORADOR'
                and user.group_id and user.group.is_active
                and user.group.name.strip().upper() in {'ADMINISTRADOR', 'DIRETORIA'})


def can_request(user):
    return bool(user.is_authenticated and user.is_active and user.user_type == 'COLABORADOR'
                and (user.is_superuser or (user.group_id and user.group.is_active))
                and (can_approve(user) or user_has_permission(user, 'purchase_order.create')))


def snapshot(order):
    return dict(revision=order.revision, code=order.code, proposal=order.proposal_id,
                supplier=order.supplier_id, labor_contract=order.labor_contract_id,
                supplier_snapshot=order.supplier_snapshot, lines=order.lines, terms=order.terms,
                total=str(order.total), promised_delivery_at=order.promised_delivery_at.isoformat() if order.promised_delivery_at else None)


def name(user):
    return (user.name or user.username) if user else ''


def change_summary(c):
    # Before a revision is submitted, show the requester's CURRENT limit, not
    # the viewer's limit. Historical submissions use the persisted snapshot.
    current_limit = None
    if c.status in (S.PENDING, S.APPROVED) and c.approval_limit_used is None:
        current_limit = str(max(Decimal('0.00'), c.requester.approval_limit or Decimal('0.00')))
    return dict(id=c.pk, status=c.status, reason=c.reason, decision_note=c.decision_note,
                base_revision=c.base_revision, previous_pdf_legacy_numbering=c.previous_pdf_legacy_numbering, revised_pdf_legacy_numbering=c.revised_pdf_legacy_numbering, requester=name(c.requester), decided_by=name(c.decided_by),
                requested_at=c.requested_at, decided_at=c.decided_at, applied_at=c.applied_at, cancelled_by=name(c.cancelled_by), cancelled_at=c.cancelled_at,
                before_total=c.before.get('total'), after_total=(c.after or {}).get('total'),
                proposed_total=(c.proposed or {}).get('total'), revision_delta=str(c.revision_delta) if c.revision_delta is not None else None,
                approval_limit_used=str(c.approval_limit_used) if c.approval_limit_used is not None else None,
                requester_approval_limit=current_limit,
                final_decided_by=name(c.final_decided_by), final_decided_at=c.final_decided_at, final_decision_note=c.final_decision_note)


def changes_data(order, user):
    rows = list(order.change_requests.select_related('requester','decided_by','cancelled_by','final_decided_by').defer('previous_pdf','revised_pdf').all())
    current = next((c for c in rows if c.status in OPEN), None)
    eligible = not order.delivered_at
    return dict(revision=order.revision, change_status=current.status if current else None, change=current and change_summary(current),
                changes=[change_summary(c) for c in rows],
                approval_limit=str(max(Decimal('0.00'), user.approval_limit or Decimal('0.00'))),
                proposed_revision=current.proposed if current and current.status == S.REVIEW else None,
                can_request_change=bool(eligible and not current and can_request(user)),
                can_decide_change=bool(eligible and current and current.status in (S.PENDING, S.REVIEW) and can_approve(user)),
                can_edit_change=bool(eligible and current and current.status == S.APPROVED and current.requester_id == user.pk and can_request(user)),
                can_cancel_change=bool(current and (current.requester_id == user.pk or can_approve(user))))


class RequestWrite(serializers.Serializer):
    reason = serializers.CharField(max_length=2000, trim_whitespace=True)


class DecisionWrite(serializers.Serializer):
    change_id = serializers.IntegerField(min_value=1)
    decision = serializers.ChoiceField(choices=['APPROVE','REJECT'])
    expected_status = serializers.ChoiceField(choices=[S.PENDING,S.REVIEW], default=S.PENDING)
    note = serializers.CharField(max_length=2000, allow_blank=True, default='')


class CancelWrite(serializers.Serializer):
    change_id = serializers.IntegerField(min_value=1)


def lock_order(pk):
    return get_object_or_404(PurchaseOrder.objects.select_for_update(), pk=pk)


def open_change(order, change_id):
    c = order.change_requests.filter(pk=change_id, status__in=OPEN).first()
    if not c:
        raise ChangeConflict('Solicitação não está mais aberta. Atualize a OC.')
    return c


def ensure_current(order, change):
    if order.delivered_at:
        raise ChangeConflict('OC entregue não pode ser alterada.')
    if change.base_revision != order.revision or change.before != snapshot(order):
        raise ChangeConflict('A OC mudou desde a solicitação. Cancele-a e solicite nova autorização.')


def notify_change(change, event, actor):
    from accounts.models import User
    from accounts.services.notifications import publish, resolve
    order=change.order
    candidates=User.objects.filter(is_active=True,user_type='COLABORADOR',group__is_active=True).filter(Q(group__name__iexact='ADMINISTRADOR')|Q(group__name__iexact='DIRETORIA')).select_related('group')
    approvers=[u.pk for u in candidates if can_approve(u) and user_has_permission(u,'purchase_order.view')]
    recipients=approvers if event in ('requested','review_requested') else [change.requester_id]
    if event == 'applied':
        recipients += [u for u in (change.decided_by_id,change.final_decided_by_id) if u in approvers]
    titles={'requested':'OC aguardando autorização de edição','approved':'Edição da OC autorizada','rejected':'Autorização de edição reprovada','cancelled':'Solicitação de alteração de OC cancelada','applied':'Revisão de OC concluída','review_requested':'OC acima da alçada aguardando aprovação','review_rejected':'Revisão de OC reprovada'}
    # Serialize notification transitions with the same change row; ignore stale callbacks.
    expected={'requested':S.PENDING,'approved':S.APPROVED,'rejected':S.REJECTED,'cancelled':S.CANCELLED,'applied':S.APPLIED,'review_requested':S.REVIEW,'review_rejected':S.REJECTED}
    with transaction.atomic():
        fresh=PurchaseOrderChange.objects.select_for_update().get(pk=change.pk)
        if fresh.status!=expected[event]:
            return
        if event != 'requested':
            for old in ('requested','approved','review_requested','review_submitted'):
                resolve(module='ordens-compra',resource_type='purchase_order_change',resource_id=change.pk,event='oc.change.'+old)
        def brl(value):
            return 'R$ '+format(Decimal(str(value)),',.2f').translate(str.maketrans(',.','.,'))
        message=f'{order.code} · Solicitante: {name(change.requester)}'
        if event == 'requested':
            message += f" · Alçada atual: {brl(max(Decimal('0.00'), change.requester.approval_limit or Decimal('0.00')))}"
        if change.proposed:
            message += f" · {brl(change.before['total'])} → {brl(change.proposed['total'])} · Diferença: {brl(change.revision_delta)} · Alçada: {brl(change.approval_limit_used)}"
        if event=='review_rejected' and change.final_decision_note:
            message += ' · '+change.final_decision_note
        elif event=='rejected' and change.decision_note:
            message += ' · '+change.decision_note
        common=dict(module='ordens-compra',message=message,route=f'/hub/ordens-compra/todas/{order.pk}',resource_type='purchase_order_change',resource_id=change.pk,payload={'order_id':order.pk,'change_id':change.pk},actor=actor)
        title='Revisão de OC aprovada e concluída' if event=='applied' and change.final_decided_by_id else titles[event]
        publish(event='oc.change.'+event,recipients=recipients,title=title,key=f'oc:change:{change.pk}:{event}',**common)
        if event == 'review_requested':
            publish(event='oc.change.review_submitted',recipients=[change.requester_id],title='Revisão enviada para aprovação de alçada',key=f'oc:change:{change.pk}:review_submitted',**common)


def schedule_notice(change,event,user):
    transaction.on_commit(lambda: notify_change(change,event,user.pk),robust=True)


def response_data(order, user):
    from .manual_orders import summary
    return Response(dict(summary(order, True), **changes_data(order,user)))


def edit_serializer(order, data):
    from .manual_orders import ManualLine, AddressOverrides
    from budgeting.models import Supply, ServiceComposition

    class RevisionLine(ManualLine):
        source_index = serializers.IntegerField(min_value=0, allow_null=True, default=None)

        def validate(self, attrs):
            idx = attrs['source_index']
            old = None
            if idx is not None:
                if idx >= len(order.lines):
                    raise ValidationError('Item original inexistente.')
                old = order.lines[idx]
            if bool(attrs['period']) != bool(attrs['period_unit']):
                raise ValidationError('Informe período e sua unidade juntos.')
            kind, pk = attrs['catalog_kind'], attrs['catalog_id']
            if bool(kind) != bool(pk):
                raise ValidationError('Referência de catálogo incompleta.')
            same = old is not None and (kind, pk) == (old.get('catalog_kind'), old.get('catalog_id'))
            if not same:
                if not kind:
                    raise ValidationError('Selecione um item do catálogo.')
                model = Supply if kind == 'supply' else ServiceComposition
                if not model.objects.filter(pk=pk,is_active=True).exists():
                    raise ValidationError('Item do catálogo inexistente ou inativo.')
            if not kind and old and attrs['description'] != old['description']:
                raise ValidationError('Selecione um novo item do catálogo para alterar a descrição.')
            return attrs

    class RevisionWrite(serializers.Serializer):
        change_id = serializers.IntegerField(min_value=1)
        lines = RevisionLine(many=True, allow_empty=False, max_length=500)
        labor_contract = serializers.IntegerField(min_value=1, allow_null=True)
        promised_delivery_at = serializers.DateField(allow_null=True)
        due_date = serializers.DateField(allow_null=True)
        payment = serializers.CharField(max_length=1000, allow_blank=True)
        delivery = serializers.CharField(max_length=1000, allow_blank=True)
        delivery_time = serializers.CharField(max_length=100, allow_blank=True)
        contact = serializers.CharField(max_length=200, allow_blank=True)
        phone = serializers.CharField(max_length=40, allow_blank=True)
        notes = serializers.CharField(max_length=5000, allow_blank=True)
        cno = serializers.CharField(max_length=40, allow_blank=True)
        warranty = serializers.CharField(max_length=500, allow_blank=True)
        measurement = serializers.CharField(max_length=500, allow_blank=True)
        addresses = AddressOverrides()
        freight = serializers.DecimalField(max_digits=18,decimal_places=2,min_value=0)
        discount = serializers.DecimalField(max_digits=18,decimal_places=2,min_value=0)
        other = serializers.DecimalField(max_digits=18,decimal_places=2,min_value=0)

    form = RevisionWrite(data=data)
    form.is_valid(raise_exception=True)
    return dict(form.validated_data)


def revised_amounts(order, data):
    rows = []
    seen = set()
    next_id = max((int(l.get('id') or 0) for l in order.lines), default=0)
    # Header taxes on old OCs must not disappear or be counted twice.
    legacy = order.terms.get('calculation_version') != 'ITEM_TAX_V1' and not any(any(k in l for k in RATE_FIELDS) for l in order.lines)
    header_tax = legacy and any(decimal(order.terms.get(k)) != 0 for k in ('icms','ipi'))
    for line in data.pop('lines'):
        line = dict(line)
        idx = line.pop('source_index')
        if idx is not None:
            if idx in seen:
                raise ValidationError('Item original repetido.')
            seen.add(idx)
        old = order.lines[idx] if idx is not None else {}
        same = bool(old) and (line['catalog_kind'],line['catalog_id']) == (old.get('catalog_kind'),old.get('catalog_id'))
        if same:
            row = dict(old)
        else:
            next_id += 1
            row = dict(id=next_id, stage='', quote_notes='')
        row.update({k:v for k,v in line.items() if k not in RATE_FIELDS})
        row.update(quantity=str(line['quantity']), unit_price=str(line['unit_price']))
        if header_tax and any(line.get(k) is not None for k in RATE_FIELDS):
            raise ValidationError('OC antiga com imposto no cabeçalho: não combine com alíquotas por item.')
        calculated = line_amounts(line['quantity'],line['unit_price'],line['period'],line.get('icms_rate'),line.get('ipi_rate'))
        row.update({'total':calculated['total']} if header_tax else calculated)
        rows.append(row)
    terms = dict(order.terms)
    terms.update({k:str(v) if isinstance(v,Decimal) else v for k,v in data.items()})
    try:
        totals,total = order_amounts(rows,terms,per_item=not header_tax)
    except ValueError as e:
        raise ValidationError(str(e)) from e
    terms.update(totals)
    return rows, terms, total


def lock_contracts(ids):
    return {c.pk:c for c in LaborContract.objects.select_for_update().filter(pk__in=ids).order_by('pk')}


def validate_contract(order, contract_id, contracts):
    if contract_id and (contract_id not in contracts or contracts[contract_id].proposal_id != order.proposal_id):
        raise ValidationError('Contrato deve pertencer ao PC da OC.')


def apply_proposed(order, change, proposed, contracts):
    """Apply the exact server-calculated snapshot; never accept a second payload from an approver."""
    ensure_current(order, change)
    contract_id = proposed['labor_contract']
    ids = {order.labor_contract_id, contract_id} - {None}
    if not ids.issubset(contracts):
        raise ChangeConflict('Vínculo de contrato alterado. Atualize a tela.')
    validate_contract(order, contract_id, contracts)
    previous_document = PurchaseOrderDocument.objects.filter(order=order).first()
    change.previous_pdf = bytes(previous_document.content) if previous_document else render(order_context(order))
    change.previous_pdf_legacy_numbering = bool(previous_document and previous_document.legacy_revision_numbering)
    change.revised_pdf_legacy_numbering = False
    order.lines = proposed['lines']; order.terms = proposed['terms']; order.total = Decimal(proposed['total'])
    order.promised_delivery_at = date.fromisoformat(proposed['promised_delivery_at']) if proposed['promised_delivery_at'] else None
    order.supplier_snapshot = proposed['supplier_snapshot']; order.labor_contract_id = contract_id; order.revision += 1
    order.save(update_fields=['lines','terms','total','promised_delivery_at','supplier_snapshot','labor_contract','revision'])
    if ids:
        LaborContract.objects.filter(pk__in=ids).update(version=F('version')+1)
    change.revised_pdf = render(order_context(order))
    PurchaseOrderDocument.objects.update_or_create(order=order,defaults={'content':change.revised_pdf, 'legacy_revision_numbering':False})
    change.after = snapshot(order); change.status = S.APPLIED; change.applied_at = timezone.now()
    change.save(update_fields=['previous_pdf','revised_pdf','previous_pdf_legacy_numbering','revised_pdf_legacy_numbering','after','status','applied_at'])


class OrderChangeActions:
    @action(detail=True,methods=['post'],url_path='request-change')
    @transaction.atomic
    def request_change(self,request,pk=None):
        if not can_request(request.user):
            raise PermissionDenied('Sem permissão para solicitar alteração.')
        form = RequestWrite(data=request.data); form.is_valid(raise_exception=True)
        order = lock_order(pk)
        if order.delivered_at or order.change_requests.filter(status__in=OPEN).exists():
            raise ChangeConflict('OC entregue ou já possui solicitação aberta.')
        c=PurchaseOrderChange.objects.create(order=order, requester=request.user, reason=form.validated_data['reason'],base_revision=order.revision,before=snapshot(order))
        schedule_notice(c,'requested',request.user)
        return response_data(order,request.user)

    @action(detail=True,methods=['post'],url_path='decide-change')
    @transaction.atomic
    def decide_change(self,request,pk=None):
        if not can_approve(request.user):
            raise PermissionDenied('Somente ADMINISTRADOR e DIRETORIA podem aprovar ou reprovar.')
        form=DecisionWrite(data=request.data);form.is_valid(raise_exception=True)
        data=form.validated_data
        # Respect contract -> OC lock order in both phases. Fetch candidate before locking;
        # validate its unchanged identity again after acquiring the OC lock.
        candidate = PurchaseOrderChange.objects.filter(order_id=pk, pk=data['change_id'], status=S.REVIEW).values('proposed','order__labor_contract_id').first() if data['decision']=='APPROVE' else None
        contracts = lock_contracts({candidate['order__labor_contract_id'], candidate['proposed']['labor_contract']} - {None}) if candidate and candidate['proposed'] else {}
        order=lock_order(pk);c=open_change(order,data['change_id'])
        if c.status != data['expected_status']:
            raise ChangeConflict('Solicitação já decidida.')
        if data['decision']=='APPROVE':
            ensure_current(order,c)
        elif not data['note'].strip():
            raise ValidationError('Informe o motivo da reprovação.')
        if c.status == S.REVIEW:
            c.final_decided_by=request.user;c.final_decided_at=timezone.now();c.final_decision_note=data['note']
            c.save(update_fields=['final_decided_by','final_decided_at','final_decision_note'])
            if data['decision']=='APPROVE':
                if not candidate or not c.proposed or candidate['proposed'] != c.proposed:
                    raise ChangeConflict('Proposta alterada durante a operação. Atualize a tela.')
                apply_proposed(order,c,c.proposed,contracts)
                schedule_notice(c,'applied',request.user)
            else:
                c.status=S.REJECTED;c.save(update_fields=['status'])
                schedule_notice(c,'review_rejected',request.user)
        else:
            c.status=S.APPROVED if data['decision']=='APPROVE' else S.REJECTED
            c.decided_by=request.user;c.decided_at=timezone.now();c.decision_note=data['note'];c.save(update_fields=['status','decided_by','decided_at','decision_note'])
            schedule_notice(c,'approved' if c.status==S.APPROVED else 'rejected',request.user)
        return response_data(order,request.user)

    @action(detail=True,methods=['post'],url_path='cancel-change')
    @transaction.atomic
    def cancel_change(self,request,pk=None):
        form=CancelWrite(data=request.data);form.is_valid(raise_exception=True)
        order=lock_order(pk);c=open_change(order,form.validated_data['change_id'])
        if c.requester_id != request.user.pk and not can_approve(request.user):
            raise PermissionDenied('Sem permissão para cancelar esta solicitação.')
        # Preserve the original approval in decided_by/decided_at if already approved.
        c.status=S.CANCELLED;c.cancelled_by=request.user;c.cancelled_at=timezone.now();c.save(update_fields=['status','cancelled_by','cancelled_at'])
        schedule_notice(c,'cancelled',request.user)
        return response_data(order,request.user)

    @action(detail=True,methods=['post'],url_path='apply-change')
    @transaction.atomic
    def apply_change(self,request,pk=None):
        if not can_request(request.user):
            raise PermissionDenied('Sem permissão para editar.')
        # Contracts before OC locks: consistent with the existing contract workflow.
        initial=get_object_or_404(PurchaseOrder,pk=pk)
        for key, value in (("proposal",initial.proposal_id),("supplier",initial.supplier_id)):
            if key in request.data and str(request.data[key]) != str(value):
                raise ValidationError("PC e fornecedor não podem ser alterados nesta revisão.")
        data=edit_serializer(initial,request.data)
        contract_id=data.pop('labor_contract')
        ids={initial.labor_contract_id,contract_id}-{None}
        contracts=lock_contracts(ids)
        order=lock_order(pk)
        c=open_change(order,data.pop('change_id'))
        if c.status != S.APPROVED or c.requester_id != request.user.pk:
            raise PermissionDenied('A edição exige autorização prévia para este solicitante.')
        ensure_current(order,c)
        if snapshot(initial)!=snapshot(order):
            raise ChangeConflict('OC alterada durante a operação. Atualize a tela.')
        validate_contract(order,contract_id,contracts)
        promised=data.pop('promised_delivery_at')
        if promised is None:
            from .delivery_deadlines import parse_delivery_terms, expected_delivery_date
            deadline=parse_delivery_terms(data['delivery'])
            if deadline:
                # Preserve original date when the negotiated term is unchanged.
                promised=order.promised_delivery_at if data['delivery']==order.terms.get('delivery') and order.promised_delivery_at else expected_delivery_date(timezone.localdate(order.created_at),*deadline)
        data['due_date']=data['due_date'].isoformat() if data['due_date'] else None
        contact=data.pop('contact');phone=data.pop('phone')
        rows,terms,total=revised_amounts(order,data)
        from .delivery_deadlines import parse_delivery_terms
        deadline=parse_delivery_terms(terms.get('delivery'))
        for key in ('delivery_days','delivery_day_type'):
            terms.pop(key,None)
        if deadline:
            terms.update(delivery_days=deadline[0],delivery_day_type=deadline[1])
        # Compare the persisted total, not the subtotal or any value supplied by Angular.
        from accounts.models import User
        actor = User.objects.select_for_update().get(pk=request.user.pk)
        if not can_request(actor):
            raise PermissionDenied('Sem permissão para editar.')
        delta, limit, requires_review = revision_impact(order.total,total,actor.approval_limit)
        proposed = dict(snapshot(order), revision=order.revision+1, lines=rows, terms=terms,
                        total=str(total), promised_delivery_at=promised.isoformat() if promised else None,
                        supplier_snapshot=dict(order.supplier_snapshot,contact=contact,phone=phone), labor_contract=contract_id)
        c.proposed=proposed;c.revision_delta=delta;c.approval_limit_used=limit
        c.save(update_fields=['proposed','revision_delta','approval_limit_used'])
        if requires_review:
            c.status=S.REVIEW;c.save(update_fields=['status'])
            schedule_notice(c,'review_requested',request.user)
        else:
            apply_proposed(order,c,proposed,contracts)
            schedule_notice(c,'applied',request.user)
        return response_data(order,request.user)

    @action(detail=True,methods=['get'],url_path=r'change-pdf/(?P<change_id>[0-9]+)')
    def change_pdf(self,request,pk=None,change_id=None):
        c=get_object_or_404(PurchaseOrderChange,order_id=pk,pk=change_id,status=S.APPLIED)
        old=request.query_params.get('version')=='before'
        content=c.previous_pdf if old else c.revised_pdf
        if not content:
            raise ValidationError('PDF desta revisão indisponível.')
        revision=c.base_revision if old else c.base_revision+1
        response=HttpResponse(bytes(content),content_type='application/pdf')
        response['Cache-Control']='private, no-store'
        legacy = c.previous_pdf_legacy_numbering if old else c.revised_pdf_legacy_numbering
        suffix = f'-R{revision + int(legacy):02d}' if revision or legacy else ''
        if legacy:
            suffix += '-numeracao-anterior'
        response['Content-Disposition']=content_disposition_header(True,f'{c.order.code}{suffix}.pdf')
        return response
