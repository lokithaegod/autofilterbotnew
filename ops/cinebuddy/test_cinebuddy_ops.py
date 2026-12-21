"""Offline integration tests. Set PATH to include mongod + mongorestore for full coverage."""
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess as sp
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch, Mock
from pymongo import MongoClient
import cinebuddy_ops as ops


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name).resolve()
        self.app = self.tmp/'app'
        self.app.mkdir()
        self.out = self.tmp/'out'
        self.out.mkdir()
        for obj in (patch.object(ops, 'APP', self.app), patch.object(ops, 'OUT', self.out)):
            obj.start()
            self.addCleanup(obj.stop)

    def test_no_duplicate_when_python_running(self):
        (self.app/'bot.py').write_text('import time; time.sleep(60)')
        child = sp.Popen([sys.executable, '-u', 'bot.py'], cwd=self.app)
        try:
            self.assertEqual(ops.running_bot(), child.pid)
            with patch.object(ops.time, 'sleep', side_effect=lambda _: (child.terminate(), child.wait())), \
                    patch.object(ops.os, 'execv') as execute:
                ops.supervise()
                execute.assert_not_called()
                ops.supervise()
                execute.assert_called_once()
        finally:
            child.terminate()
            child.wait()

    def test_split_and_recipient_checks(self):
        sample = self.tmp/'data.gpg'
        sample.write_bytes(b'onepart')
        cfg = {'OWNER': '123', 'BOT_TOKEN': '100:test'}
        with patch('requests.Session') as http, patch.object(ops, 'PART', 4), patch('time.sleep'):
            post = http.return_value.__enter__.return_value.post
            for bad in ('-100123', '0', '@public', '123 567'):
                with self.assertRaises(ValueError):
                    ops.send_owner(dict(cfg, OWNER=bad), sample)
            post.assert_not_called()
            def reply(*args, **kw):
                self.assertEqual(kw['data']['chat_id'], '123')
                self.assertFalse(kw['allow_redirects'])
                r = Mock(status_code=200)
                size = len(kw['files']['document'][1])
                r.json.return_value = {'ok': True, 'result': {
                    'chat': {'id': 123, 'type': 'private'}, 'document': {'file_size': size}}}
                return r
            post.side_effect = reply
            ops.send_owner(cfg, sample)
            self.assertEqual(b''.join(c.kwargs['files']['document'][1] for c in post.call_args_list),
                             sample.read_bytes())
            post.side_effect = None
            post.return_value.status_code = 429
            with self.assertRaises(RuntimeError):
                ops.send_owner(cfg, sample)

    @unittest.skipUnless(shutil.which('mongod') and shutil.which('mongorestore'), 'Needs MongoDB tools')
    def test_backup_restore(self):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        data = self.tmp/'db'
        data.mkdir()
        server = sp.Popen(['mongod', '--bind_ip', '127.0.0.1', '--port', str(port),
                           '--dbpath', str(data), '--logpath', str(self.tmp/'db.log')], stdout=sp.DEVNULL)
        self.addCleanup(server.wait, 15)
        self.addCleanup(server.terminate)
        uri = f'mongodb://127.0.0.1:{port}'
        client = MongoClient(uri, serverSelectionTimeoutMS=8000)
        self.addCleanup(client.close)
        client.admin.command('ping')
        db = client.MergeBot
        db.users.insert_one({'name': 'CineBuddy', 'raw': b'\x00\xff'})
        db.users.create_index('name', unique=True)
        db.channel_mux_posts.insert_many([{'post': i} for i in range(260)])
        db.create_collection('empty')
        (self.app/'config.env').write_text(f'DATABASE_URL={uri}\nOWNER=123\nBOT_TOKEN=100:test\n')
        (self.app/'bot.py').write_text('# test')
        (self.app/'downloads').mkdir()
        (self.app/'downloads'/'video.mp4').write_text('skip')
        (self.app/'mergebotlog.txt.1').write_text('skip')
        sp.run(['git','init','-q'], cwd=self.app, check=True)
        sp.run(['git','-c','user.name=Test','-c','user.email=test@example.org',
                'commit','-qm','init','--allow-empty'], cwd=self.app, check=True)
        session = sqlite3.connect(self.app/'merge-bot.session')
        self.addCleanup(session.close)
        session.execute('PRAGMA journal_mode=WAL')
        session.execute('CREATE TABLE sessions (auth_key BLOB)')
        session.execute('INSERT INTO sessions VALUES (?)', (b'test',))
        session.commit()
        key = self.tmp/'passphrase'
        key.write_bytes(os.urandom(32).hex().encode()+b'\n')
        with patch.dict(os.environ, CREDENTIALS_DIRECTORY=str(self.tmp)), \
                patch.object(ops,'send_owner') as send:
            ops.backup()
            send.assert_called_once()
        archive = self.tmp/'restore.tar.gz'
        with tempfile.TemporaryDirectory() as home:
            sp.run(['gpg','--homedir',home,'--batch','--pinentry-mode','loopback','--passphrase-file',
                    str(key), '-o',str(archive),'-d',str(send.call_args.args[1])],check=True)
        dest = self.tmp/'restore'
        with tarfile.open(archive) as tar:
            tar.extractall(dest, filter='data')
        self.assertFalse((dest/'app/downloads').exists())
        self.assertFalse((dest/'app/mergebotlog.txt.1').exists())
        self.assertFalse((dest/'app/.git').exists())
        self.assertEqual((dest/'app/config.env').read_bytes(), (self.app/'config.env').read_bytes())
        recovered = sqlite3.connect(dest/'app/merge-bot.session')
        self.addCleanup(recovered.close)
        self.assertEqual(recovered.execute('SELECT * FROM sessions').fetchone(), (b'test',))
        sp.run(['mongorestore','--uri',uri,'--nsFrom=MergeBot.*','--nsTo=Restored.*',
                '--stopOnError',str(dest/'dump')],check=True)
        self.assertEqual(list(db.users.find()), list(client.Restored.users.find()))
        self.assertTrue(client.Restored.users.index_information()['name_1']['unique'])
        self.assertIn('empty',client.Restored.list_collection_names())
        self.assertEqual(client.Restored.channel_mux_posts.count_documents({}),260)


if __name__ == '__main__':
    unittest.main()
