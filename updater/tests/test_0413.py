import json, os, stat, sys, tempfile, threading, time, unittest
from pathlib import Path
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / 'scripts'))
import permissions, runtime_validation as rv, web_questions as q, webserver

REF = 'ghcr.io/idaholab/malcolm/logstash-oss:26.08.0'


def container(service='logstash', ref=REF, image='sha256:one', health='healthy', running=True, hc=None):
    return dict(
        Name='/malcolm-' + service + '-1',
        Image=image,
        Config=dict(
            Image=ref,
            Labels={'com.docker.compose.service': service},
            Healthcheck=(
                hc
                if hc is not None
                else {
                    'Test': ['CMD', 'test'],
                    'StartPeriod': 600_000_000_000,
                    'Interval': 30_000_000_000,
                    'Timeout': 15_000_000_000,
                    'Retries': 3,
                }
            ),
        ),
        State=dict(Running=running, Health={'Status': health} if health else {}),
    )


class RuntimeTests(unittest.TestCase):
    def test_profile_and_replicas(self):
        data = {
            'services': {
                'logstash': {'profiles': ['malcolm'], 'image': REF},
                'other': {'profiles': ['hedgehog'], 'image': REF},
                'custom': {'image': 'custom:test', 'scale': 2},
                'disabled': {'image': 'sample:1', 'scale': 0},
            }
        }
        self.assertEqual(
            rv.expected_services(data, 'malcolm', '26.08.0'), {'logstash': (REF, 1), 'custom': ('custom:test', 2)}
        )

    def test_target_mismatch(self):
        with self.assertRaises(ValueError):
            rv.expected_services({'services': {'logstash': {'image': REF}}}, 'malcolm', '26.10.0')

    def test_correct_runtime(self):
        self.assertTrue(rv.assess({'logstash': (REF, 1)}, [container()], {REF: 'sha256:one'})[0]['ok'])

    def test_wrong_digest_rejected(self):
        self.assertEqual(
            rv.assess({'logstash': (REF, 1)}, [container(image='sha256:wrong')], {REF: 'sha256:one'})[0]['status'],
            'WRONG IMAGE',
        )

    def test_missing_and_duplicate(self):
        for rows in ([], [container(), container()]):
            self.assertFalse(rv.assess({'logstash': (REF, 1)}, rows, {REF: 'sha256:one'})[0]['ok'])

    def test_starting_and_stopped(self):
        for c in (
            container(health='starting'),
            container(running=False),
            container(health='unhealthy'),
            container(health=None),
        ):
            self.assertFalse(rv.assess({'logstash': (REF, 1)}, [c], {REF: 'sha256:one'})[0]['ok'])

    def test_no_healthcheck(self):
        self.assertEqual(
            rv.assess({'logstash': (REF, 1)}, [container(health=None, hc={'Test': ['NONE']})], {REF: 'sha256:one'})[0][
                'status'
            ],
            'RUNNING (NO HEALTHCHECK)',
        )

    def test_budget(self):
        self.assertEqual(rv.health_budget(container()), 735)

    def test_report_and_health_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(
                rv, 'compose', return_value=json.dumps({'services': {'logstash': {'image': REF}}})
            ), patch.object(rv, 'command', return_value='sha256:one'), patch.object(
                rv, 'inspect_state', side_effect=[[container(health='starting')], [container()]]
            ), patch.object(
                rv, 'logstash_probe', return_value={'ok': True, 'pipelines': ['malcolm-input', 'malcolm-output']}
            ), patch.object(
                rv.time, 'sleep'
            ):
                rv.checkpoint(root, 'CONFIGURATION MIGRATED', migration_verified=True)
                rv.verify(root, 'malcolm', '26.08.0', root)
            out = json.loads((root / 'installation-report.json').read_text())
            self.assertTrue(out['migration_verified'])
            self.assertEqual(out['phase'], 'RUNTIME VERIFIED')
            self.assertEqual(out['healthy'], 1)

    def test_timeout_checkpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(
                rv, 'compose', return_value=json.dumps({'services': {'logstash': {'image': REF}}})
            ), patch.object(rv, 'command', return_value='sha256:one'), patch.object(
                rv,
                'inspect_state',
                return_value=[
                    container(
                        health='starting',
                        hc={
                            'Test': ['CMD', 'test'],
                            'StartPeriod': 0,
                            'Interval': 1_000_000_000,
                            'Timeout': 1_000_000_000,
                            'Retries': 1,
                        },
                    )
                ],
            ), patch.object(
                rv.time, 'monotonic', side_effect=[0, 31]
            ):
                with self.assertRaises(RuntimeError):
                    rv.verify(root, 'malcolm', '26.08.0', root, 30)
            self.assertEqual(json.loads((root / 'installation-report.json').read_text())['phase'], 'STARTUP TIMEOUT')

    def test_quiet_start(self):
        with patch.object(rv.subprocess, 'run') as run:
            rv.start(Path('/example'))
            self.assertEqual(run.call_args.args[0], ['/example/scripts/start', '--quiet'])
            self.assertEqual(run.call_args.kwargs['stdin'], rv.subprocess.DEVNULL)


class DecisionTests(unittest.TestCase):
    def test_validate_only_structured_answers(self):
        question = {'kind': 'selection', 'choices': ['s1', 's2']}
        self.assertEqual(q.validate(question, 'continue', [2, 1]), '1,2')
        for value in ([], [3], [1, 1], ['1'], [{}]):
            with self.assertRaises(ValueError):
                q.validate(question, 'continue', value)
        self.assertEqual(q.validate(question, 'abort'), q.ABORT)
        for value in ('host\ncommand', '-o ProxyCommand=foo', 'https://foo'):
            with self.assertRaises(ValueError):
                q.validate({'kind': 'endpoint'}, 'continue', value)

    def test_pending_decision_survives_polling(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'MALCOLM_UPDATER_QUESTION_DIR': tmp}):
            directory = Path(tmp)
            result = []
            errors = []

            def worker():
                try:
                    result.append(q.ask('selection', 'Select sensors', 'Select targets', ['s1', 's2']))
                except Exception as exc:
                    errors.append(exc)

            thread = threading.Thread(target=worker, daemon=True)
            thread.start()
            for _ in range(100):
                question = q.pending(directory)
                if question:
                    break
                time.sleep(0.01)
            self.assertIsNotNone(question)
            self.assertEqual(q.pending(directory), question)
            q.write_json(
                directory / ('answer-' + question['id'] + '.json'),
                {'id': question['id'], 'action': 'continue', 'value': [2]},
            )
            thread.join(3)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual(result, ['2'])
            self.assertIsNone(q.pending(directory))

    def test_symlink_question_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            target = directory / 'other'
            target.write_text('{}')
            (directory / 'question.json').symlink_to(target)
            self.assertIsNone(q.pending(directory))

    def test_no_raw_input_api(self):
        self.assertNotIn('input', webserver.WRITE)
        self.assertNotIn('interrupt', webserver.WRITE)
        self.assertIn('decision', webserver.WRITE)
        self.assertNotIn('decision', webserver.READ)
        html = (BASE / 'web/index.html').read_text()
        self.assertNotIn('id="reply"', html)
        self.assertNotIn('id="answer"', html)
        self.assertIn('<dialog id="decision-dialog"', html)
        self.assertIn('lang="en"', html)


@unittest.skipUnless(os.geteuid() == 0, 'ownership test requires root')
class PermissionTests(unittest.TestCase):
    def test_only_updater_files_repaired(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / 'config'
            config.mkdir()
            os.chown(root, 12345, 12345)
            os.chown(config, 12345, 12345)
            updater = config / 'updater-host.env'
            updater.write_text('PORT=8448\n')
            updater.chmod(0o644)
            other = config / 'other.env'
            other.write_text('test\n')
            other.chmod(0o644)
            permissions.repair_updater_env(root)
            self.assertEqual(updater.stat().st_uid, 12345)
            self.assertEqual(stat.S_IMODE(updater.stat().st_mode), 0o600)
            self.assertEqual(updater.read_text(), 'PORT=8448\n')
            self.assertEqual(other.stat().st_uid, 0)

    def test_symlink_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / 'config'
            config.mkdir()
            os.chown(root, 12345, 12345)
            os.chown(config, 12345, 12345)
            other = root / 'target'
            other.write_text('safe')
            (config / 'updater-client.env').symlink_to(other)
            with self.assertRaises(OSError):
                permissions.repair_updater_env(root)
            self.assertEqual(other.stat().st_uid, 0)


if __name__ == '__main__':
    unittest.main()
