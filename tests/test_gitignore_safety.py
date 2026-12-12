import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class GitignoreSafetyTests(unittest.TestCase):
    def test_private_yaml_backups_locks_and_staging_are_ignored(self):
        private = [
            'loon-nodes.conf', 'Loon-home.lcf', 'Loon-home.generated.lcf',
            'Loon-home.generated-out.lcf', 'Loon-home.generated.test-device.lcf',
            'trusted-nodes.yaml', 'trusted-nodes.yaml.bak-20261115T000000Z',
            'private/custom.yml.bak-20261115T000000Z-1',
            '.trusted-nodes.yaml.lock', 'private/.custom.yml.lock',
            '.trusted-nodes.yaml.random.tmp', 'private/.custom.yml.random.tmp',
        ]
        public = ['home.yaml', 'rules/proxy.yaml', 'rules/direct.yaml',
                  'README.md', '.github/workflows/tests.yml']
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(['git', 'init', '--quiet', str(root)], check=True, capture_output=True)
            shutil.copyfile(Path(__file__).resolve().parents[1] / '.gitignore', root / '.gitignore')
            result = subprocess.run(
                ['git', '-C', str(root), '-c', 'core.excludesFile=/dev/null',
                 'check-ignore', '--no-index', '--stdin'],
                input='\n'.join(private + public) + '\n', text=True,
                check=True, capture_output=True,
            )
            self.assertEqual(set(result.stdout.splitlines()), set(private))


if __name__ == '__main__':
    unittest.main()
