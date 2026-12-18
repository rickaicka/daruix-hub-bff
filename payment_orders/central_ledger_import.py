"""Offline first load of the central ledger from a validated DAO export.

No Access or Bridge calls. Keep data files outside source control and MEDIA_ROOT.
"""
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
import hashlib
import json
import math
import ntpath
import os
from pathlib import Path
import re
import shutil
import tempfile

from django.db import transaction


LEDGER = 'financeiro."T_LANÇAMENTOS"'
ATTACHMENTS = 'financeiro.payment_order_attachments'
# Frozen schema from migration 0008 and the DAO inventory, excluding attachments.
# name, DAO data type, DAO size
COLUMNS = (
    ('CODCONTA', 4, 4),
    ('centronome', 10, 50),
    ('notaFiscalID', 4, 4),
    ('notaFiscalNúmero', 10, 255),
    ('pc', 10, 50),
    ('propostaID', 4, 4),
    ('fornec', 10, 255),
    ('fornecedorID', 4, 4),
    ('favorecido', 10, 255),
    ('favorecidoID', 4, 4),
    ('pagador', 10, 20),
    ('pagadorID', 4, 4),
    ('LANÇAMENTO', 10, 45),
    ('dataDeEmissao', 8, 8),
    ('TIPO', 10, 50),
    ('VALORC', 5, 8),
    ('statusC', 10, 50),
    ('VALORD', 5, 8),
    ('statusD', 10, 50),
    ('VENCIMENTO', 8, 8),
    ('OBS', 12, 0),
    ('PAGAMENTO', 8, 8),
    ('AUT', 10, 50),
    ('SOLICITANTE', 10, 50),
    ('responsavel', 10, 50),
    ('cheque', 1, 1),
    ('cartaoDeCredito', 1, 1),
    ('duplicata', 1, 1),
    ('deposito', 1, 1),
    ('dinheiro', 1, 1),
    ('debitoCC', 1, 1),
    ('dda', 1, 1),
    ('pix', 1, 1),
    ('ag', 10, 50),
    ('cc', 10, 50),
    ('bc', 10, 200),
    ('operacaoNumero', 10, 255),
    ('ref', 12, 0),
    ('c-c', 1, 1),
    ('poup', 1, 1),
    ('cf', 10, 50),
    ('nombanco', 10, 50),
    ('numbanco', 10, 50),
    ('DO', 10, 50),
    ('ve', 10, 50),
    ('baixadopor', 10, 255),
    ('lancamentoTipo', 10, 255),
    ('permitirEdicao', 4, 4),
    ('vencimentoParaOProximoMes', 1, 1),
    ('ordemDeCompraNumero', 10, 255),
    ('contatipo', 10, 255),
    ('valorDaNotaFiscalAnterior', 7, 8),
    ('valorDaNotafiscalAtual', 7, 8),
    ('numeroNotaFiscalAnterior', 10, 255),
    ('numeroNotaFiscalAtual', 10, 255),
    ('notafiscalUsada', 4, 4),
    ('controleDeDuplicidade', 10, 255),
    ('contaBancariaId', 4, 4),
    ('contarop', 4, 4),
    ('ocultarRegistro', 4, 4),
    ('salarioTotal', 5, 8),
    ('adiantamento', 5, 8),
    ('planoMedico', 5, 8),
    ('valeAlimentacao', 5, 8),
    ('horaExtra60Valor', 5, 8),
    ('horaExtra100Valor', 5, 8),
    ('horaExtra60Quantidade', 4, 4),
    ('horaExtra100Quantidade', 4, 4),
    ('valorTotalAReceber', 5, 8),
    ('cancelada', 1, 1),
    ('motivoDoCancelamento', 10, 255),
    ('VALOR QUITADO', 5, 8),
    ('parcelaInicial', 3, 2),
    ('quantidadeDeParcelas', 3, 2),
    ('pixTipo', 10, 255),
    ('pixChave', 10, 255),
    ('autorizadoPor', 10, 255),
    ('autorizadoEm', 8, 8),
    ('cnoID', 4, 4),
    ('opDescartada', 1, 1),
)
NAMES = tuple(c[0] for c in COLUMNS)
INDEX = {name: i for i, name in enumerate(NAMES)}
COLUMN_SQL = ', '.join('"'+name+'"' for name in NAMES)
CURRENCIES = {'valorc': 'VALORC', 'valord': 'VALORD', 'valor_quitado': 'VALOR QUITADO'}
GROUPS = ('total', 'debit', 'credit', 'other')
SHA_RE = re.compile(r'[0-9a-f]{64}')
DECIMAL_RE = re.compile(r'-?[0-9]+\.[0-9]{4}')
DATE_RE = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}0')
CHUNK = 1024 * 1024
BATCH = 500


class LedgerImportError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise LedgerImportError(message)


def is_int(value):
    return type(value) is int


def is_hash(value):
    return isinstance(value, str) and SHA_RE.fullmatch(value) is not None


def reject_constant(_):
    raise ValueError('Non-standard JSON numeric constant')


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON property')
        result[key] = value
    return result


def decode_json(data, label):
    try:
        return json.loads(data, parse_constant=reject_constant, object_pairs_hook=unique_object)
    except (UnicodeError, ValueError):
        raise LedgerImportError(f'JSON invalido em {label}.') from None


def regular_file(path):
    require(not path.is_symlink() and path.is_file(), 'Arquivo ausente, invalido ou symlink: ' + path.name)
    return path


def directory(path):
    require(not path.is_symlink() and path.is_dir(), 'Diretorio ausente, invalido ou symlink: ' + path.name)
    return path


def file_digest(path, destination=None):
    digest = hashlib.sha256()
    size = 0
    with regular_file(path).open('rb') as stream:
        while block := stream.read(CHUNK):
            digest.update(block)
            size += len(block)
            if destination is not None:
                destination.write(block)
    return size, digest.hexdigest()


def read_ndjson(path, expected_hash):
    digest = hashlib.sha256()
    with regular_file(path).open('rb') as stream:
        for number, line in enumerate(stream, 1):
            digest.update(line)
            yield number, decode_json(line, f'{path.name}, linha {number}')
    require(digest.hexdigest() == expected_hash, 'SHA-256 divergente: ' + path.name)


def convert_scalar(value, dao_type, size, name, line):
    if value is None:
        require(name not in ('CODCONTA', 'VENCIMENTO'), f'Campo obrigatorio nulo: {name}, linha {line}.')
        return None
    invalid = f'Tipo, tamanho ou precisao invalida: {name}, linha {line}.'
    if dao_type == 1:
        require(type(value) is bool, invalid)
        return value
    if dao_type in (3, 4):
        bits = 16 if dao_type == 3 else 32
        require(is_int(value) and -(2**(bits-1)) <= value < 2**(bits-1), invalid)
        return value
    if dao_type == 5:
        require(isinstance(value, str) and DECIMAL_RE.fullmatch(value), invalid)
        number = Decimal(value)
        # Access Currency uses one signed 64-bit fixed-point integer.
        require(Decimal('-922337203685477.5808') <= number <= Decimal('922337203685477.5807'), invalid)
        return number
    if dao_type == 7:
        require(isinstance(value, str), invalid)
        try:
            number = float(value)
        except (ValueError, OverflowError):
            raise LedgerImportError(invalid) from None
        require(math.isfinite(number), invalid)
        return number
    if dao_type == 8:
        require(isinstance(value, str) and DATE_RE.fullmatch(value), invalid)
        try:
            return datetime.fromisoformat(value[:-1])
        except ValueError:
            raise LedgerImportError(invalid) from None
    if dao_type in (10, 12):
        require(isinstance(value, str) and '\x00' not in value, invalid)
        require(dao_type != 10 or len(value) <= size, invalid)
        # Unpaired UTF-16 surrogates cannot be stored as PostgreSQL UTF-8.
        try:
            value.encode('utf-8')
        except UnicodeError:
            raise LedgerImportError(invalid) from None
        return value
    raise LedgerImportError('DAO type not implemented.')


def rows_summary(rows):
    counters = {name: {'rows': 0, **{key: None for key in CURRENCIES}} for name in GROUPS}
    for row in rows:
        kind = (row[INDEX['TIPO']] or '').strip().upper()
        group = 'debit' if kind == 'D' else 'credit' if kind == 'C' else 'other'
        for name in ('total', group):
            stats = counters[name]
            stats['rows'] += 1
            for key, column in CURRENCIES.items():
                value = row[INDEX[column]]
                if value is not None:
                    stats[key] = (stats[key] or Decimal(0)) + value
    for stats in counters.values():
        for key in CURRENCIES:
            value = stats[key]
            if value is not None:
                stats[key] = format(value, '.4f')
    return counters


@dataclass(frozen=True)
class Attachment:
    codconta: int
    ordinal: int
    filename: str
    relative_path: str
    sha256: str
    size: int

    def db_values(self, namespace):
        return (self.codconta, self.filename, f'{namespace}/{self.relative_path}', self.sha256, self.size)


@dataclass
class PreparedExport:
    source: Path
    manifest: dict
    rows: list
    attachments: list
    namespace: str
    selection: dict | None = None

    @property
    def next_codconta(self):
        # Reuse no ID from the complete, validated export, even if excluded by cutoff.
        return self.manifest['max_codconta'] + 1

    def summary(self):
        return {
            'source_sha256': self.manifest['source_sha256'],
            'lancamentos': rows_summary(self.rows),
            'min_codconta': self.rows[0][0],
            'max_codconta': self.rows[-1][0],
            'proximo_codconta': self.next_codconta,
            'pagador_null': sum(r[INDEX['pagador']] is None for r in self.rows),
            'comprovantes': len(self.attachments),
            'ops_com_comprovantes': len({a.codconta for a in self.attachments}),
            'comprovantes_bytes': sum(a.size for a in self.attachments),
            'storage_namespace': self.namespace,
            **({'recorte': self.selection} if self.selection is not None else {}),
        }


def prepare_export(source, progress=lambda msg: None):
    source = directory(Path(source))
    directory(source / 'attachments')
    manifest = decode_json(regular_file(source / 'export-manifest.json').read_bytes(), 'manifesto')
    require(isinstance(manifest, dict), 'Manifesto invalido.')
    require(manifest.get('version') == 1 and manifest.get('status') == 'completed'
            and manifest.get('source_unchanged') is True, 'Exportacao incompleta ou incompativel.')
    require(all(is_hash(manifest.get(k)) for k in ('source_sha256', 'lancamentos_sha256', 'comprovantes_sha256')),
            'Hashes obrigatorios invalidos no manifesto.')
    require(manifest.get('text_nul_cells') == 0 and manifest.get('date_values_beyond_microsecond') == 0,
            'Exportacao contem valores incompativeis; nao fazer conversao silenciosa.')
    expected = [{'name': n, 'type': t, 'size': s} for n, t, s in COLUMNS]
    columns = manifest.get('columns')
    # PowerShell 5.1 wraps ConvertFrom-Json arrays in {value: [...], Count: 80}.
    if isinstance(columns, dict):
        require(columns.get('Count') == len(COLUMNS), 'Quantidade de colunas do manifesto divergente.')
        columns = columns.get('value')
    require(columns == expected, 'Contrato de colunas do manifesto divergente.')

    rows = []
    previous = 0
    progress('Validando os 80 campos dos lancamentos...')
    for line, raw in read_ndjson(source / 'lancamentos.ndjson', manifest['lancamentos_sha256']):
        require(isinstance(raw, list) and len(raw) == len(COLUMNS), f'Largura invalida na linha {line}.')
        row = tuple(convert_scalar(value, t, s, n, line) for value, (n, t, s) in zip(raw, COLUMNS))
        require(row[0] > previous, f'CODCONTA invalido, duplicado ou fora de ordem na linha {line}.')
        previous = row[0]
        rows.append(row)
    require(rows and previous < 2147483647, 'Exportacao vazia ou CODCONTA esgotado.')
    require(rows_summary(rows) == manifest.get('lancamentos'), 'Totais ou grupos de lancamentos divergentes.')
    require(rows[0][0] == manifest.get('min_codconta') and previous == manifest.get('max_codconta'),
            'Limites de CODCONTA divergentes.')
    for field, key in [('pagador', 'pagador_null'), ('VENCIMENTO', 'vencimento_null')]:
        require(sum(r[INDEX[field]] is None for r in rows) == manifest.get(key), f'Contagem nula divergente: {field}.')
    progress(f'Lancamentos validados: {len(rows)}')

    ids = {r[0] for r in rows}
    attachments = []
    prior = (0, 0)
    counters = Counter()
    progress('Verificando os arquivos dos comprovantes e SHA-256...')
    for line, raw in read_ndjson(source / 'comprovantes.ndjson', manifest['comprovantes_sha256']):
        require(isinstance(raw, dict) and set(raw) == {'codconta', 'ordinal', 'filename', 'storage_key', 'sha256', 'size_bytes'},
                f'Metadado de comprovante invalido na linha {line}.')
        cod, ordinal = raw['codconta'], raw['ordinal']
        require(is_int(cod) and cod in ids and is_int(ordinal) and ordinal > 0,
                f'Vinculo ou ordinal invalido na linha {line}.')
        require((cod > prior[0] and ordinal == 1) or (cod == prior[0] and ordinal == prior[1] + 1),
                f'Ordem ou duplicidade de comprovante na linha {line}.')
        prior = (cod, ordinal)
        filename = raw['filename']
        require(isinstance(filename, str) and 0 < len(filename) <= 255 and '\x00' not in filename,
                f'Nome de comprovante invalido na linha {line}.')
        try:
            filename.encode('utf-8')
        except UnicodeError:
            raise LedgerImportError(f'Nome de comprovante invalido na linha {line}.') from None
        relative = f'attachments/{cod:010d}-{ordinal:05d}.bin'
        require(raw['storage_key'] == relative and is_hash(raw['sha256']) and is_int(raw['size_bytes']) and raw['size_bytes'] > 0,
                f'Caminho, hash ou tamanho invalido na linha {line}.')
        size, sha = file_digest(source / relative)
        require((size, sha) == (raw['size_bytes'], raw['sha256']), f'Comprovante divergente na linha {line}.')
        attachments.append(Attachment(cod, ordinal, filename, relative, sha, size))
        counters['pdf_extension_count' if ntpath.splitext(filename)[1].lower() == '.pdf' else 'other_extension_count'] += 1
        if line % 1000 == 0:
            progress(f'Comprovantes verificados: {line}')
    actual = {
        'parent_rows': len(rows),
        'parent_rows_with_attachments': len({a.codconta for a in attachments}),
        'count': len(attachments),
        'pdf_extension_count': counters['pdf_extension_count'],
        'other_extension_count': counters['other_extension_count'],
        'unknown_extension_count': 0,
        'actual_extracted_bytes': sum(a.size for a in attachments),
        'zero_size_count': 0,
        'filename_empty_count': 0,
        'filename_over_255_count': 0,
    }
    require(actual == manifest.get('comprovantes'), 'Totais dos comprovantes divergentes.')
    namespace = 'legacy-access/' + manifest['source_sha256'] + '-' + manifest['comprovantes_sha256']
    return PreparedExport(source, manifest, rows, attachments, namespace)


def is_active_open_debit(row):
    """Explicit legacy status, not an inferred outstanding balance."""
    return (
        (row[INDEX['TIPO']] or '').strip().upper() == 'D'
        and (row[INDEX['statusD']] or '').strip().casefold() == 'em aberto'
        and row[INDEX['cancelada']] is not True
        and row[INDEX['opDescartada']] is not True
    )


def select_by_issue_year(prepared, from_year=None, *, keep_older_open=False, keep_undated=False):
    """Select from an already fully validated export. Never mutate source data."""
    require(prepared.selection is None, 'O recorte so pode ser aplicado a exportacao integral.')
    if from_year is None:
        require(not keep_older_open and not keep_undated,
                'As opcoes de excecao exigem --from-year.')
        return prepared
    require(type(from_year) is int and 1 <= from_year <= 9999, 'Ano inicial invalido.')
    start = datetime(from_year, 1, 1)
    rows = []
    excluded = []
    counters = Counter()
    for row in prepared.rows:
        issue_date = row[INDEX['dataDeEmissao']]
        if issue_date is not None and issue_date >= start:
            counters['incluidos_por_data'] += 1
            rows.append(row)
            continue
        reason = 'sem_emissao' if issue_date is None else 'anteriores'
        counters[f'{reason}_na_origem'] += 1
        open_debit = is_active_open_debit(row)
        if open_debit:
            counters[f'{reason}_em_aberto_na_origem'] += 1
        if (keep_older_open and open_debit) or (keep_undated and issue_date is None):
            counters[f'{reason}_mantidos'] += 1
            if open_debit:
                counters[f'{reason}_em_aberto_mantidos'] += 1
            rows.append(row)
        else:
            counters[f'{reason}_excluidos'] += 1
            if open_debit:
                counters[f'{reason}_em_aberto_excluidos'] += 1
            excluded.append(row)
    require(rows, 'Nenhum lancamento selecionado pelo recorte; carga abortada.')
    selected_ids = {row[0] for row in rows}
    attachments = [a for a in prepared.attachments if a.codconta in selected_ids]
    suffix = f'-emissao{from_year:04d}'
    if keep_older_open:
        suffix += '-abertas'
    if keep_undated:
        suffix += '-semdatas'
    summary = {
        'campo': 'dataDeEmissao',
        'inicio_inclusivo': start.date().isoformat(),
        'manter_op_antiga_em_aberto': keep_older_open,
        'manter_sem_data_emissao': keep_undated,
        'lancamentos_origem': len(prepared.rows),
        'maior_codconta_origem': prepared.manifest['max_codconta'],
        'incluidos_por_data': counters['incluidos_por_data'],
        'lancamentos_selecionados': len(rows),
        'lancamentos_excluidos': len(excluded),
        **{f'{reason}_{key}': counters[f'{reason}_{key}']
           for reason in ('anteriores', 'sem_emissao')
           for key in ('na_origem', 'mantidos', 'excluidos', 'em_aberto_na_origem',
                       'em_aberto_mantidos', 'em_aberto_excluidos')},
        'comprovantes_origem': len(prepared.attachments),
        'comprovantes_selecionados': len(attachments),
        'comprovantes_excluidos': len(prepared.attachments) - len(attachments),
        'comprovantes_bytes_excluidos': sum(a.size for a in prepared.attachments) - sum(a.size for a in attachments),
        'totais_origem': prepared.manifest['lancamentos'],
        'totais_excluidos': rows_summary(excluded),
    }
    return replace(prepared, rows=rows, attachments=attachments,
                   namespace=prepared.namespace + suffix, selection=summary)


def private_root(path, source, media_root, project_root):
    root = directory(Path(path)).resolve()
    source = source.resolve()
    for other in (source, Path(media_root).resolve(), Path(project_root).resolve()):
        require(not root.is_relative_to(other) and not other.is_relative_to(root),
                'Armazenamento privado deve ficar fora da exportacao, MEDIA_ROOT e projeto.')
    return root


def check_private_files(prepared, root):
    final = root / prepared.namespace
    if final.parent.exists() or final.parent.is_symlink():
        directory(final.parent)
    if not final.exists() and not final.is_symlink():
        return False
    directory(final)
    directory(final / 'attachments')
    for a in prepared.attachments:
        require(file_digest(final / a.relative_path) == (a.size, a.sha256),
                'Arquivo privado preexistente divergente; nao sera sobrescrito.')
    return True


def publish_private_files(prepared, root, progress):
    # The caller holds the exclusive ledger lock. A complete published namespace
    # is immutable and can be reused after rollback; incomplete staging is never
    # referenced by SQL. Do not remove published files on ambiguous DB commit.
    if check_private_files(prepared, root):
        progress('Reutilizando copia privada integralmente verificada.')
        return
    final = root / prepared.namespace
    final.parent.mkdir(mode=0o700, exist_ok=True)
    directory(final.parent)
    require(shutil.disk_usage(root).free >= sum(a.size for a in prepared.attachments),
            'Espaco insuficiente no armazenamento privado.')
    stage = Path(tempfile.mkdtemp(prefix='.import-', dir=final.parent))
    try:
        (stage / 'attachments').mkdir(mode=0o700)
        for count, a in enumerate(prepared.attachments, 1):
            target = stage / a.relative_path
            with target.open('xb') as stream:
                computed = file_digest(prepared.source / a.relative_path, stream)
                require(computed == (a.size, a.sha256), 'Comprovante alterado durante a copia.')
                stream.flush()
                os.fsync(stream.fileno())
            target.chmod(0o600)
            if count % 1000 == 0:
                progress(f'Comprovantes copiados: {count}')
        require(not final.exists() and not final.is_symlink(), 'Destino apareceu durante a importacao.')
        # Atomic rename on the same filesystem; no DB writes before publication.
        stage.rename(final)
    finally:
        # Only delete the private staging directory created by this invocation.
        if stage.exists():
            shutil.rmtree(stage)
    require(check_private_files(prepared, root), 'Publicacao privada nao localizada.')


def check_target(cursor, expected_database, lock=False, *, require_empty=True):
    cursor.execute('SELECT current_database()')
    require(cursor.fetchone()[0] == expected_database, 'Banco conectado diferente do banco explicitamente confirmado.')
    if lock:
        cursor.execute(f'LOCK TABLE {LEDGER}, {ATTACHMENTS} IN ACCESS EXCLUSIVE MODE NOWAIT')
    # Detect missing/incompatible stage 1 schema, including 0009, without writes.
    cursor.execute("""
        SELECT column_name, data_type, character_maximum_length, numeric_precision,
               numeric_scale, is_nullable, identity_generation
        FROM information_schema.columns
        WHERE table_schema = 'financeiro' AND table_name = 'T_LANÇAMENTOS'
        ORDER BY ordinal_position
    """)
    actual = cursor.fetchall()
    require(len(actual) == len(COLUMNS), 'Tabela financeira ausente ou quantidade de colunas divergente.')
    types = {1: 'boolean', 3: 'smallint', 4: 'integer', 5: 'numeric',
             7: 'double precision', 8: 'timestamp without time zone', 10: 'character varying', 12: 'text'}
    for (name, dao, size), column in zip(COLUMNS, actual):
        n, data_type, length, precision, scale, nullable, identity = column
        require(n == name and data_type == types[dao]
                and (dao != 10 or length == size)
                and (dao != 5 or (precision, scale) == (19, 4))
                and nullable == ('NO' if name in ('CODCONTA', 'VENCIMENTO') else 'YES')
                and identity == ('ALWAYS' if name == 'CODCONTA' else None),
                'Estrutura PostgreSQL divergente para o campo ' + name + '.')
    if require_empty:
        cursor.execute(f'SELECT EXISTS (SELECT 1 FROM {LEDGER}), EXISTS (SELECT 1 FROM {ATTACHMENTS})')
        require(not any(cursor.fetchone()), 'Destino ja contem dados. Importacao inicial recusada, sem sobrescrita.')


def chunks(values):
    for start in range(0, len(values), BATCH):
        yield values[start:start+BATCH]


def compare_readback(cursor, prepared):
    # Verify every scalar value and attachment pointer, not merely totals.
    cursor.execute(f'SELECT {COLUMN_SQL} FROM {LEDGER} ORDER BY "CODCONTA"')
    for batch in chunks(prepared.rows):
        require(cursor.fetchmany(len(batch)) == batch, 'Leitura dos lancamentos divergiu dos dados exportados.')
    require(not cursor.fetchone(), 'Lancamento adicional apos importacao.')
    cursor.execute(f'SELECT codconta, filename, storage_key, sha256, size_bytes FROM {ATTACHMENTS} ORDER BY codconta, storage_key')
    expected = sorted((a.db_values(prepared.namespace) for a in prepared.attachments), key=lambda a: (a[0], a[2]))
    for batch in chunks(expected):
        require(cursor.fetchmany(len(batch)) == batch, 'Leitura dos comprovantes divergiu dos metadados exportados.')
    require(not cursor.fetchone(), 'Comprovante adicional apos importacao.')


def run_import(connection, prepared, root, expected_database, *, apply=False, progress=lambda msg: None):
    require(connection.vendor == 'postgresql', 'Este comando exige PostgreSQL.')
    require(connection.settings_dict['NAME'] == expected_database, 'Configuracao do banco nao corresponde a --expected-database.')
    # Dry-run: SELECT and file reads only. No sequence operations, mkdir or copies.
    with connection.cursor() as cursor:
        check_target(cursor, expected_database)
    if not apply:
        check_private_files(prepared, root)
        return {**prepared.summary(), 'applied': False, 'database': expected_database}

    with transaction.atomic(using=connection.alias, durable=True):
        with connection.cursor() as cursor:
            check_target(cursor, expected_database, lock=True)
            publish_private_files(prepared, root, progress)
            placeholder = ', '.join(['%s'] * len(COLUMNS))
            query = f'INSERT INTO {LEDGER} ({COLUMN_SQL}) OVERRIDING SYSTEM VALUE VALUES ({placeholder})'
            for batch in chunks(prepared.rows):
                cursor.executemany(query, batch)
            progress(f'Lancamentos inseridos na transacao: {len(prepared.rows)}')
            query = f'INSERT INTO {ATTACHMENTS} (codconta, filename, storage_key, sha256, size_bytes) VALUES (%s, %s, %s, %s, %s)'
            for batch in chunks([a.db_values(prepared.namespace) for a in prepared.attachments]):
                cursor.executemany(query, batch)
            compare_readback(cursor, prepared)
            # ALTER ... RESTART, unlike setval(), is transactional. No nextval()
            # probe here: this is the first ID for the local snapshot only.
            cursor.execute(f'ALTER TABLE {LEDGER} ALTER COLUMN "CODCONTA" RESTART WITH {prepared.next_codconta}')
    return {**prepared.summary(), 'applied': True, 'database': expected_database}
