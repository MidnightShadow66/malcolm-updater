"""Regression tests for separate evidence, final acceptance and redacted review."""

import copy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / 'scripts'))
import audit_review as ar
import runtime_validation as rv
import release_status as rs
import webserver


def public_plan():
    return {
        'schema': 2,
        'plan_id': 'a' * 64,
        'source_version': '26.08.0',
        'target_version': '26.10.0',
        'profile': 'malcolm',
        'status': 'PREPARED',
        'native_validation': {'status': 'MATCHED', 'passes': 2},
        'summary': {'PRESERVED': 1},
        'actions': [{'action': 'PRESERVED', 'file': 'config/example.env', 'key': 'SECRET'}],
        'relocations': [],
    }


class AuditReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.directory = self.root / '26.10.0/malcolm'
        self.audit = self.directory / 'config-audit-20261203-123000'
        self.audit.mkdir(parents=True)
        (self.audit / 'migration-plan.json').write_text(json.dumps(public_plan()))
        (self.audit / 'migration-plan.txt').write_text('PRESERVED: config/example.env:SECRET\n')
        (self.audit / 'env-verification-final.txt').write_text('CONFIGURATION AUDIT: PASSED\n')
        self.cache = patch.object(ar, 'cache_root', return_value=self.root)
        self.cache.start()
        self.addCleanup(self.cache.stop)

    def test_export_contains_only_allowlisted_value_free_reports(self):
        for name in (
            'migration-expectations.json',
            'settings-before.json',
            'export.log',
            'backup.tar.gz',
            'example.env',
        ):
            (self.audit / name).write_text('private-sentinel-value')
        result = ar.bundle('26.10.0')
        self.assertNotIn('private-sentinel-value', json.dumps(result))
        self.assertEqual(
            {f['name'] for f in result['files']},
            {'migration-plan.txt', 'migration-plan.json', 'env-verification-final.txt'},
        )
        self.assertTrue(all(len(item['sha256']) == 64 for item in result['files']))

    def test_plan_view_excludes_audit_and_private_expectations(self):
        self.assertEqual(len(ar.bundle('26.10.0', 'plan')['files']), 2)

    def test_private_json_cannot_be_mislabelled_as_public(self):
        public = public_plan()
        public['expected'] = {'SECRET': 'private-sentinel-value'}
        (self.audit / 'migration-plan.json').write_text(json.dumps(public))
        with self.assertRaisesRegex(ValueError, 'private or unknown'):
            ar.bundle('26.10.0')

    def test_nested_private_data_rejected(self):
        for change in (
            {'actions': [{'action': 'PRESERVED', 'value': 'private-sentinel-value'}]},
            {'relocations': [{'source': 'old', 'identity': {'secret': 'private-sentinel-value'}}]},
        ):
            public = public_plan()
            public.update(change)
            with self.assertRaises(ValueError):
                ar.validate_public_plan(public)

    def test_invalid_or_unvalidated_public_plan_rejected(self):
        for change in (
            {'schema': 1},
            {'plan_id': '../secret'},
            {'native_validation': {'status': 'SKIPPED', 'passes': 0}},
        ):
            public = public_plan()
            public.update(change)
            (self.audit / 'migration-plan.json').write_text(json.dumps(public))
            with self.assertRaises(ValueError):
                ar.bundle('26.10.0')

    def test_selected_release_must_match_public_plan(self):
        public = public_plan()
        public['target_version'] = '26.09.0'
        (self.audit / 'migration-plan.json').write_text(json.dumps(public))
        with self.assertRaisesRegex(ValueError, 'target does not match'):
            ar.bundle('26.10.0')

    def test_metadata_cannot_escape_selected_release(self):
        (self.directory / 'installation-report.json').write_text(json.dumps({'audit': str(self.root)}))
        with self.assertRaisesRegex(ValueError, 'outside'):
            ar.bundle('26.10.0')

    def test_metadata_symlink_rejected(self):
        other = self.root / 'elsewhere.json'
        other.write_text(json.dumps({'audit': str(self.audit)}))
        (self.directory / 'installation-report.json').symlink_to(other)
        with self.assertRaises(OSError):
            ar.bundle('26.10.0')

    def test_report_symlink_rejected(self):
        path = self.audit / 'env-verification-final.txt'
        path.unlink()
        path.symlink_to(self.root / 'private.env')
        with self.assertRaises(OSError):
            ar.bundle('26.10.0')

    def test_review_directory_symlink_rejected(self):
        link = self.directory / 'config-audit-999999'
        link.symlink_to(self.audit, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'Unsafe'):
            ar.bundle('26.10.0')

    def test_oversized_report_rejected(self):
        (self.audit / 'env-verification-final.txt').write_text('x' * (ar.MAX_REPORT_BYTES + 1))
        with self.assertRaisesRegex(ValueError, 'oversized'):
            ar.bundle('26.10.0')


class VerificationModeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.audit = self.directory / 'config-audit-test'
        self.audit.mkdir()
        self.backup = self.directory / 'pre-upgrade-config-test.tar.gz'
        self.old = {'target': '26.10.0', 'profile': 'malcolm', 'migration_verified': True, 'phase': 'STARTUP TIMEOUT'}
        (self.directory / 'installation-report.json').write_text(json.dumps(self.old))

    def invoke(self, **kwargs):
        return rv.run_verification(self.directory, 'malcolm', '26.10.0', self.directory, **kwargs)

    def context(self):
        return patch.object(
            rv, 'configuration_context', return_value=(copy.deepcopy(self.old), self.audit, self.backup, {})
        )

    def test_runtime_only_never_reads_configuration_or_changes_acceptance(self):
        original = (self.directory / 'installation-report.json').read_bytes()
        with patch.object(rv, 'verify') as runtime, patch.object(rv, 'configuration_context') as config, patch.object(
            rs, 'update'
        ) as status:
            self.invoke(mode='runtime')
        config.assert_not_called()
        status.assert_not_called()
        self.assertEqual(runtime.call_args.kwargs['report_name'], 'runtime-verification.json')
        self.assertEqual((self.directory / 'installation-report.json').read_bytes(), original)
        self.assertEqual(
            json.loads((self.directory / 'runtime-verification.json').read_text())['acceptance'], 'NOT ASSESSED'
        )

    def test_configuration_only_never_starts_or_queries_runtime(self):
        with self.context(), patch.object(rv, 'verify_configuration') as config, patch.object(
            rv, 'verify'
        ) as runtime, patch.object(rv, 'start') as start, patch.object(rs, 'update') as status:
            self.invoke(mode='configuration')
        config.assert_called_once()
        runtime.assert_not_called()
        start.assert_not_called()
        status.assert_not_called()

    def test_legacy_plan_error_blocks_full_verification(self):
        with patch.object(rv, 'configuration_context', side_effect=ValueError('Legacy plan')), patch.object(
            rv, 'verify'
        ) as runtime, patch.object(rs, 'update') as status:
            with self.assertRaisesRegex(ValueError, 'Legacy'):
                self.invoke()
        runtime.assert_not_called()
        status.assert_not_called()

    def test_unverified_migration_cannot_be_completed_from_healthy_runtime(self):
        self.old['migration_verified'] = False
        with self.context(), patch.object(rv, 'verify') as runtime:
            with self.assertRaisesRegex(ValueError, 'verified migration checkpoint'):
                self.invoke()
        runtime.assert_not_called()

    def test_configuration_failure_blocks_runtime_and_installation(self):
        with self.context(), patch.object(
            rv, 'verify_configuration', side_effect=ValueError('Configuration changed')
        ), patch.object(rv, 'verify') as runtime, patch.object(rs, 'update') as status:
            with self.assertRaisesRegex(ValueError, 'Configuration changed'):
                self.invoke()
        runtime.assert_not_called()
        self.assertFalse(any(call.args[1] == 'INSTALLED' for call in status.call_args_list))

    def test_post_runtime_configuration_drift_blocks_completion(self):
        with self.context(), patch.object(
            rv, 'verify_configuration', side_effect=[None, ValueError('Late drift')]
        ), patch.object(rv, 'compose', return_value='{}'), patch.object(rv, 'expected_services'), patch.object(
            rv, 'verify'
        ) as runtime, patch.object(
            rs, 'update'
        ) as status:
            with self.assertRaisesRegex(ValueError, 'Late drift'):
                self.invoke()
        runtime.assert_called_once()
        self.assertFalse(any(call.args[1] == 'INSTALLED' for call in status.call_args_list))

    def test_updater_restart_blocks_full_acceptance(self):
        import lifecycle

        self.old['updater_before'] = ['container-id', 'start-time', 0]
        with self.context(), patch.object(rv, 'verify_configuration'), patch.object(
            rv, 'compose', return_value='{}'
        ), patch.object(rv, 'expected_services'), patch.object(rv, 'verify'), patch.object(
            lifecycle, 'verify', side_effect=ValueError('Updater restarted')
        ), patch.object(
            rs, 'update'
        ) as status:
            with self.assertRaisesRegex(ValueError, 'Updater restarted'):
                self.invoke()
        self.assertFalse(any(call.args[1] == 'INSTALLED' for call in status.call_args_list))

    def test_retry_cannot_be_requested_for_partial_verification(self):
        with patch.object(rv, 'start') as start:
            for mode in ('configuration', 'runtime'):
                with self.assertRaisesRegex(ValueError, 'full installation'):
                    self.invoke(mode=mode, retry_start=True)
        start.assert_not_called()

    def test_historical_recovery_verifies_both_without_changing_acceptance(self):
        original = (self.directory / 'installation-report.json').read_bytes()
        state = {'verification_scope': 'configuration-only-recovery', 'plan_id': 'a' * 64}
        with patch.object(
            rv, 'configuration_context', return_value=(self.old, self.audit, self.backup, state)
        ), patch.object(rv, 'verify_configuration') as configuration, patch.object(
            rv, 'verify'
        ) as runtime, patch.object(
            rv, 'start'
        ) as start, patch.object(
            rs, 'update'
        ) as status:
            self.invoke()
        self.assertEqual(configuration.call_count, 2)
        self.assertEqual(runtime.call_args.kwargs['report_name'], 'recovery-verification.json')
        start.assert_not_called()
        status.assert_not_called()
        self.assertEqual((self.directory / 'installation-report.json').read_bytes(), original)
        result = json.loads((self.directory / 'recovery-verification.json').read_text())
        self.assertEqual(result['phase'], 'CONFIGURATION AND RUNTIME VERIFIED')
        self.assertEqual(result['acceptance'], 'HISTORICAL MIGRATION NOT ASSESSED')

    def test_historical_recovery_never_authorizes_restart(self):
        state = {'verification_scope': 'configuration-only-recovery', 'plan_id': 'a' * 64}
        with patch.object(
            rv, 'configuration_context', return_value=(self.old, self.audit, self.backup, state)
        ), patch.object(rv, 'start') as start:
            with self.assertRaisesRegex(ValueError, 'does not authorize Retry Start'):
                self.invoke(retry_start=True)
        start.assert_not_called()


class ReviewAuthenticationTests(unittest.TestCase):
    def test_audit_review_requires_both_session_and_origin_and_runs_unprivileged(self):
        # Exercise the actual HTTP parser and handler with an in-memory
        # transport. This is not a live socket, TLS or nginx integration test.
        class Transport:
            def __init__(self, request):
                self.input = io.BytesIO(request)
                self.output = io.BytesIO()

            def settimeout(self, _):
                pass

            def makefile(self, _mode, _buffering=None):
                return self.input

            def sendall(self, data):
                self.output.write(data)

        def request(token='', origin='https://malcolm.test'):
            body = json.dumps(
                {'args': ['audit-review'], 'input': json.dumps({'release': '26.10.0', 'kind': 'plan'})}
            ).encode()
            headers = (
                'POST /api HTTP/1.1\r\nHost: malcolm.test\r\n'
                f'Origin: {origin}\r\nX-Updater: 1\r\nX-Updater-Session: {token}\r\n'
                f'Content-Length: {len(body)}\r\nContent-Type: application/json\r\n\r\n'
            ).encode()
            transport = Transport(headers + body)
            webserver.Handler(transport, ('local', 0), None)
            return transport.output.getvalue()

        from types import SimpleNamespace

        with patch.object(webserver, 'sessions', {'valid': float('inf')}), patch.object(
            webserver, 'bridge_result', return_value=SimpleNamespace(returncode=0, stdout=b'{}')
        ) as bridge, patch.object(
            webserver, 'as_user', side_effect=lambda cmd, *a, **k: ['RUN-AS-INSTALLATION-USER', *cmd]
        ):
            self.assertIn(b'403', request().splitlines()[0])
            self.assertIn(b'403', request('valid', 'https://other.example').splitlines()[0])
            bridge.assert_not_called()
            output = request('valid')
            self.assertIn(b'200', output.splitlines()[0])
            self.assertTrue(output.endswith(b'{}'))
            command = bridge.call_args.args[1]
            # The worker is wrapped to run as the installation user (never as root).
            self.assertEqual(command[0], 'RUN-AS-INSTALLATION-USER')
            self.assertEqual(command[-1], '--web')
            self.assertTrue(command[-2].endswith('/scripts/audit_review.py'))
