"""Private local filesystem storage; immutable keys, never public media."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import stat
from uuid import uuid4

from django.conf import settings
from rest_framework.exceptions import ValidationError

from .central_ledger_write import CentralUnavailable
from .central_ledger_workflow import WorkflowConflict


MAX_PROOF_BYTES = 20 * 1024 * 1024
CHUNK = 1024 * 1024
# Only paths produced by the known import or this service, never arbitrary
# client paths, absolute paths, traversal, Windows paths or URL references.
KEY_PATTERN = re.compile(r'(?:legacy-access/[0-9a-f]{64}-[0-9a-f]{64}(?:-emissao[0-9]{4}(?:-abertas)?(?:-semdatas)?)?/attachments/[0-9]{10}-[0-9]{5}\.bin|hub-payments/[0-9a-f]{32}\.pdf)\Z')
# Native Windows may import URL modules for unrelated features. Protected
# local disk operations are intentionally supported only on POSIX/Linux;
# fail closed at runtime rather than breaking Django startup.
SAFE_FS = all(hasattr(os, name) for name in ('O_DIRECTORY', 'O_NOFOLLOW', 'O_NONBLOCK'))
DIR_FLAGS = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | getattr(os, 'O_NOFOLLOW', 0)


def private_root():
    if not SAFE_FS:
        raise CentralUnavailable('Comprovantes privados exigem o ambiente Linux do BFF.')
    value = settings.PAYMENT_ORDER_PRIVATE_ATTACHMENTS_ROOT
    if not value or not Path(value).is_absolute():
        raise CentralUnavailable('Armazenamento privado de comprovantes não configurado.')
    try:
        root = Path(value).resolve(strict=True)
        if not root.is_dir():
            raise OSError()
        for protected in (settings.BASE_DIR, settings.MEDIA_ROOT):
            other = Path(protected).resolve()
            if root.is_relative_to(other) or other.is_relative_to(root):
                raise OSError()
        return root
    except (OSError, RuntimeError):
        raise CentralUnavailable('Armazenamento privado de comprovantes indisponível.') from None


@contextmanager
def _directory(root, segments, *, create_hub=False):
    """Traverse directory file descriptors without following symlinks."""
    fd = os.open(root, DIR_FLAGS)
    try:
        for part in segments:
            if create_hub and part == 'hub-payments':
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _open_file(fd, name):
    opened = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    try:
        if not stat.S_ISREG(os.fstat(opened).st_mode):
            raise OSError()
        return os.fdopen(opened, 'rb')
    except BaseException:
        os.close(opened)
        raise


def _validate_file(stream, expected_size, expected_sha):
    if os.fstat(stream.fileno()).st_size != expected_size:
        raise CentralUnavailable('Comprovante indisponível ou divergente.')
    digest = hashlib.sha256()
    count = 0
    for data in iter(lambda: stream.read(CHUNK), b''):
        count += len(data)
        if count > expected_size:
            raise CentralUnavailable('Comprovante indisponível ou divergente.')
        digest.update(data)
    if count != expected_size or digest.hexdigest() != expected_sha:
        raise CentralUnavailable('Comprovante indisponível ou divergente.')
    stream.seek(0)


def open_verified(key, size, sha):
    if not isinstance(key, str) or not KEY_PATTERN.fullmatch(key):
        raise CentralUnavailable('Chave privada de comprovante inválida.')
    stream = None
    try:
        root = private_root()
        parts = key.split('/')
        with _directory(root, parts[:-1]) as fd:
            stream = _open_file(fd, parts[-1])
        _validate_file(stream, size, sha)
        return stream
    except (OSError, CentralUnavailable):
        if stream is not None:
            stream.close()
        raise CentralUnavailable('Comprovante privado indisponível ou divergente.') from None


def proof_filename(name):
    # UploadedFile already strips path components; do not trust the value
    # as a disk path even if clients handcraft multipart requests.
    if (not isinstance(name, str) or not 5 <= len(name) <= 255
            or name != name.strip() or not name.lower().endswith('.pdf')
            or any(ch in name for ch in ('/', '\\', ':'))
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in name)):
        raise ValidationError({'file': 'Informe um arquivo PDF com nome válido.'})
    return name


@contextmanager
def stage_pdf(upload):
    """Write and hash at most 20 MiB. Check PDF envelope, not full contents."""
    if not 0 < upload.size <= MAX_PROOF_BYTES:
        raise ValidationError({'file': 'O PDF deve possuir até 20 MiB.'})
    try:
        root = private_root()
        with _directory(root, ['hub-payments'], create_hub=True) as fd:
            temporary = f'.upload-{uuid4().hex}.tmp'
            temp_fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                              0o600, dir_fd=fd)
            try:
                size = 0
                preview = b''
                tail = b''
                digest = hashlib.sha256()
                with os.fdopen(temp_fd, 'wb') as output:
                    for chunk in upload.chunks(CHUNK):
                        size += len(chunk)
                        if size > MAX_PROOF_BYTES:
                            raise ValidationError({'file': 'O PDF deve possuir até 20 MiB.'})
                        preview = (preview + chunk[:16])[:16]
                        tail = (tail + chunk)[-2048:]
                        digest.update(chunk)
                        output.write(chunk)
                    if (size != upload.size or not re.match(rb'%PDF-(?:1\.[0-7]|2\.0)(?:\r|\n)', preview)
                            or not tail.rstrip(b' \t\r\n\x0c\x00').endswith(b'%%EOF')):
                        raise ValidationError({'file': 'Arquivo não possui assinatura e final de PDF válidos.'})
                    output.flush()
                    os.fsync(output.fileno())
                yield fd, temporary, size, digest.hexdigest()
            finally:
                os.unlink(temporary, dir_fd=fd)
    except OSError:
        raise CentralUnavailable('Falha no armazenamento privado do comprovante.') from None


def publish_pdf(fd, temporary, key, size, sha):
    """Immutable publication before DB commit, safe on exact retry/rollback.

    On ambiguous DB failure keep the published file, never delete data
    that may already be referenced by a committed row.
    """
    name = key.split('/')[-1]
    try:
        os.link(temporary, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
        os.fsync(fd)
    except FileExistsError:
        try:
            with _open_file(fd, name) as existing:
                _validate_file(existing, size, sha)
        except (OSError, CentralUnavailable):
            raise WorkflowConflict('Identificador de upload já contém outro arquivo.') from None
    except OSError:
        raise CentralUnavailable('Falha ao publicar comprovante privado.') from None
