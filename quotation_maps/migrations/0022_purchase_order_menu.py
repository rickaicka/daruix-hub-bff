from django.db import migrations
from django.db.models import Q


def seed(apps, schema_editor):
    db = schema_editor.connection.alias
    Permission = apps.get_model('accounts', 'Permission')
    GroupPermission = apps.get_model('accounts', 'GroupPermission')
    Module = apps.get_model('accounts', 'HubModule')
    Menu = apps.get_model('accounts', 'HubMenuItem')
    view, _ = Permission.objects.using(db).get_or_create(code='purchase_order.view', defaults={'module':'ordens-compra','description':'Consultar todas as OCs do Hub'})
    Permission.objects.using(db).get_or_create(code='purchase_order.create', defaults={'module':'ordens-compra','description':'Emitir OC avulsa (exceção)'})
    # Preserva o acesso de quem já consulta OCs, sem conceder emissão automaticamente.
    for group in GroupPermission.objects.using(db).filter(permission__code__in=['opened_order.view','quotation_map.manage'], permission__is_active=True, is_active=True).values_list('group_id',flat=True).distinct():
        GroupPermission.objects.using(db).get_or_create(group_id=group, permission_id=view.pk)
    module = Module.objects.using(db).filter(Q(remote_name='ordens-compra')|Q(route__in=['/ordens-compra','/hub/ordens-compra'])|Q(slug='ordens-compra')).first()
    if not module:
        module = Module.objects.using(db).create(slug='ordens-compra',name='Ordens de Compra',route='/ordens-compra',icon='shopping-cart',permission_id=view.pk,mfe_enabled=True,remote_name='ordens-compra',remote_entry='',exposed_module='./Routes',order=7)
    # Se já houver módulo, não substituir configuração/URL de produção.
    if module.permission_id != view.pk:
        for group in GroupPermission.objects.using(db).filter(permission_id=module.permission_id,is_active=True).values_list('group_id',flat=True).distinct():
            GroupPermission.objects.using(db).get_or_create(group_id=group,permission_id=view.pk)
        # Mantém acesso anterior e torna visível a novos leitores com a permissão específica.
        module.permission_id = view.pk
        module.save(using=db,update_fields=['permission'])
    route = 'todas'
    item, _ = Menu.objects.using(db).get_or_create(slug='purchase-orders-all',defaults={'module_id':module.pk,'name':'Todas as OCs','route':route,'icon':'list','order':0,'descricao':'Consulte as ordens emitidas no Hub e emita OCs avulsas quando autorizado.'})
    item.permissions.add(view)
    # Preserva o destino da tela de OCs em aberto existente. Caso o módulo não tivesse filhos,
    # registra explicitamente a funcionalidade para que não desapareça quando o novo item entrar.
    opened = Permission.objects.using(db).filter(code='opened_order.view').first()
    if opened and not Menu.objects.using(db).filter(module_id=module.pk,route__in=['ordens-compra','/ordens-compra/ordens-compra','/hub/ordens-compra/ordens-compra']).exists():
        old_route = 'ordens-compra'
        existing = Menu.objects.using(db).filter(module_id=module.pk,permissions=opened).first()
        if not existing:
            entry,_ = Menu.objects.using(db).get_or_create(slug='purchase-orders-opened',defaults={'module_id':module.pk,'name':'OCs em aberto','route':old_route,'icon':'clock','order':1})
            entry.permissions.add(opened)


class Migration(migrations.Migration):
    dependencies=[('quotation_maps','0021_purchase_order_manual'),('accounts','0013_disable_rm_revise_and_clean_notifications')]
    operations=[migrations.RunPython(seed,migrations.RunPython.noop)]
