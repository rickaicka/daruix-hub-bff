"""Local-only date cutoff of the *unchanged*, previously imported full snapshot.

Never rewrites source, renumbers records, deletes private files, or prunes data
which no longer matches the complete validated Access export.
"""
from dataclasses import replace

from django.db import transaction
from psycopg import sql

from payment_orders.central_ledger_import import (
    ATTACHMENTS, LEDGER, check_private_files, check_target, chunks,
    compare_readback, require, select_by_issue_year,
)


def confirm_dependencies(cursor):
    # Refuse a live or evolved schema (including potential cascades/triggers).
    requests = 'public.payment_orders_central_order_request'
    proofs = 'public.payment_orders_central_proof'
    cursor.execute("""
        SELECT to_regclass(%s) IS NOT NULL, to_regclass(%s) IS NOT NULL
    """, [requests, proofs])
    has_requests_table, has_proofs_table = cursor.fetchone()
    cursor.execute("""
        SELECT conrelid = to_regclass(%s), COALESCE(conrelid = to_regclass(%s), FALSE),
               COALESCE(conrelid = to_regclass(%s), FALSE), confrelid = to_regclass(%s), confdeltype
        FROM pg_catalog.pg_constraint
        WHERE contype = 'f' AND confrelid IN (to_regclass(%s), to_regclass(%s))
    """, [ATTACHMENTS, requests, proofs, LEDGER, LEDGER, ATTACHMENTS])
    expected = [(True, False, False, True, 'r')]
    if has_requests_table:
        expected.append((False, True, False, True, 'r'))
    if has_proofs_table:
        expected.append((False, False, True, False, 'r'))
    require(sorted(cursor.fetchall()) == sorted(expected),
            'Dependencias externas ou FK diferente do contrato original; recorte recusado.')
    if has_requests_table:
        cursor.execute(f'SELECT EXISTS (SELECT 1 FROM {requests})')
        require(not cursor.fetchone()[0],
                'Existem solicitacoes de OP central; recorte recusado.')
    if has_proofs_table:
        cursor.execute(f'SELECT EXISTS (SELECT 1 FROM {proofs})')
        require(not cursor.fetchone()[0], 'Existem comprovantes de baixa do Hub; recorte recusado.')
    cursor.execute("""
        SELECT EXISTS (
            SELECT 1 FROM pg_catalog.pg_trigger
            WHERE NOT tgisinternal AND tgenabled <> 'D'
              AND tgrelid IN (to_regclass(%s), to_regclass(%s))
        ), EXISTS (
            SELECT 1 FROM pg_catalog.pg_rewrite
            WHERE ev_class IN (to_regclass(%s), to_regclass(%s))
        )
    """, [LEDGER, ATTACHMENTS, LEDGER, ATTACHMENTS])
    require(not any(cursor.fetchone()), 'Triggers ou regras customizadas detectados; recorte recusado.')


def identity_state(cursor):
    cursor.execute("""
        SELECT n.nspname, c.relname, s.seqincrement, s.seqcycle, s.seqcache
        FROM pg_catalog.pg_sequence s
        JOIN pg_catalog.pg_class c ON c.oid = s.seqrelid
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        WHERE s.seqrelid = pg_get_serial_sequence(%s, %s)::regclass
    """, [LEDGER, 'CODCONTA'])
    row = cursor.fetchone()
    require(row is not None and row[2:] == (1, False, 1), 'Sequencia CODCONTA fora do contrato inicial.')
    schema, name = row[:2]
    cursor.execute(sql.SQL('SELECT last_value, is_called FROM {}').format(sql.Identifier(schema, name)))
    last, called = cursor.fetchone()
    return {'last_value': last, 'is_called': called, 'proximo_codconta': last + (1 if called else 0)}


def prune_existing_snapshot(connection, full, root, expected_database, *, from_year,
                            keep_older_open=False, keep_undated=False, apply=False,
                            expected_removed=None, progress=lambda msg: None):
    require(connection.vendor == 'postgresql', 'Este comando exige PostgreSQL.')
    require(connection.settings_dict['NAME'] == expected_database, 'Configuracao do banco nao corresponde ao esperado.')
    require(full.selection is None, 'O recorte exige exportacao integral.')
    selected = select_by_issue_year(full, from_year, keep_older_open=keep_older_open, keep_undated=keep_undated)
    require(selected.selection is not None, 'Informe o ano de corte.')
    # Existing retained metadata keeps the original private storage key. No
    # need to duplicate/copy files to a scoped namespace; nothing is unlinked.
    selected = replace(selected, namespace=full.namespace)
    retained = {r[0] for r in selected.rows}
    remove_ids = [r[0] for r in full.rows if r[0] not in retained]
    remove_attachments = len(full.attachments) - len(selected.attachments)
    if apply:
        require(expected_removed == len(remove_ids), 'Quantidade de exclusoes diferente da confirmada na simulacao.')
    progress('Verificando a copia privada integral existente...')
    require(check_private_files(full, root), 'Copia privada integral ausente; recorte recusado.')

    with transaction.atomic(using=connection.alias, durable=True):
        with connection.cursor() as cursor:
            cursor.execute('SELECT current_database()')
            require(cursor.fetchone()[0] == expected_database, 'Banco conectado diferente do esperado.')
            # Even dry-run needs a stable view across both SELECTs. SHARE does
            # not block ordinary readers; NOWAIT refuses concurrent writers.
            if apply:
                cursor.execute(f'LOCK TABLE {LEDGER}, {ATTACHMENTS} IN ACCESS EXCLUSIVE MODE NOWAIT')
            else:
                cursor.execute(f'LOCK TABLE {LEDGER}, {ATTACHMENTS} IN SHARE MODE NOWAIT')
            check_target(cursor, expected_database, require_empty=False)
            confirm_dependencies(cursor)
            progress('Comparando todos os valores e vinculos atuais com a exportacao integral...')
            compare_readback(cursor, full)
            before = identity_state(cursor)
            require(before['proximo_codconta'] >= full.next_codconta,
                    'Sequencia abaixo do maior CODCONTA historico; recorte recusado.')
            if apply:
                deleted_attachments = 0
                deleted_rows = 0
                for batch in chunks(remove_ids):
                    cursor.execute(f'DELETE FROM {ATTACHMENTS} WHERE codconta = ANY(%s)', [batch])
                    deleted_attachments += cursor.rowcount
                    cursor.execute(f'DELETE FROM {LEDGER} WHERE "CODCONTA" = ANY(%s)', [batch])
                    deleted_rows += cursor.rowcount
                require(deleted_rows == len(remove_ids) and deleted_attachments == remove_attachments,
                        'Quantidade de exclusoes inesperada; transacao abortada.')
                compare_readback(cursor, selected)
                require(identity_state(cursor) == before, 'Sequencia mudou durante o recorte; transacao abortada.')
                progress('Recorte conferido integralmente dentro da transacao.')
    return {
        **selected.summary(),
        'proximo_codconta': before['proximo_codconta'],
        'sequencia_preservada': before,
        'lancamentos_a_remover': len(remove_ids),
        'metadados_comprovantes_a_remover': remove_attachments,
        'arquivos_privados_removidos': 0,
        'applied': apply,
        'database': expected_database,
    }
