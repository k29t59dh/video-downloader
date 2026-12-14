"""Tests for automatic license collection; no network required."""
import hashlib
import io
import json
import sys
import tarfile
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))
import collect_licenses as collector


class FakeDistribution:
    version = '2.0'

    def __init__(self, root, metadata_version='2.4', declared=()):
        self.root = root
        self.metadata = Message()
        self.metadata['Name'] = 'test-package'
        self.metadata['Metadata-Version'] = metadata_version
        for name in declared:
            self.metadata['License-File'] = name
        self.files = []
        self.add('test_package-2.0.dist-info/METADATA', b'Metadata')

    def add(self, filename, contents):
        p = self.root / filename
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(contents)
        self.files.append(Path(filename))

    def locate_file(self, filename):
        return self.root / filename


class LicenseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_pep639_arbitrary_filename_and_vendored_notice(self):
        dist = FakeDistribution(self.root / 'site', declared=['legal/terms.txt'])
        dist.add('test_package-2.0.dist-info/licenses/legal/terms.txt', b'License text')
        dist.add('test_package/vendor/COPYING', b'Vendored license')
        dist.add('test_package/AUTHORS', b'\n')  # optional empty file is not a failure
        with patch.object(collector, 'fetch', side_effect=AssertionError('Unexpected download')):
            result = collector.collect_python(dist, self.root / 'out')
        self.assertFalse(result['errors'])
        self.assertEqual(len(result['files']), 2)

    def test_missing_modern_declared_notice_fails_even_with_other_license(self):
        dist = FakeDistribution(self.root / 'site', declared=['missing.txt'])
        dist.add('test_package/LICENSE', b'Other license')
        result = collector.collect_python(dist, self.root / 'out')
        self.assertEqual(result['errors'], ['Declared License-File missing: missing.txt'])

    def test_legacy_dist_info_license(self):
        dist = FakeDistribution(self.root / 'site', metadata_version='2.1', declared=['LICENSE'])
        dist.add('test_package-2.0.dist-info/LICENSE', b'Legacy license')
        with patch.object(collector, 'fetch', side_effect=AssertionError('Unexpected download')):
            result = collector.collect_python(dist, self.root / 'out')
        self.assertFalse(result['errors'])
        self.assertEqual(len(result['files']), 1)

    def test_source_fallback_and_hash(self):
        dist = FakeDistribution(self.root / 'site', metadata_version='2.1')
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode='w:gz') as tar:
            data = b'License from source release'
            member = tarfile.TarInfo('test-package-2.0/LICENSE')
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
        archive = buffer.getvalue()
        metadata = {'urls': [{'packagetype': 'sdist', 'url': 'https://example.invalid/source.tar.gz', 'digests': {'sha256': hashlib.sha256(archive).hexdigest()}}]}
        with patch.object(collector, 'fetch', side_effect=[json.dumps(metadata).encode(), archive]):
            result = collector.collect_python(dist, self.root / 'out')
        self.assertFalse(result['errors'])
        self.assertTrue(result['source_fallback'])
        metadata['urls'][0]['digests']['sha256'] = '0' * 64
        with patch.object(collector, 'fetch', side_effect=[json.dumps(metadata).encode(), archive]):
            result = collector.collect_python(dist, self.root / 'out2')
        self.assertTrue(result['errors'])
        self.assertIn('SHA-256 mismatch', result['errors'][0])

    def test_missing_debian_notice_is_reported_and_symlink_copied(self):
        doc = self.root / 'doc'
        common = self.root / 'common'
        common.mkdir()
        (common / 'GPL-3').write_bytes(b'Common license')
        (doc / 'foo').mkdir(parents=True)
        (doc / 'foo' / 'copyright').symlink_to(common / 'GPL-3')
        data = 'ii \tfoo:amd64\tfoo\t1\nii \tbar\tbar\t2\nrc \tbaz\tbaz\t3\n'
        with patch.object(collector.subprocess, 'check_output', return_value=data):
            result = collector.collect_debian(self.root / 'out', doc, common)
        self.assertEqual(len(result['packages']), 1)
        self.assertEqual(len(result['errors']), 1)
        self.assertEqual((self.root / 'out/debian/packages/foo:amd64/copyright').read_bytes(), b'Common license')


if __name__ == '__main__':
    unittest.main()
