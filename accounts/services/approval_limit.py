def can_manage_approval_limit(user):
    """Only privileged administrators may set a user's monetary authority."""
    return bool(user and user.is_authenticated and user.is_active and (
        user.is_superuser or (user.is_staff and user.user_type == 'COLABORADOR'
        and user.group_id and user.group.is_active
        and user.group.name.strip().upper() in {'ADMINISTRADOR','DIRETORIA'})))
