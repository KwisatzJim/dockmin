#!/usr/bin/env python3
"""Exercise deployment readiness using the embedded script and fake Docker state."""

from contextlib import redirect_stdout
import io
import json
import pathlib
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from recovery_checkpoint import embedded


class ComposeReadinessTests(unittest.TestCase):
    def exercise(self, *, detached=False, missing_port=False, repair=False, pull=True,
                 auto_rollback=False, check_only=False, requested_port='8080',
                 published_port='8080'):
        requested_binding = {'HostIp': '100.64.0.2', 'HostPort': requested_port}
        actual_binding = {'HostIp': '100.64.0.2', 'HostPort': published_port}
        config = {
            'name': 'searxng',
            'services': {
                'core': {
                    'image': 'searxng/searxng:latest',
                    'networks': {'default': None},
                    'ports': [{'host_ip': '100.64.0.2', 'published': requested_port,
                               'target': 8080, 'protocol': 'tcp'}],
                },
                'valkey': {'image': 'valkey/valkey:9-alpine', 'networks': {'default': None}},
            },
            'networks': {'default': {'name': 'searxng_default'}},
        }

        def container(service, address):
            endpoint = {'IPAddress': address, 'GlobalIPv6Address': '', 'EndpointID': address}
            return {
                'Id': f'{service}-container',
                'Name': f'/searxng-{service}-1',
                'Config': {'Labels': {'com.docker.compose.service': service}},
                'Image': f'{service}-current',
                'State': {'Running': True, 'Status': 'running'},
                'HostConfig': {'NetworkMode': 'searxng_default', 'PortBindings': {}},
                'NetworkSettings': {
                    'Networks': {'searxng_default': endpoint},
                    'Ports': {'6379/tcp': None} if service == 'valkey' else {},
                },
            }

        core = container('core', '172.20.0.3')
        valkey = container('valkey', '172.20.0.2')
        core['HostConfig']['PortBindings'] = {'8080/tcp': [requested_binding]}
        if detached:
            core['NetworkSettings']['Networks']['searxng_default'] = {
                'IPAddress': '', 'GlobalIPv6Address': '', 'EndpointID': '',
            }
        if missing_port:
            core['NetworkSettings']['Ports'] = None
        elif not detached:
            core['NetworkSettings']['Ports'] = {'8080/tcp': [actual_binding]}
        calls, remembered, restored = [], [], []

        def compose(args, files=None):
            calls.append(args)
            if args[0] == 'config':
                return SimpleNamespace(stdout=json.dumps(config) if '--format' in args else '')
            if args[0] == 'ps':
                return SimpleNamespace(stdout='core-container\nvalkey-container\n')
            if args[0] in ('pull', 'up'):
                if '--force-recreate' in args and repair:
                    core['NetworkSettings'] = container('core', '172.20.0.4')['NetworkSettings']
                    core['NetworkSettings']['Ports'] = {'8080/tcp': [actual_binding]}
                return SimpleNamespace(stdout='')
            raise AssertionError(f'Unexpected Compose invocation {args!r}')

        def execute(args, **kwargs):
            if args[:2] == ['docker', 'inspect']:
                containers = {entry['Id']: entry for entry in (core, valkey)}
                output = [containers[ident] for ident in args[2:]]
            elif args[:3] == ['docker', 'image', 'inspect']:
                image = next(service for service, v in config['services'].items() if v['image'] == args[-1])
                output = [{'Id': f'{image}-current'}]
            else:
                raise AssertionError(f'Unexpected Docker invocation {args!r}')
            return SimpleNamespace(stdout=json.dumps(output), returncode=0)

        with TemporaryDirectory(prefix='dockmin-readiness-') as directory:
            context = dict(
                json=json, pathlib=pathlib, s={'directory': directory},
                data={'snapshot': 'test', 'pull': pull, 'health_timeout': 10,
                      'auto_rollback': auto_rollback},
                compose=compose, execute=execute, sources=lambda: [],
                save_checkpoint=lambda *a, **kw: {'images': {'core': {}}},
                public_checkpoint=lambda point: point,
                remember_good_files=lambda **kw: remembered.append(True),
                restore_checkpoint=lambda point: restored.append(True),
            )
            # Load the real helpers, then substitute Docker and checkpoint I/O.
            helpers = {}
            exec(embedded('recovery.rs', 'FUNCTIONS'), helpers)
            helpers.update(context)
            error = None
            with redirect_stdout(io.StringIO()) as printed:
                try:
                    if check_only:
                        helpers['verify_networks']()
                    else:
                        exec(embedded('recovery.rs', 'UPDATE'), helpers)
                except RuntimeError as failure:
                    error = str(failure)
            return calls, remembered, restored, printed.getvalue(), error

    def test_restart_detects_previously_running_service_disappearing(self):
        source = (pathlib.Path(__file__).resolve().parents[1] / 'src/ssh.rs').read_text()
        restart = source.split('r#"{}\n', 1)[1].split('"#,', 1)[0]
        calls = []

        def compose(args):
            calls.append(args)
            if args == ['ps', '--orphans=false', '--status', 'running', '--services']:
                return SimpleNamespace(stdout='core\n')
            if args in (['restart'], ['ps', '--orphans=false', '-q']):
                return SimpleNamespace(stdout='')
            self.fail(args)

        context = dict(compose=compose, data={'args': ['restart']})
        exec(embedded('recovery.rs', 'FUNCTIONS'), context)
        with redirect_stdout(io.StringIO()), self.assertRaisesRegex(RuntimeError, 'core .*no longer running'):
            exec(restart, context)
        self.assertEqual(calls.count(['restart']), 1)

    def test_reports_success_when_both_services_are_ready(self):
        calls, remembered, _, output, error = self.exercise()
        self.assertIsNone(error)
        self.assertTrue(remembered)
        self.assertIn('Stack deployment succeeded.', output)
        self.assertFalse(any('--force-recreate' in args for args in calls))

    def test_does_not_report_success_when_running_core_is_detached(self):
        calls, remembered, _, output, error = self.exercise(detached=True)
        self.assertEqual(sum('--force-recreate' in args for args in calls), 1)
        self.assertIsNotNone(error)
        self.assertIn('core', error)
        self.assertFalse(remembered)
        self.assertNotIn('Stack deployment succeeded.', output)

    def test_repairs_only_core_when_network_attachment_is_missing(self):
        calls, remembered, _, output, error = self.exercise(detached=True, repair=True)
        self.assertIsNone(error)
        recreate = [args for args in calls if '--force-recreate' in args]
        self.assertEqual(len(recreate), 1)
        self.assertIn('--no-deps', recreate[0])
        self.assertIn('--wait', recreate[0])
        self.assertEqual(recreate[0][-1], 'core')
        self.assertNotIn('valkey', recreate[0])
        self.assertTrue(remembered)
        self.assertIn('Stack deployment succeeded.', output)

    def test_missing_requested_port_triggers_automatic_rollback_on_failure(self):
        _, remembered, restored, output, error = self.exercise(missing_port=True, auto_rollback=True)
        self.assertIsNotNone(error)
        self.assertIn('core', error)
        self.assertFalse(remembered)
        self.assertTrue(restored)
        self.assertNotIn('Stack deployment succeeded.', output)

    def test_config_deploy_checks_connectivity_without_pulling_images(self):
        calls, remembered, _, output, error = self.exercise(detached=True, pull=False)
        self.assertIsNotNone(error)
        self.assertFalse(remembered)
        self.assertNotIn(['pull'], calls)
        self.assertNotIn('Stack deployment succeeded.', output)

    def test_check_only_reports_detached_service_without_recreating(self):
        calls, _, _, _, error = self.exercise(detached=True, check_only=True)
        self.assertIn('core', error)
        self.assertEqual(calls, [['ps', '--orphans=false', '-q']])

    def test_accepts_allocated_port_in_requested_range(self):
        for published in ('8080', '8081', '8082'):
            with self.subTest(published=published):
                _, _, _, _, error = self.exercise(requested_port='8080-8082',
                                                  published_port=published, check_only=True)
                self.assertIsNone(error)

    def test_rejects_port_outside_requested_range(self):
        _, _, _, _, error = self.exercise(requested_port='8080-8082', published_port='8083',
                                          check_only=True)
        self.assertIn('missing published port 8080/tcp', error)

    def test_accepts_dynamic_port_allocation(self):
        for requested in ('', '0'):
            with self.subTest(requested=requested):
                _, _, _, _, error = self.exercise(requested_port=requested,
                                                  published_port='49153', check_only=True)
                self.assertIsNone(error)


if __name__ == '__main__':
    unittest.main()
