"""Carry private folder settings and the upload index across Windows installs."""
from contextlib import closing
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

from .engine import BackupError, BackupManager, atomic_json, is_link
from .profile import remember_profile


def validate_sources(config):
    enabled = [Path(job['path']) for job in config['folders'] if job['enabled']]
    if not enabled:
        raise BackupError('ابتدا یک پوشه را انتخاب و فعال کنید.', 409)
    for root in enabled:
        try:
            if not root.is_dir() or any(is_link(part) for part in (root, *root.parents)):
                raise OSError
            with os.scandir(root) as entries:
                if not any(not entry.is_symlink() for entry in entries):
                    raise OSError
        except OSError:
            raise BackupError('پوشه در دسترس نیست یا خالی است؛ ابتدا فایل‌ها را برگردانید: ' + str(root), 409) from None


def export_profile(directory, port, destination):
    directory, destination = Path(directory).resolve(strict=True), Path(destination)
    with tempfile.TemporaryDirectory() as workspace:
        validator = BackupManager(Path(workspace))
        try:
            config = validator.validate_config(json.loads((directory / 'config.json').read_text('utf-8')))
        finally:
            validator.close()
    if not config['folders'] or type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('Missing source profile')
    for folder in config['folders']:
        root = Path(folder['path'])
        if directory.is_relative_to(root):
            relative = directory.relative_to(root).as_posix().replace('[', '[[]')
            if relative not in config['exclude']:
                config['exclude'].append(relative)
        if destination.resolve().is_relative_to(root) and not destination.resolve().is_relative_to(directory):
            raise ValueError('Keep the recovery kit outside synced folders')
    destination.mkdir(parents=True, exist_ok=False)
    allowed = {folder['id'] for folder in config['folders']}
    database = (directory / 'index.sqlite3').as_uri() + '?mode=ro'
    archive = destination / 'index.jsonl.gz'
    count = 0
    with closing(sqlite3.connect(database, uri=True, timeout=15)) as source, gzip.open(
            archive, 'wt', encoding='utf-8', compresslevel=3) as output:
        for row in source.execute('SELECT job,rel,sha,size,mtime,remote_id,remote_name FROM files'):
            if row[0] in allowed:
                output.write(json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n')
                count += 1
    with archive.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    atomic_json(destination / 'recovery.json', {'schema': 1, 'config': config, 'port': port,
                                               'records': count, 'indexSha256': digest})
    return count


def index_rows(stream, allowed, count):
    for number in range(count):
        raw = stream.readline(131073)
        if not raw or len(raw) > 131072:
            raise ValueError('Truncated or oversized index entry')
        row = json.loads(raw)
        if not isinstance(row, list) or len(row) != 7:
            raise ValueError('Invalid index entry')
        job, relative, digest, size, modified, identifier, name = row
        if (job not in allowed or not isinstance(relative, str) or not relative
                or any(part in ('', '.', '..') for part in relative.split('/'))
                or any(char in relative for char in '\\:\x00') or not isinstance(name, str)
                or not name or name in ('.', '..') or any(char in name for char in '/\\:\x00')
                or not isinstance(digest, str) or not re.fullmatch('[a-f0-9]{64}', digest)
                or type(size) is not int or size < 0 or type(modified) is not int
                or type(identifier) is not int or identifier < 1):
            raise ValueError('Invalid index values')
        yield row
    if stream.read(1):
        raise ValueError('Unexpected index data')


def restore_profile(home, source):
    from .cli import instance_lock
    home, source = Path(home).resolve(), Path(source)
    metadata = source / 'recovery.json'
    if metadata.stat().st_size > 1048576:
        raise ValueError('Oversized configuration')
    manifest = json.loads(metadata.read_text('utf-8'))
    port, count = manifest['port'], manifest['records']
    if (manifest['schema'] != 1 or type(port) is not int or not 1 <= port <= 65535
            or type(count) is not int or not 0 <= count <= 10000000):
        raise ValueError('Invalid recovery metadata')
    with instance_lock(home):
        if any((home / name).exists() for name in ('launcher.json', 'config.json', 'session.bin')):
            raise BackupError('این ویندوز از قبل نمایه دارد؛ برای جلوگیری از جایگزینی، بازیابی انجام نشد.')
        with (source / 'index.jsonl.gz').open('rb') as archive:
            if hashlib.file_digest(archive, 'sha256').hexdigest() != manifest['indexSha256']:
                raise ValueError('Index checksum mismatch')
            archive.seek(0)
            directory = Path(tempfile.mkdtemp(prefix='recovered-', dir=home))
            manager = BackupManager(directory, state_dir=directory, port=port)
            try:
                config = manager.validate_config(manifest['config'])
                allowed = {job['id'] for job in config['folders']}
                if not allowed:
                    raise ValueError('Missing folder list')
                with gzip.GzipFile(fileobj=archive) as stream, manager.db() as database:
                    database.executemany('INSERT INTO files VALUES (?,?,?,?,?,?,?)',
                                         index_rows(stream, allowed, count))
                config.update(automaticPaused=True, startupEnabled=False, recoveryPending=True)
                atomic_json(manager.config_path, config)
            finally:
                manager.close()
            remember_profile(home, directory, port)
    return directory, port
