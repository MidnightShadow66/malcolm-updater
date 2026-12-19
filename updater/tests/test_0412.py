import sys, tempfile, unittest, tarfile, zipfile, io, hashlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import application as app
import fleet
from unittest.mock import patch


class ComposePortTests(unittest.TestCase):
    def setup_files(self, tmp, upstream_port=None):
        root = Path(tmp) / 'current'
        work = Path(tmp) / 'work'
        new = work / 'extract' / 'Malcolm'
        baseline = work / 'baseline'
        for p in (root, new, baseline):
            p.mkdir(parents=True)

        def service(name, port, grace):
            base = f'  {name}:\n    image: ghcr.io/idaholab/malcolm/{name}:26.06.1\n    restart: "no"\n    ports:\n    - 127.0.0.1:{port}:{port}\n    volumes:\n    - /source:/target\n    healthcheck:\n      retries: 3\n'
            local = (
                base.replace(f'    ports:\n    - 127.0.0.1:{port}:{port}\n', '').replace(
                    'restart: "no"', 'restart: "always"'
                )
                + f'    ports:\n    - 0.0.0.0:{port}:{port}/tcp\n'
            )
            target = base.replace('26.06.1', '26.08.0') + f'    stop_grace_period: {grace}\n'
            if upstream_port and port == 5044:
                target = target.replace('127.0.0.1:5044:5044', upstream_port)
            return base, local, target

        a = service('logstash-oss', 5044, '2m')
        b = service('filebeat-oss', 5045, '30s')
        name = 'docker-compose.yml'
        texts = ['services:\n' + a[i] + b[i] for i in range(3)]
        for directory, text in zip((baseline, root, new), texts):
            (directory / name).write_text(text)
        return root, new, texts[1]

    def test_independent_insertions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, new, local = self.setup_files(tmp)
            app.check_compose_upgrade(root, new, '26.08.0')
            result = (new / 'docker-compose.yml').read_text()
            for item in (
                '0.0.0.0:5044:5044/tcp',
                '0.0.0.0:5045:5045/tcp',
                'stop_grace_period: 2m',
                'stop_grace_period: 30s',
            ):
                self.assertIn(item, result)
            self.assertEqual(result.count('restart: "always"'), 2)
            self.assertEqual((root / 'docker-compose.yml').read_text(), local)

    def test_real_port_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, new, local = self.setup_files(tmp, '127.0.0.1:5500:5044')
            with self.assertRaises(app.Abort):
                app.check_compose_upgrade(root, new, '26.08.0')
            self.assertEqual((root / 'docker-compose.yml').read_text(), local)

    def test_updater_env_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = Path(tmp) / 'old'
            new = Path(tmp) / 'new'
            for p in (old, new):
                (p / 'config').mkdir(parents=True)
            (old / 'config/updater-host.env').write_text('TLS_KEY=secret\n')
            report = Path(tmp) / 'report'
            app.show_env_diff(old, new, report)
            self.assertIn('Removed (0)', report.read_text())
            self.assertIn('= TLS_KEY [config/updater-host.env]', report.read_text())
            self.assertNotIn('secret', report.read_text())

    def test_preflight_validates_staged_zip_and_keeps_live_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, new, local = self.setup_files(tmp)
            directory = Path(tmp) / 'release'
            directory.mkdir()
            self.write_zip(directory, '26.06.1', (new.parent.parent / 'baseline/docker-compose.yml').read_text())
            self.write_zip(directory, '26.08.0', (new / 'docker-compose.yml').read_text())
            with patch.object(app, 'validate_staged_compose') as validation, patch.object(
                app, 'prepare_configuration_review'
            ) as migration:
                fleet.preflight_host_compose(directory, root, '26.06.1', '26.08.0')
                validation.assert_called_once()
                migration.assert_called_once()
            self.assertEqual((root / 'docker-compose.yml').read_text(), local)
            self.assertEqual(list(directory.glob('compose-preflight-*')), [])

    def test_preflight_preserves_conflict_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, new, local = self.setup_files(tmp, '127.0.0.1:5500:5044')
            directory = Path(tmp) / 'release'
            directory.mkdir()
            self.write_zip(directory, '26.06.1', (new.parent.parent / 'baseline/docker-compose.yml').read_text())
            self.write_zip(directory, '26.08.0', (new / 'docker-compose.yml').read_text())
            with self.assertRaises(app.Abort):
                fleet.preflight_host_compose(directory, root, '26.06.1', '26.08.0')
            self.assertEqual(len(list(directory.glob('docker-compose.yml-conflict-*.diff'))), 1)
            self.assertEqual((root / 'docker-compose.yml').read_text(), local)

    def write_zip(self, directory, version, text):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode='w:gz') as archive:
            member = tarfile.TarInfo('Malcolm/scripts')
            member.type = tarfile.DIRTYPE
            archive.addfile(member)
            data = text.encode()
            member = tarfile.TarInfo('Malcolm/docker-compose.yml')
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
        path = directory / f'malcolm-{version}-docker_install.zip'
        with zipfile.ZipFile(path, 'w') as archive:
            archive.writestr('application.tar.gz', buffer.getvalue())
        with (directory / 'SHA256SUMS').open('a') as manifest:
            manifest.write(hashlib.sha256(path.read_bytes()).hexdigest() + '  ' + path.name + '\n')
