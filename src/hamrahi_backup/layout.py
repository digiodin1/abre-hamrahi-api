"""Exact visible names, reversible legacy migration, and immutable history.

Never overwrite or delete an object. Only locally indexed, hash-verified files
can be renamed or moved. A failed upload leaves its predecessor in history.
"""
import hashlib
import threading

METADATA = '_abre-backup-data'


class CloudLayout:
    def __init__(self, client, root, error, sanitize, cancelled, verifier=None):
        self.client, self.root = client, root
        self.error, self.sanitize, self.cancelled = error, sanitize, cancelled
        self.cache = {}
        self.listings = {}
        self.conflicts = {}
        self.read_locks = [threading.Lock() for index in range(32)]
        self.degraded = False
        self.last_error = None
        self.verifier = verifier or (lambda item, digest, size: self.client.verify(
            item['id'], digest, size, cancelled=self.cancelled))

    def unique_names(self, items):
        unique, conflicts = {}, set()
        for item in items:
            name = item['name']
            if name in unique:
                del unique[name]
                conflicts.add(name)
            elif name not in conflicts:
                unique[name] = item
        return unique, conflicts

    def check_names(self, parent, *names):
        if self.conflicts.get(parent, set()).intersection(names):
            raise self.error('نام تکراری در پوشهٔ ابری وجود دارد؛ انتخاب خودکار امن نیست.')

    def listing(self, parent, allow_conflicts=False):
        if parent not in self.listings:
            self.listings[parent], self.conflicts[parent] = self.unique_names(self.client.list_folder(parent))
        if not allow_conflicts and self.conflicts.get(parent):
            raise self.error('نام تکراری در پوشهٔ ابری وجود دارد؛ انتخاب خودکار امن نیست.')
        return self.listings[parent]

    def forget(self, parent):
        """Drop a cached folder listing after an unconfirmed write.

        A failed upload may still have landed in the cloud. Re-reading the
        folder lets the retry adopt that object instead of sending a copy.
        """
        self.listings.pop(parent, None)
        self.conflicts.pop(parent, None)
        for key in [key for key in self.cache if key[0] == parent]:
            del self.cache[key]

    def prefetch(self, owner, relative, guard, slots):
        """Read existing folders concurrently; keep all layout mutations under the caller's lock."""
        for name in (*relative.parts[:-1], None):
            self.cancelled()
            with guard:
                listing = self.listings.get(owner)
            if listing is None:
                with self.read_locks[hash(owner) % len(self.read_locks)]:
                    with guard:
                        listing = self.listings.get(owner)
                    if listing is None:
                        with slots:
                            self.cancelled()
                            items, conflicts = self.unique_names(self.client.list_folder(owner))
                        with guard:
                            if owner not in self.listings:
                                self.listings[owner], self.conflicts[owner] = items, conflicts
                            listing = self.listings[owner]
            if name is None:
                return
            with guard:
                child = listing.get(name)
                if not child or child.get('key'):
                    return
                owner = child['id']

    def prime(self, parent, progress=None):
        """Warm one recursive listing so later lookups stay local.

        A failed bulk listing is a signal to fall back to per-folder reads, not
        a reason to abandon the whole sync.
        """
        self.degraded, self.last_error = False, None
        if not hasattr(self.client, 'list_tree'):
            return False
        try:
            raw = {}
            for item in self.client.list_tree(parent, progress=progress):
                if not isinstance(item, dict) or type(item.get('id')) is not int:
                    raise self.error('فهرست بازگشتی ابر عضو نامعتبر دارد.', 503)
                raw.setdefault(item.get('parent'), []).append(item)
            # Only the subtree under ``parent`` matters. A recursive listing may
            # also carry the folder itself, its ancestors or siblings; those are
            # ignored instead of being treated as a broken listing.
            groups, conflicts, pending, visited = {}, {}, [parent], set()
            while pending:
                self.cancelled()
                owner = pending.pop()
                if owner in visited:
                    raise self.error('ساختار پوشه‌های ابر چرخه دارد.', 503)
                visited.add(owner)
                for item in raw.get(owner, []):
                    name = item.get('name')
                    if (not isinstance(name, str) or name in ('', '.', '..')
                            or '/' in name or '\\' in name):
                        raise self.error('فهرست بازگشتی ابر عضو نامعتبر یا تکراری دارد.', 503)
                folder, conflicts[owner] = self.unique_names(raw.get(owner, []))
                for item in folder.values():
                    if not item.get('key'):
                        pending.append(item['id'])
                groups[owner] = folder
        except Exception as error:
            self.cancelled()
            self.degraded, self.last_error = True, str(error)[:300]
            return False
        self.listings.update(groups)
        self.conflicts.update(conflicts)
        return True

    def file_map(self, parent, fetch_missing=False):
        """Return a complete file map, reusing individual folder listings."""
        result, pending, seen = {}, [(parent, '', 0)], set()
        while pending:
            self.cancelled()
            owner, prefix, depth = pending.pop()
            if owner in seen or depth > 128 or len(seen) >= 100000:
                return None
            seen.add(owner)
            listing = self.listing(owner) if fetch_missing else self.listings.get(owner)
            if listing is None or self.conflicts.get(owner):
                return None
            for name, item in listing.items():
                if not name or name in ('.', '..') or '/' in name or '\\' in name:
                    return None
                if item.get('key'):
                    size = item.get('size')
                    if type(size) is not int or size < 0:
                        return None
                    result[prefix + name] = item
                else:
                    pending.append((item['id'], prefix + name + '/', depth + 1))
        return result

    def folder(self, name, parent, legacy=None):
        key = (parent, name)
        self.check_names(parent, name, legacy)
        if key in self.cache:
            return self.cache[key]
        items = self.listing(parent, allow_conflicts=True)
        self.check_names(parent, name, legacy)
        current, previous = items.get(name), items.get(legacy) if legacy != name else None
        if previous:
            if previous.get('key') or current:
                raise self.error('ساختار قدیمی و جدید مقصد تعارض دارند؛ ادغام خودکار انجام نشد.')
            self.cancelled()
            self.client.rename(previous['id'], name)
            current = previous
        if current and current.get('key'):
            raise self.error('نام پوشهٔ مقصد با یک فایل تعارض دارد: ' + name)
        result = current['id'] if current else self.client.folder(name, parent, {})
        items.pop(legacy, None)
        items[name] = dict(current, name=name) if current else {'id': result, 'name': name, 'parent': parent, 'key': None}
        if not current:
            self.listings[result] = {}
        self.cache[key] = result
        return result

    def parent(self, job, relative):
        root = self.folder(self.root, None)
        parent = self.folder(job['name'], root, job['name'] + '-' + job['id'])
        for part in relative.parts[:-1]:
            legacy = self.sanitize(part) + '-' + hashlib.sha256(part.encode()).hexdigest()[:8]
            parent = self.folder(part, parent, legacy)
        return parent

    def adopt_legacy(self, parent, name, old, items):
        self.check_names(parent, name, old[2] if old else None)
        current = items.get(name)
        previous = items.get(old[2]) if old and old[2] != name else None
        if previous and previous['id'] == old[1]:
            if current or not previous.get('key'):
                raise self.error('نسخهٔ قدیمی و نام اصلی هم‌زمان وجود دارند؛ بررسی دستی لازم است.')
            self.verifier(previous, old[0], old[3])
            self.cancelled()
            self.client.rename(previous['id'], name)
            items.pop(old[2])
            current = dict(previous, name=name)
            items[name] = current
        return current

    def archive(self, job, relative, current, old):
        if not old or current['id'] != old[1] or not current.get('key'):
            raise self.error('فایل هم‌نام مقصد در فهرست محلی ثبت نشده؛ بازنویسی خودکار امن نیست.')
        self.verifier(current, old[0], old[3])
        parent = self.history_parent(job, relative, old[0])
        existing = self.listing(parent).get(relative.name)
        if existing and existing['id'] != current['id']:
            raise self.error('نسخهٔ تاریخچه از قبل موجود است؛ برای جلوگیری از تکرار، انتقال متوقف شد.')
        self.cancelled()
        self.client.move(current['id'], parent)
        self.listing(current['parent']).pop(current['name'], None)
        self.listing(parent)[relative.name] = dict(current, parent=parent)

    def history_parent(self, job, relative, digest):
        parent = self.folder(METADATA, self.folder(self.root, None))
        parent = self.folder('history', parent)
        parent = self.folder(job['id'], parent)
        parent = self.folder(hashlib.sha256(relative.as_posix().encode()).hexdigest(), parent)
        return self.folder(digest, parent)

    def restore_version(self, job, relative, digest, size, parent):
        owner = self.folder(self.root, None)
        for name in (METADATA, 'history', job['id'], hashlib.sha256(relative.as_posix().encode()).hexdigest(), digest):
            folder = self.listing(owner).get(name)
            if not folder:
                return None
            if folder.get('key'):
                raise self.error('مسیر تاریخچه با یک فایل تعارض دارد.')
            owner = folder['id']
        existing = self.listing(owner).get(relative.name)
        if not existing:
            return None
        if not existing.get('key'):
            raise self.error('نام فایل در تاریخچه با پوشه تعارض دارد.')
        self.verifier(existing, digest, size)
        self.cancelled()
        self.client.move(existing['id'], parent)
        self.listing(owner).pop(relative.name, None)
        restored = dict(existing, parent=parent)
        self.listing(parent)[relative.name] = restored
        return restored

    def manifests(self, job):
        parent = self.folder(METADATA, self.folder(self.root, None))
        parent = self.folder('manifests', parent)
        return self.folder(job['id'], parent)
