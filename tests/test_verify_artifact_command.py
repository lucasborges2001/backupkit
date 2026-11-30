from __future__ import annotations

import argparse
import json
import hashlib
import shutil
import os
import stat
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

from core.cli import run_backup, run_verify_artifact


class VerifyArtifactCommandTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.bin_dir = self.root / 'bin'
        self.bin_dir.mkdir()
        self.output_dir = self.root / 'output'
        self.lock_dir = self.root / 'locks'
        self.backup_policy_path = self.root / 'backup.policy.yml'
        self.verify_policy_path = self.root / 'verify.policy.yml'
        self.env_path = self.root / '.env.backup'
        self.mysqldump_path = self.bin_dir / ('mysqldump.bat' if os.name == 'nt' else 'mysqldump')
        self.mysql_path = self.bin_dir / ('mysql.bat' if os.name == 'nt' else 'mysql')
        self.gzip_path = self.bin_dir / ('gzip.bat' if os.name == 'nt' else 'gzip')

        if os.name == 'nt':
            self.mysqldump_path.write_text(
                '@echo off\n'
                'python -c "import sys; sys.stdout.write(\'-- sample dump\\nCREATE DATABASE IF NOT EXISTS `app`;\\n\')"\n',
                encoding='utf-8',
            )
            self.mysql_path.write_text(
                '@echo off\nexit /b 0\n',
                encoding='utf-8',
            )
            self.gzip_path.write_text(
                '@echo off\nexit /b 0\n',
                encoding='utf-8',
            )
        else:
            self.mysqldump_path.write_text(
                '#!/usr/bin/env python3\n'
                'import sys\n'
                'sys.stdout.write("-- sample dump\\nCREATE DATABASE IF NOT EXISTS `app`;\\n")\n',
                encoding='utf-8',
            )
            self.mysql_path.write_text(
                '#!/usr/bin/env python3\nimport sys\nsys.exit(0)\n',
                encoding='utf-8',
            )
            self.gzip_path.write_text(
                '#!/usr/bin/env python3\nimport sys\nimport gzip\n# Simple mock gzip\n',
                encoding='utf-8',
            )
        self.mysqldump_path.chmod(self.mysqldump_path.stat().st_mode | stat.S_IEXEC)
        self.mysql_path.chmod(self.mysql_path.stat().st_mode | stat.S_IEXEC)
        self.gzip_path.chmod(self.gzip_path.stat().st_mode | stat.S_IEXEC)

        self.env_path.write_text('MYSQL_PASSWORD="secret"\n', encoding='utf-8')
        base_policy = textwrap.dedent(f'''
            project:
              name: cargadores

            resource:
              name: mysql-main
              type: mysql
              connection:
                host: 127.0.0.1
                port: 3306
                database: app
                username: root

            artifact:
              output_dir: {self.output_dir}

            runtime:
              lock_dir: {self.lock_dir}

            prechecks:
              require_free_space_mb: 1
              warn_free_space_below_mb: 2
              connectivity_timeout_sec: 1
              require_tools:
                - mysql_query_client
                - mysql_dump_client
                - gzip_provider
                - hash_provider

            notifications:
              telegram:
                enabled: false
        ''')
        self.backup_policy_path.write_text(base_policy, encoding='utf-8')

    def tearDown(self):
        self.tempdir.cleanup()

    def _run_backup(self):
        args = argparse.Namespace(env=str(self.env_path), policy=str(self.backup_policy_path))
        original_path = os.environ.get('PATH', '')
        with patch.dict(os.environ, {'PATH': f'{self.bin_dir}{os.pathsep}{original_path}'}):
            with patch('adapters.mysql.adapter.tcp_connectivity', return_value=True):
                exit_code = run_backup(args)
        self.assertEqual(exit_code, 0)
        report = json.loads((self.output_dir / 'backup-report.json').read_text(encoding='utf-8'))
        artifact = report['artifacts'][0]
        return Path(artifact['path']), Path(artifact['metadata_path'])

    def _write_verify_policy(self, artifact_path: Path, metadata_path: Path):
        self.verify_policy_path.write_text(textwrap.dedent(f'''
            project:
              name: cargadores

            resource:
              name: mysql-main
              type: mysql

            artifact:
              output_dir: {self.output_dir}
              path: {artifact_path}
              metadata_path: {metadata_path}

            runtime:
              lock_dir: {self.lock_dir}

            prechecks:
              require_free_space_mb: 1
              warn_free_space_below_mb: 2
              connectivity_timeout_sec: 1
              require_tools:
                - gzip_provider
                - hash_provider

            notifications:
              telegram:
                enabled: false
        '''), encoding='utf-8')

    def _run_verify(self) -> tuple[int, dict]:
        args = argparse.Namespace(env=str(self.env_path), policy=str(self.verify_policy_path))
        original_path = os.environ.get('PATH', '')
        with patch.dict(os.environ, {'PATH': f'{self.bin_dir}{os.pathsep}{original_path}'}):
            exit_code = run_verify_artifact(args)
        report = json.loads((self.output_dir / 'verify-artifact-report.json').read_text(encoding='utf-8'))
        return exit_code, report

    def test_verify_artifact_validates_existing_backup(self):
        artifact_path, metadata_path = self._run_backup()
        self._write_verify_policy(artifact_path, metadata_path)

        exit_code, report = self._run_verify()

        self.assertEqual(exit_code, 0)
        self.assertEqual(report['metadata']['command'], 'verify-artifact')
        self.assertEqual(report['final_status'], 'OK')
        self.assertEqual(report['artifacts'][0]['path'], str(artifact_path))
        checks = {c['id']: c for c in report['phases'][0]['evidence']['checks']}
        self.assertEqual(checks['artifact.file.exists']['status'], 'OK')
        self.assertEqual(checks['artifact.gzip.valid']['status'], 'OK')
        self.assertEqual(checks['artifact.sha256.match']['status'], 'OK')
        self.assertEqual(checks['artifact.metadata.consistency']['status'], 'OK')
        self.assertNotIn('status', report)
        self.assertNotIn('artifact', report)
        self.assertNotIn('checks', report)

    def test_verify_artifact_resolves_relative_paths_from_output_dir(self):
        artifact_path, metadata_path = self._run_backup()
        self._write_verify_policy(Path(artifact_path.name), Path(metadata_path.name))

        exit_code, report = self._run_verify()

        self.assertEqual(exit_code, 0)
        self.assertEqual(report['final_status'], 'OK')
        self.assertEqual(report['artifacts'][0]['path'], str(artifact_path))
        self.assertEqual(report['artifacts'][0]['metadata_path'], str(metadata_path))
        checks = {c['id']: c for c in report['phases'][0]['evidence']['checks']}
        self.assertEqual(checks['artifact.metadata.consistency']['status'], 'OK')

    def test_relocated_sql_requires_original_sidecar_identity(self):
        artifact, metadata = self._run_backup()
        destination = self.root / 'transferred'
        destination.mkdir(mode=0o700)
        local_artifact = destination / artifact.name
        local_metadata = destination / metadata.name
        shutil.copyfile(artifact, local_artifact)
        shutil.copyfile(metadata, local_metadata)
        original = metadata.read_bytes()
        self._write_verify_policy(local_artifact, local_metadata)
        code, report = self._run_verify()
        self.assertEqual(code, 2)
        policy = self.verify_policy_path.read_text(encoding='utf-8')
        relocation = (
            f'  relocation:\n'
            f'    source_path: {artifact}\n'
            f'    source_metadata_path: {metadata}\n'
            f'    metadata_sha256: {hashlib.sha256(original).hexdigest()}\n'
        )
        policy = policy.replace('runtime:', relocation + '\nruntime:', 1)
        self.verify_policy_path.write_text(policy, encoding='utf-8')
        code, report = self._run_verify()
        self.assertEqual(code, 0)
        self.assertEqual(report['artifacts'][0]['path'], str(artifact))
        self.assertEqual(local_metadata.read_bytes(), original)
        checks = {c['id']: c for c in report['phases'][0]['evidence']['checks']}
        self.assertEqual(checks['artifact.relocation']['status'], 'OK')
        self.assertEqual(checks['artifact.sha256.match']['status'], 'OK')
        local_metadata.write_bytes(original + b' ')
        code, report = self._run_verify()
        self.assertEqual(code, 2)

    def test_verify_artifact_detects_sha_mismatch(self):
        artifact_path, metadata_path = self._run_backup()
        metadata = json.loads(metadata_path.read_text(encoding='utf-8'))
        metadata['sha256'] = '0' * 64
        metadata_path.write_text(json.dumps(metadata, indent=2), encoding='utf-8')
        self._write_verify_policy(artifact_path, metadata_path)

        exit_code, report = self._run_verify()

        self.assertEqual(exit_code, 2)
        checks = {c['id']: c for c in report['phases'][0]['evidence']['checks']}
        self.assertEqual(checks['artifact.sha256.match']['status'], 'ERROR')
        self.assertEqual(report['final_status'], 'ERROR')

    @unittest.skipIf(os.name == 'nt', 'symlink semantics differ on Windows CI')
    def test_verify_artifact_rejects_artifact_symlink(self):
        artifact_path, metadata_path = self._run_backup()
        linked = self.output_dir / 'artifact-link.sql.gz'
        linked.symlink_to(artifact_path)
        self._write_verify_policy(linked, metadata_path)

        exit_code, report = self._run_verify()

        self.assertEqual(exit_code, 2)
        checks = {c['id']: c for c in report['phases'][0]['evidence']['checks']}
        self.assertEqual(checks['artifact.file.exists']['status'], 'ERROR')
        self.assertIn('symlink', checks['artifact.file.exists']['message'])

    @unittest.skipIf(os.name == 'nt', 'symlink semantics differ on Windows CI')
    def test_verify_artifact_rejects_metadata_symlink(self):
        artifact_path, metadata_path = self._run_backup()
        linked = self.output_dir / 'metadata-link.json'
        linked.symlink_to(metadata_path)
        self._write_verify_policy(artifact_path, linked)

        exit_code, report = self._run_verify()

        self.assertEqual(exit_code, 2)
        checks = {c['id']: c for c in report['phases'][0]['evidence']['checks']}
        self.assertEqual(checks['artifact.metadata.present']['status'], 'ERROR')
        self.assertIn('symlink', checks['artifact.metadata.present']['message'])

    def test_verify_artifact_rejects_removed_policy_aliases(self):
        self.verify_policy_path.write_text(textwrap.dedent(f'''
            project:
              name: cargadores

            resource:
              name: mysql-main
              type: mysql

            artifact:
              output_dir: {self.output_dir}
              verify_path: removed.sql.gz
              verify_metadata_path: removed.sql.gz.metadata.json

            runtime:
              lock_dir: {self.lock_dir}

            prechecks:
              require_free_space_mb: 1

            notifications:
              telegram:
                enabled: false
        '''), encoding='utf-8')

        args = argparse.Namespace(env=str(self.env_path), policy=str(self.verify_policy_path))
        exit_code = run_verify_artifact(args)

        self.assertEqual(exit_code, 2)
        report = json.loads((self.output_dir / 'verify-artifact-report.json').read_text(encoding='utf-8'))
        self.assertEqual(report['final_status'], 'ERROR')
        checks = {c['id']: c for c in report['phases'][0]['evidence']['checks']}
        self.assertEqual(checks['core.config.unsupported']['status'], 'ERROR')
        self.assertIn('artifact.verify_path', checks['core.config.unsupported']['message'])
        self.assertIn('artifact.verify_metadata_path', checks['core.config.unsupported']['message'])
        self.assertEqual(checks['core.config.required']['status'], 'ERROR')


if __name__ == '__main__':
    unittest.main()
