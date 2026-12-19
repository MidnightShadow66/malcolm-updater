import sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import registry_builder as rb


class DigestCompatibility(unittest.TestCase):
    def setUp(self):
        manifest = 'sha256:79325c81ea4b874a13b1f5391b5e0f628fb6579247137f779d86f594c489b238'
        config = 'sha256:9d9ba61dab35dfd606c3f929881d7fb5931e2e8c8e06598c13abb981ee195f02'
        self.item = dict(
            manifest=manifest, config=config, index=manifest, pinned='ghcr.io/idaholab/malcolm/api@' + manifest
        )
        self.info = dict(
            Id=manifest,
            Os='linux',
            Architecture='amd64',
            RepoDigests=[self.item['pinned']],
            Descriptor=dict(
                digest=manifest, mediaType='application/vnd.docker.distribution.manifest.v2+json', size=3665
            ),
        )

    def test_reported_docker_29(self):
        self.assertTrue(rb.valid(self.info, self.item))

    def test_classic(self):
        self.assertTrue(rb.valid(dict(Id=self.item['config'], Os='linux', Architecture='amd64'), self.item))

    def test_wrong_platform(self):
        self.assertFalse(rb.valid(dict(self.info, Architecture='arm64'), self.item))

    def test_wrong_repository(self):
        self.assertFalse(rb.valid(dict(self.info, RepoDigests=['other@' + self.item['manifest']]), self.item))

    def test_wrong_descriptor(self):
        self.assertFalse(
            rb.valid(dict(self.info, Descriptor=dict(self.info['Descriptor'], digest='sha256:' + 'a' * 64)), self.item)
        )

    def test_missing_descriptor(self):
        self.assertFalse(rb.valid(dict(self.info, Descriptor=None), self.item))

    def test_index_not_manifest(self):
        self.assertFalse(
            rb.valid(dict(self.info, Id='sha256:' + 'b' * 64), dict(self.item, index='sha256:' + 'b' * 64))
        )

    def test_oci_manifest(self):
        self.assertTrue(
            rb.valid(
                dict(
                    self.info,
                    Descriptor=dict(self.info['Descriptor'], mediaType='application/vnd.oci.image.manifest.v1+json'),
                ),
                self.item,
            )
        )
