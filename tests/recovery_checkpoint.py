#!/usr/bin/env python3
"""Exercise embedded rollback code with temporary files and simulated Docker."""
import hashlib
import json
import os
from pathlib import Path
import pathlib
import re
import shutil
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]

def embedded(file, name):
    text = (ROOT / 'src' / file).read_text()
    return re.search(r'(?:pub )?const ' + name + r': &str = r#"(.*?)"#;', text, re.S)[1]

class RollbackCheckpointTests(unittest.TestCase):
    def exercise(self, fail_health=False, dotenv_present=None, fail_connectivity=False):
        with tempfile.TemporaryDirectory(prefix='dockmin-rollback-test-') as folder:
            root = Path(folder)
            source = root / 'compose.yaml'
            source.write_text('configuration B')
            stack = dict(id='s', host_id='h', directory=folder,
                         project='test', files=['compose.yaml'])
            env = dict(os=os, json=json, pathlib=pathlib, hashlib=hashlib,
                       tempfile=tempfile, shutil=shutil, time=time,
                       data={'stack': stack})
            exec(embedded('remote.rs', 'COMMON'), env)
            exec(embedded('recovery.rs', 'FUNCTIONS'), env)
            env['remember_good_files'](overwrite=True)
            dotenv = root / '.env'
            dotenv.write_text('VERSION=current\n')
            saved = root / 'saved-A'
            saved.write_text('configuration A')
            def compose(args, *unused, **kwargs):
                if fail_health and args[0] == 'up':
                    raise RuntimeError('Simulated health failure')
                return SimpleNamespace(stdout='web-container'
                                       if args == ['ps', '--orphans=false', '-q'] else '')
            def execute(args):
                self.assertEqual(args, ['docker', 'inspect', 'web-container'])
                return SimpleNamespace(stdout=json.dumps([{
                    'Config': {'Labels': {'com.docker.compose.service': 'web'}},
                    'HostConfig': {'NetworkMode': 'test_default'},
                    'NetworkSettings': {'Networks': {'test_default': {
                        'EndpointID': '' if fail_connectivity else 'web-endpoint',
                    }}},
                }]))
            env['compose'] = compose
            env['execute'] = execute
            env['ensure_checkpoint_images'] = lambda point: None
            point = dict(files=[dict(backup=str(saved), path=str(source),
                         sha256=env['digest'](saved.read_bytes()))],
                         images={}, running=['web'])
            if dotenv_present is not None:
                point['dotenv_present'] = dotenv_present
            if fail_health:
                with self.assertRaisesRegex(RuntimeError, 'health failure'):
                    env['restore_checkpoint'](point)
            elif fail_connectivity:
                with self.assertRaisesRegex(RuntimeError, 'web.*no Docker network endpoint'):
                    env['restore_checkpoint'](point)
            else:
                env['restore_checkpoint'](point)
            env['checkpoint_root'] = lambda: root / 'points'
            next_point = env['save_checkpoint']('next', require_containers=False)
            self.assertEqual(source.read_text(), 'configuration A')
            self.assertEqual(dotenv.exists(), dotenv_present is not False)
            self.assertEqual(Path(next_point['files'][0]['backup']).read_text(),
                             'configuration B' if fail_health or fail_connectivity else 'configuration A')

    def test_successful_rollback_updates_next_checkpoint(self):
        self.exercise()

    def test_failed_rollback_does_not_mark_configuration_good(self):
        self.exercise(fail_health=True)

    def test_rollback_does_not_mark_detached_service_as_ready(self):
        self.exercise(fail_connectivity=True)

    def test_rollback_removes_dotenv_if_checkpoint_records_absence(self):
        self.exercise(dotenv_present=False)

    def test_partial_stop_recovers_previously_running_services(self):
        for operation in ['BACKUP', 'RESTORE']:
            with self.subTest(operation=operation):
                running = ['db', 'web']
                calls = []
                def compose(args):
                    calls.append(args)
                    if args[0] == 'stop':
                        running.remove('db')
                        raise RuntimeError('partial stop')
                    running.extend(args[1:])
                env = {}
                exec(embedded('stack_data.rs', 'FUNCTIONS'), env)
                env.update(sys=sys, compose=compose, running_services=lambda: running.copy(),
                           ensure_helper=lambda: None, select_mounts=lambda ids: [],
                           verify_backup=lambda ident: (None, {'mounts': []}),
                           data={'mount_ids': [], 'backup_id': 'test', 'configuration': False})
                with self.assertRaisesRegex(RuntimeError, 'partial stop'):
                    exec(embedded('stack_data.rs', operation), env)
                self.assertEqual(calls, [['stop', 'db', 'web'], ['start', 'db']])
                self.assertCountEqual(running, ['db', 'web'])

if __name__ == '__main__':
    unittest.main()
