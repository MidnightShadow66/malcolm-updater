import io, json, sys, tempfile, time, unittest, urllib.error
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import release


class Response(io.BytesIO):
    def __init__(self, value, headers=None):
        super().__init__(json.dumps(value).encode())
        self.headers = headers or {}


class GithubCache(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        p = patch.object(release, 'cache_path', return_value=self.folder)
        p.start()
        self.addCleanup(p.stop)
        self.record = {
            'tag_name': 'v26.08.0',
            'assets': [{'name': 'malcolm-26.08.0-docker_install.zip', 'size': 1, 'digest': 'sha256:' + '1' * 64}],
        }

    def stale(self):
        with release.cached_state() as state:
            state['catalog']['fetched'] = time.time() - release.TTL - 1

    def limit(self, code=403):
        return urllib.error.HTTPError(
            release.API,
            code,
            'rate limit exceeded',
            {'X-RateLimit-Remaining': '0', 'X-RateLimit-Reset': str(int(time.time() + 600))},
            io.BytesIO(b'rate limit exceeded'),
        )

    def test_catalog_cache_and_resolve(self):
        with patch.object(release.urllib.request, 'urlopen', return_value=Response([self.record])) as call:
            self.assertEqual(release.available(), ['26.08.0'])
            result = release.available(details=True, report=True)
            self.assertTrue(result['cached'])
            self.assertFalse(result['stale'])
            self.assertEqual(release.resolve('26.08.0', 'malcolm', allow_registry=True)[0], '26.08.0')
            self.assertEqual(call.call_count, 1)

    def test_rate_limit_stale_and_backoff(self):
        with patch.object(release.urllib.request, 'urlopen', return_value=Response([self.record])):
            release.available()
        self.stale()
        with patch.object(release.urllib.request, 'urlopen', side_effect=self.limit()) as call:
            a = release.available(details=True, report=True)
            b = release.available(report=True)
            self.assertTrue(a['stale'])
            self.assertTrue(b['stale'])
            self.assertGreater(a['retry_at'], time.time())
            with self.assertRaises(release.GithubUnavailable):
                release.metadata('26.08.0', None)
            self.assertEqual(call.call_count, 1)

    def test_first_rate_limit(self):
        with patch.object(release.urllib.request, 'urlopen', side_effect=self.limit(429)) as call:
            for i in range(2):
                with self.assertRaisesRegex(release.GithubUnavailable, 'retry after'):
                    release.available()
            self.assertEqual(call.call_count, 1)

    def test_pagination_atomic(self):
        nexturl = release.API + '?per_page=100&page=2'
        with patch.object(
            release.urllib.request,
            'urlopen',
            side_effect=[Response([self.record], {'Link': f'<{nexturl}>; rel="next"'}), self.limit()],
        ):
            with self.assertRaises(release.GithubUnavailable):
                release.available()
        with release.cached_state() as state:
            self.assertNotIn('catalog', state)

    def test_metadata_cache(self):
        with patch.object(release.urllib.request, 'urlopen', return_value=Response(self.record)) as call:
            release.metadata('latest', None)
            release.metadata('26.08.0', None)
            self.assertEqual(call.call_count, 1)

    def test_offline_no_network(self):
        p = self.folder / '26.08.0'
        p.mkdir()
        (p / 'malcolm-26.08.0-docker_install.zip').touch()
        with patch.object(release.urllib.request, 'urlopen') as call:
            self.assertEqual(release.available(self.folder, report=True)['versions'], ['26.08.0'])
            call.assert_not_called()

    def test_other_403_not_rate_limit(self):
        err = urllib.error.HTTPError(release.API, 403, 'forbidden', {}, io.BytesIO(b'forbidden'))
        with patch.object(release.urllib.request, 'urlopen', side_effect=err):
            with self.assertRaisesRegex(release.GithubUnavailable, 'HTTP 403'):
                release.available()
        with release.cached_state() as state:
            self.assertNotIn('retry_at', state)

    def test_last_allowed_request(self):
        with patch.object(
            release.urllib.request,
            'urlopen',
            return_value=Response(
                [self.record], {'X-RateLimit-Remaining': '0', 'X-RateLimit-Reset': str(int(time.time() + 600))}
            ),
        ) as call:
            self.assertEqual(release.available(), ['26.08.0'])
            self.assertEqual(release.metadata('26.08.0', None)[0], '26.08.0')
            with self.assertRaises(release.GithubUnavailable):
                release.metadata('26.09.0', None)
            self.assertEqual(call.call_count, 1)
