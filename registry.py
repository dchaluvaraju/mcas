"""Single-host registry. SQLite publishes complete Git versions atomically."""
import json
import time
import re
import sqlite3
import subprocess
from pathlib import Path


class Registry:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(exist_ok=True)
        self.db = sqlite3.connect(self.root / 'catalog.db', isolation_level=None)
        self.db.executescript("""
            CREATE VIRTUAL TABLE IF NOT EXISTS catalog USING fts5(name, description, revision UNINDEXED);
            CREATE TABLE IF NOT EXISTS versions(name, revision, PRIMARY KEY(name, revision));
            CREATE TABLE IF NOT EXISTS feedback(agent, revision, success, PRIMARY KEY(agent, revision));
            CREATE TABLE IF NOT EXISTS stars(agent, revision, PRIMARY KEY(agent, revision));
            CREATE TABLE IF NOT EXISTS claims(name PRIMARY KEY, agent, expires);
        """)

    def git(self, name, *args, data=None):
        if not re.fullmatch('[a-z][a-z0-9_-]{0,63}', name):
            raise ValueError('invalid tool name')
        repo = self.root / (name + '.git')
        if not repo.exists():
            subprocess.run(['git', 'init', '-q', '--bare', repo], check=True)
        return subprocess.run(['git', '--git-dir', repo, '-c', 'user.name=MCas',
                               '-c', 'user.email=demo@example.invalid', *args],
                              input=data, text=True, capture_output=True, check=True).stdout

    def publish(self, name, description, source, parent=None, dependencies=None):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row = self.db.execute('SELECT revision FROM catalog WHERE name=?', (name,)).fetchone()
            if parent != (row[0] if row else None):
                raise ValueError('stale parent')
            files = {'helper.py': source, 'manifest.json': json.dumps({'description': description,
                     'entrypoint': 'index(sources)', 'dependencies': dependencies or [], 'runtime': 'python3'})}
            entries = []
            for filename, body in files.items():
                blob = self.git(name, 'hash-object', '-w', '--stdin', data=body).strip()
                entries.append(f'100644 blob {blob}\t{filename}\n')
            tree = self.git(name, 'mktree', data=''.join(entries)).strip()
            rev = self.git(name, 'commit-tree', tree, *(['-p', parent] if parent else []), '-m', description).strip()
            self.git(name, 'update-ref', 'refs/versions/' + rev, rev)
            self.db.execute('DELETE FROM catalog WHERE name=?', (name,))
            self.db.execute('INSERT INTO catalog VALUES (?,?,?)', (name, description, rev))
            self.db.execute('INSERT INTO versions VALUES (?,?)', (name, rev))
            self.db.commit()
            return rev
        except BaseException:
            self.db.rollback()
            raise

    def search(self, query):
        terms = re.findall('[a-z0-9]+', query.lower())
        if not terms:
            return []
        rows = self.db.execute('SELECT name,description,revision FROM catalog WHERE catalog MATCH ? ORDER BY rank',
                               (' OR '.join('"'+t+'"' for t in terms),))
        return [dict(name=n, description=d, revision=r) for n,d,r in rows]

    def read(self, name, revision, filename):
        if not self.db.execute('SELECT 1 FROM versions WHERE name=? AND revision=?', (name, revision)).fetchone():
            raise ValueError('unknown version')
        return self.git(name, 'show', revision + ':' + filename)

    def acquire(self, name, revision):
        manifest = json.loads(self.read(name, revision, "manifest.json"))
        if manifest["dependencies"]:
            raise ValueError("only the standard library is provisioned")
        return self.read(name, revision, "helper.py")

    def feedback(self, agent, revision, success, star=False):
        if not self.db.execute("SELECT 1 FROM versions WHERE revision=?", (revision,)).fetchone():
            raise ValueError("unknown version")
        if star:
            self.db.execute("INSERT OR IGNORE INTO stars VALUES (?,?)", (agent,revision))
        self.db.execute('INSERT OR REPLACE INTO feedback VALUES (?,?,?)', (agent, revision, int(success)))

    def claim(self, name, agent):
        now = int(time.time())
        row = self.db.execute("""
            INSERT INTO claims VALUES(?,?,?)
            ON CONFLICT(name) DO UPDATE SET agent=excluded.agent, expires=excluded.expires
            WHERE claims.expires<=? OR claims.agent=excluded.agent
        """, (name, agent, now+600, now))
        return bool(row.rowcount)

    def renew(self, name, agent):
        now = int(time.time())
        return bool(self.db.execute('UPDATE claims SET expires=? WHERE name=? AND agent=? AND expires>?',
                                    (now+600,name,agent,now)).rowcount)

    def release(self, name, agent):
        return bool(self.db.execute('DELETE FROM claims WHERE name=? AND agent=?',(name,agent)).rowcount)
