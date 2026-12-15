"""OP authorization independent of generic wildcard/legacy permission grants."""
import re

ADMIN = 'ADMINISTRADOR'
BOARD = 'DIRETORIA'
CONTROL = 'CONTROLADORIA'
HR = 'RH'
READ_ROLES = frozenset({ADMIN, BOARD, CONTROL, HR})
CREATE_ROLES = frozenset({BOARD, CONTROL, HR})
ADMIN_PC_ROLES = frozenset({ADMIN, BOARD, CONTROL})
APPROVAL_ROLES = frozenset({ADMIN, BOARD})
# Operational format already used by commercial.Proposal. Nonstandard and
# missing legacy PC values are restricted until classification is confirmed.
OPERATIONAL_PC = re.compile(r'PC[0-9]{5}\Z')
def administrative_pc_codes():
    from django.conf import settings
    return frozenset(normalize_pc(code) for code in settings.PAYMENT_ORDER_ADMIN_PCS if code)


def role_of(user):
    if not (user and user.is_authenticated and user.is_active
            and user.user_type == 'COLABORADOR' and user.group_id
            and user.group.is_active and user.group.user_type == 'COLABORADOR'):
        return ''
    return user.group.name.strip().upper()


def normalize_pc(value):
    return str(value or '').strip().upper()


def operational_pc(value):
    return bool(OPERATIONAL_PC.fullmatch(normalize_pc(value))) and normalize_pc(value) not in administrative_pc_codes()


def can_see(role, pc, kind):
    if role == ADMIN:
        return True
    if role not in READ_ROLES or kind not in {'COMUM', 'RH'}:
        return False
    return operational_pc(pc) or role in ADMIN_PC_ROLES


def can_edit(role, user_id, order):
    if not can_see(role, order.pc, order.kind):
        return False
    if role == BOARD:
        return True
    return (role in CREATE_ROLES and order.created_by_id == user_id
            and order.status != 'APPROVED' and not order.first_approved_at)
