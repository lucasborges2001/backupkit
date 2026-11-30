from __future__ import annotations

import argparse
import gzip
import json
import os
import stat
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

from core.cli import run_backup, run_restore_test
from core.restore import build_restore_database_name
from core.sql_validators import ValidatorConfigError, validate_readonly_sql


FAKE_MYSQL = r'''#!/usr/bin/env python3
import json
import os
import re
import sys
from pathlib import Path

state_path = Path(os.environ['FAKE_MYSQL_STATE'])
if state_path.exists():
    state = json.loads(state_path.read_text(encoding='utf-8'))
else:
    state = {'databases': {}}

def save():
    state_path.write_text(json.dumps(state), encoding='utf-8')

def ensure_db(name):
    state['databases'].setdefault(name, {'tables': {}})

args = sys.argv[1:]
sql = ''
db = None
i = 0
while i < len(args):
    arg = args[i]
    if arg in {'-h', '--host', '-P', '--port', '-u', '--user', '-D', '-e'}:
        if i + 1 < len(args):
            value = args[i + 1]
            if arg == '-D':
                db = value
            elif arg == '-e':
                sql = value
        i += 2
        continue
    if arg in {'-N', '-B'}:
        i += 1
        continue
    if not arg.startswith('-'):
        db = arg
    i += 1

if sql:
    sql_clean = sql.strip()
    m = re.search(r'CREATE DATABASE `?([a-zA-Z0-9_]+)`?', sql_clean, re.I)
    if m:
        if m.group(1) in state['databases']:
            sys.stderr.write('database already exists\n')
            sys.exit(1)
        ensure_db(m.group(1))
        save()
        sys.exit(0)
    m = re.search(r'DROP DATABASE IF EXISTS `?([a-zA-Z0-9_]+)`?', sql_clean, re.I)
    if m:
        if os.environ.get('FAKE_MYSQL_FAIL_DROP') == '1':
            sys.stderr.write('injected cleanup failure\\n')
            sys.exit(1)
        state['databases'].pop(m.group(1), None)
        save()
        sys.exit(0)
    m = re.search(r"SHOW TABLES LIKE '([^']+)'", sql_clean, re.I)
    if m:
        table = m.group(1)
        if db and table in state['databases'].get(db, {}).get('tables', {}):
            sys.stdout.write(table + '\n')
        sys.exit(0)
    if 'SELECT 1' in sql_clean.upper():
        sys.stdout.write('1\n')
        sys.exit(0)
    m = re.search(r'SELECT COUNT\(\*\) FROM ([a-zA-Z0-9_]+)', sql_clean, re.I)
    if m:
        table = m.group(1)
        rows = state['databases'].get(db, {}).get('tables', {}).get(table, [])
        sys.stdout.write(str(len(rows)) + '\n')
        sys.exit(0)
    sys.exit(0)

if not db:
    sys.exit(0)
ensure_db(db)
content = sys.stdin.buffer.read().decode('utf-8', errors='replace')
for table in re.findall(r'CREATE TABLE `?([a-zA-Z0-9_]+)`?', content, re.IGNORECASE):
    state['databases'][db]['tables'].setdefault(table, [])
for table, values in re.findall(r'INSERT INTO `?([a-zA-Z0-9_]+)`?.*?VALUES\s*\((.*?)\)', content, re.IGNORECASE | re.DOTALL):
    state['databases'][db]['tables'].setdefault(table, []).append(values)
save()
sys.exit(0)
'''


class RestoreTestCommandTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.bin_dir = self.root / 'bin'
        self.bin_dir.mkdir()
        self.output_dir = self.root / 'output'
        self.lock_dir = self.root / 'locks'
        self.backup_policy_path = self.root / 'backup.policy.yml'
        self.restore_policy_path = self.root / 'restore.policy.yml'
        self.env_path = self.root / '.env.backup'
        self.state_path = self.root / 'mysql_state.json'

        mysqldump_name = 'mysqldump.bat' if os.name == 'nt' else 'mysqldump'
        mysql_name = 'mysql.bat' if os.name == 'nt' else 'mysql'
        gzip_name = 'gzip.bat' if os.name == 'nt' else 'gzip'
        self.mysqldump_path = self.bin_dir / mysqldump_name
        self.mysql_path = self.bin_dir / mysql_name
        self.gzip_path = self.bin_dir / gzip_name

        if os.name == 'nt':
            mysql_py = self.bin_dir / 'mysql_logic.py'
            mysql_py.write_text(FAKE_MYSQL, encoding='utf-8')
            self.mysqldump_path.write_text(
                '@echo off\n'
                'python -c "import sys; sys.stdout.write(\'-- sample dump\\nCREATE TABLE users (id int);\\nINSERT INTO users VALUES (1);\\nCREATE TABLE orders (id int);\\nINSERT INTO orders VALUES (9);\\n\')"\n',
                encoding='utf-8',
            )
            self.mysql_path.write_text(
                f'@echo off\n'
                f'set "RAW_ARGS=%*"\n'
                f'echo %RAW_ARGS% | findstr /I "SELECT.1" >nul && ( echo 1 & exit /b 0 )\n'
                f'set FAKE_MYSQL_STATE={self.state_path}\n'
                f'python "%~dp0mysql_logic.py" %*\n',
                encoding='utf-8',
            )
            self.gzip_path.write_text('@echo off\nexit /b 0\n', encoding='utf-8')
        else:
            self.mysqldump_path.write_text(
                '#!/usr/bin/env python3\n'
                'import sys\n'
                'sys.stdout.write("-- sample dump\\nCREATE TABLE users (id int);\\nINSERT INTO users VALUES (1);\\nCREATE TABLE orders (id int);\\nINSERT INTO orders VALUES (9);\\n")\n',
                encoding='utf-8',
            )
            self.mysql_path.write_text(FAKE_MYSQL, encoding='utf-8')
            self.gzip_path.write_text(
                '#!/usr/bin/env python3\nimport sys\nimport gzip\n# Simple mock gzip\n',
                encoding='utf-8',
            )

        self.mysqldump_path.chmod(self.mysqldump_path.stat().st_mode | stat.S_IEXEC)
        self.mysql_path.chmod(self.mysql_path.stat().st_mode | stat.S_IEXEC)
        self.gzip_path.chmod(self.gzip_path.stat().st_mode | stat.S_IEXEC)

        self.env_path.write_text('MYSQL_PASSWORD="secret"\n', encoding='utf-8')
        self.backup_policy_path.write_text(textwrap.dedent(f'''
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
        '''), encoding='utf-8')

    def tearDown(self):
        self.tempdir.cleanup()

    def _env(self):
        original_path = os.environ.get('PATH', '')
        return {
            'PATH': f'{self.bin_dir}{os.pathsep}{original_path}',
            'FAKE_MYSQL_STATE': str(self.state_path),
        }

    def _run_backup(self):
        args = argparse.Namespace(env=str(self.env_path), policy=str(self.backup_policy_path))
        with patch.dict(os.environ, self._env(), clear=False):
            with patch('adapters.mysql.adapter.tcp_connectivity', return_value=True):
                code = run_backup(args)
        self.assertEqual(code, 0)
        report = json.loads((self.output_dir / 'backup-report.json').read_text(encoding='utf-8'))
        artifact = report['artifacts'][0]
        return artifact['path'], artifact['metadata_path']

    def _run_restore(self, restore_test_yaml: str):
        artifact_path, metadata_path = self._run_backup()
        restore_block = textwrap.indent(textwrap.dedent(restore_test_yaml).strip(), '  ')
        policy_text = f'''project:
  name: cargadores

resource:
  name: mysql-main
  type: mysql
  connection:
    host: 127.0.0.1
    port: 3306
    username: root

artifact:
  output_dir: {self.output_dir}
  path: {artifact_path}
  metadata_path: {metadata_path}

restore_test:
{restore_block}

runtime:
  lock_dir: {self.lock_dir}

prechecks:
  require_free_space_mb: 1
  warn_free_space_below_mb: 2
  connectivity_timeout_sec: 1
  require_tools:
    - mysql_query_client
    - gzip_provider
    - hash_provider

notifications:
  telegram:
    enabled: false
'''
        self.restore_policy_path.write_text(policy_text, encoding='utf-8')

        args = argparse.Namespace(env=str(self.env_path), policy=str(self.restore_policy_path))
        with patch.dict(os.environ, self._env(), clear=False):
            with patch('adapters.mysql.adapter.tcp_connectivity', return_value=True):
                code = run_restore_test(args)
        report = json.loads((self.output_dir / 'restore-test-report.json').read_text(encoding='utf-8'))
        return code, report

    @staticmethod
    def _evidence(report: dict) -> dict:
        return report['phases'][0]['evidence']

    def test_restore_test_restores_and_cleans_up(self):
        code, report = self._run_restore('''
            database_prefix: bkrt
            smoke_queries:
              - SELECT 1;
              - SELECT COUNT(*) FROM users;
        ''')

        self.assertEqual(code, 0)
        self.assertEqual(report['metadata']['command'], 'restore-test')
        self.assertEqual(report['final_status'], 'OK')
        evidence = self._evidence(report)
        self.assertTrue(evidence['restore_test']['cleanup_attempted'])
        self.assertTrue(evidence['restore_test']['cleanup_succeeded'])
        ids = [check['id'] for check in evidence['checks']]
        self.assertIn('adapter.mysql.restore.create_db', ids)
        self.assertIn('adapter.mysql.restore.import', ids)
        self.assertIn('adapter.mysql.restore.smoke_query', ids)
        self.assertIn('adapter.mysql.restore.cleanup', ids)
        self.assertNotIn('restore_test', report)
        self.assertNotIn('checks', report)
        state = json.loads(self.state_path.read_text(encoding='utf-8'))
        self.assertEqual(state['databases'], {})

    def test_restore_does_not_drop_database_on_create_collision(self):
        name = 'bkrt_existing'
        existing = {'databases': {name: {'tables': {'keep_me': ['sentinel']}}}}
        self.state_path.write_text(json.dumps(existing), encoding='utf-8')
        with patch('adapters.mysql.adapter.build_restore_database_name', return_value=name):
            code, report = self._run_restore('database_prefix: bkrt')
        self.assertEqual(code, 2)
        self.assertEqual(report['final_status'], 'ERROR')
        evidence = self._evidence(report)['restore_test']
        self.assertFalse(evidence['cleanup_attempted'])
        self.assertFalse(evidence['cleanup_succeeded'])
        self.assertEqual(json.loads(self.state_path.read_text(encoding='utf-8')), existing)

    def test_restore_names_are_safe_and_unique_even_when_truncated(self):
        names = [build_restore_database_name('a' * 100, 'b' * 100, 'bkrt', '20261130T000000Z')
                 for _ in range(20)]
        self.assertEqual(len(set(names)), len(names))
        for name in names:
            self.assertLessEqual(len(name), 64)
            self.assertRegex(name, r'^bkrt_[a-z0-9_]+
        original_open = gzip.open

        class GuardedReader:
            def __init__(self, wrapped):
                self.wrapped = wrapped

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                self.wrapped.close()

            def read(self, size=-1):
                if size is None or size < 0:
                    raise AssertionError('unbounded gzip read is forbidden')
                return self.wrapped.read(size)

            def __getattr__(self, name):
                return getattr(self.wrapped, name)

        def guarded_open(*args, **kwargs):
            return GuardedReader(original_open(*args, **kwargs))

        with patch('gzip.open', side_effect=guarded_open):
            code, report = self._run_restore('''
                smoke_queries:
                  - SELECT 1;
            ''')

        self.assertEqual(code, 0)
        self.assertEqual(report['final_status'], 'OK')

    def test_restore_cleanup_failure_is_terminal_error(self):
        with patch.dict(os.environ, {'FAKE_MYSQL_FAIL_DROP': '1'}, clear=False):
            code, report = self._run_restore('''
                smoke_queries:
                  - SELECT 1;
            ''')

        self.assertEqual(code, 2)
        self.assertEqual(report['final_status'], 'ERROR')
        restore_test = self._evidence(report)['restore_test']
        self.assertTrue(restore_test['cleanup_attempted'])
        self.assertFalse(restore_test['cleanup_succeeded'])
        cleanup_checks = [
            check for check in self._evidence(report)['checks']
            if check['id'] == 'adapter.mysql.restore.cleanup'
        ]
        self.assertTrue(any(check['status'] == 'ERROR' for check in cleanup_checks))

    def test_restore_test_fails_when_critical_table_missing(self):
        code, report = self._run_restore('''
            critical_tables:
              - users
              - missing_table
        ''')

        self.assertEqual(code, 2)
        self.assertEqual(report['final_status'], 'ERROR')
        evidence = self._evidence(report)
        self.assertTrue(evidence['restore_test']['cleanup_succeeded'])
        failures = [
            check
            for check in evidence['checks']
            if check['id'] == 'adapter.mysql.restore.critical_table' and check['status'] == 'ERROR'
        ]
        self.assertTrue(any('missing_table' in check['message'] for check in failures))

    def test_restore_test_runs_sql_validators_and_reports_results(self):
        code, report = self._run_restore('''
            validators:
              - id: users_non_zero
                sql: SELECT COUNT(*) FROM users;
                expected:
                  rule: non_zero
                severity: error
              - id: users_equals_one
                sql: SELECT COUNT(*) FROM users;
                expected:
                  rule: equals
                  value: 1
                severity: error
              - id: orders_less_than_two
                sql: SELECT COUNT(*) FROM orders;
                expected:
                  rule: less_than
                  value: 2
                severity: warning
              - id: missing_table_zero
                sql: SELECT COUNT(*) FROM missing_table;
                expected:
                  rule: zero
                severity: warning
        ''')

        self.assertEqual(code, 0)
        self.assertEqual(report['final_status'], 'OK')
        validator_results = report['validators']
        self.assertEqual(len(validator_results), 4)
        by_id = {item['id']: item for item in validator_results}
        self.assertEqual(by_id['users_non_zero']['status'], 'OK')
        self.assertEqual(by_id['users_non_zero']['actual_value'], 1)
        self.assertEqual(by_id['users_equals_one']['status'], 'OK')
        self.assertEqual(by_id['orders_less_than_two']['status'], 'OK')
        self.assertEqual(by_id['missing_table_zero']['status'], 'OK')
        restore_test = self._evidence(report)['restore_test']
        self.assertEqual(restore_test['validators_summary']['total'], 4)
        self.assertEqual(restore_test['validators_summary']['error'], 0)
        self.assertEqual(restore_test['validators_summary']['warn'], 0)

    def test_restore_test_rejects_mutating_smoke_query(self):
        code, report = self._run_restore('''
            smoke_queries:
              - DROP TABLE users;
        ''')

        self.assertEqual(code, 2)
        self.assertEqual(report['final_status'], 'ERROR')
        config_errors = [
            check
            for check in self._evidence(report)['checks']
            if check['id'] == 'core.config.required'
        ]
        self.assertTrue(any('read-only SELECT' in check['message'] for check in config_errors))

    def test_restore_test_rejects_mutating_validator_query(self):
        code, report = self._run_restore('''
            validators:
              - id: destructive
                sql: DELETE FROM users;
                expected:
                  rule: zero
                severity: error
        ''')

        self.assertEqual(code, 2)
        self.assertEqual(report['final_status'], 'ERROR')
        config_errors = [
            check
            for check in self._evidence(report)['checks']
            if check['id'] == 'core.config.required'
        ]
        self.assertTrue(any('read-only SELECT' in check['message'] for check in config_errors))

    def test_readonly_sql_guard_accepts_select_and_rejects_prohibited_constructs(self):
        self.assertEqual(validate_readonly_sql('SELECT 1;'), 'SELECT 1')
        self.assertEqual(
            validate_readonly_sql('select count(*) from users'),
            'select count(*) from users',
        )

        prohibited = [
            "SELECT 1 INTO OUTFILE '/tmp/export';",
            "SELECT 1 INTO DUMPFILE '/tmp/export';",
            'SELECT * FROM users FOR UPDATE;',
            'SELECT * FROM users LOCK IN SHARE MODE;',
            'SELECT SLEEP(1);',
            'SELECT BENCHMARK(1, SHA1(1));',
        ]
        for sql in prohibited:
            with self.subTest(sql=sql):
                with self.assertRaisesRegex(
                    ValidatorConfigError,
                    'prohibited SELECT construct',
                ):
                    validate_readonly_sql(sql)

    def test_restore_test_rejects_invalid_validator_config(self):
        code, report = self._run_restore('''
            validators:
              - id: invalid_missing_value
                sql: SELECT COUNT(*) FROM users;
                expected:
                  rule: greater_than
                severity: error
        ''')

        self.assertEqual(code, 2)
        self.assertEqual(report['final_status'], 'ERROR')
        config_errors = [
            check
            for check in self._evidence(report)['checks']
            if check['id'] == 'core.config.required'
        ]
        self.assertTrue(any('restore_test.validators(valid)' in check['message'] for check in config_errors))

    def test_restore_test_validator_warning_degrades_to_warn_not_error(self):
        code, report = self._run_restore('''
            validators:
              - id: users_should_be_zero
                sql: SELECT COUNT(*) FROM users;
                expected:
                  rule: zero
                severity: warning
        ''')

        self.assertEqual(code, 1)
        self.assertEqual(report['final_status'], 'WARN')
        validator_results = report['validators']
        self.assertEqual(len(validator_results), 1)
        self.assertEqual(validator_results[0]['status'], 'WARN')
        validator_checks = [
            check
            for check in self._evidence(report)['checks']
            if check['id'] == 'adapter.mysql.restore.validator'
        ]
        self.assertTrue(any(check['status'] == 'WARN' for check in validator_checks))


if __name__ == '__main__':
    unittest.main()
)
        with self.assertRaises(ValueError):
            build_restore_database_name('project', 'resource', 'bad`prefix')

    def test_restore_uses_bounded_reads_for_decompression(self):
        original_open = gzip.open

        class GuardedReader:
            def __init__(self, wrapped):
                self.wrapped = wrapped

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                self.wrapped.close()

            def read(self, size=-1):
                if size is None or size < 0:
                    raise AssertionError('unbounded gzip read is forbidden')
                return self.wrapped.read(size)

            def __getattr__(self, name):
                return getattr(self.wrapped, name)

        def guarded_open(*args, **kwargs):
            return GuardedReader(original_open(*args, **kwargs))

        with patch('gzip.open', side_effect=guarded_open):
            code, report = self._run_restore('''
                smoke_queries:
                  - SELECT 1;
            ''')

        self.assertEqual(code, 0)
        self.assertEqual(report['final_status'], 'OK')

    def test_restore_cleanup_failure_is_terminal_error(self):
        with patch.dict(os.environ, {'FAKE_MYSQL_FAIL_DROP': '1'}, clear=False):
            code, report = self._run_restore('''
                smoke_queries:
                  - SELECT 1;
            ''')

        self.assertEqual(code, 2)
        self.assertEqual(report['final_status'], 'ERROR')
        restore_test = self._evidence(report)['restore_test']
        self.assertTrue(restore_test['cleanup_attempted'])
        self.assertFalse(restore_test['cleanup_succeeded'])
        cleanup_checks = [
            check for check in self._evidence(report)['checks']
            if check['id'] == 'adapter.mysql.restore.cleanup'
        ]
        self.assertTrue(any(check['status'] == 'ERROR' for check in cleanup_checks))

    def test_restore_test_fails_when_critical_table_missing(self):
        code, report = self._run_restore('''
            critical_tables:
              - users
              - missing_table
        ''')

        self.assertEqual(code, 2)
        self.assertEqual(report['final_status'], 'ERROR')
        evidence = self._evidence(report)
        self.assertTrue(evidence['restore_test']['cleanup_succeeded'])
        failures = [
            check
            for check in evidence['checks']
            if check['id'] == 'adapter.mysql.restore.critical_table' and check['status'] == 'ERROR'
        ]
        self.assertTrue(any('missing_table' in check['message'] for check in failures))

    def test_restore_test_runs_sql_validators_and_reports_results(self):
        code, report = self._run_restore('''
            validators:
              - id: users_non_zero
                sql: SELECT COUNT(*) FROM users;
                expected:
                  rule: non_zero
                severity: error
              - id: users_equals_one
                sql: SELECT COUNT(*) FROM users;
                expected:
                  rule: equals
                  value: 1
                severity: error
              - id: orders_less_than_two
                sql: SELECT COUNT(*) FROM orders;
                expected:
                  rule: less_than
                  value: 2
                severity: warning
              - id: missing_table_zero
                sql: SELECT COUNT(*) FROM missing_table;
                expected:
                  rule: zero
                severity: warning
        ''')

        self.assertEqual(code, 0)
        self.assertEqual(report['final_status'], 'OK')
        validator_results = report['validators']
        self.assertEqual(len(validator_results), 4)
        by_id = {item['id']: item for item in validator_results}
        self.assertEqual(by_id['users_non_zero']['status'], 'OK')
        self.assertEqual(by_id['users_non_zero']['actual_value'], 1)
        self.assertEqual(by_id['users_equals_one']['status'], 'OK')
        self.assertEqual(by_id['orders_less_than_two']['status'], 'OK')
        self.assertEqual(by_id['missing_table_zero']['status'], 'OK')
        restore_test = self._evidence(report)['restore_test']
        self.assertEqual(restore_test['validators_summary']['total'], 4)
        self.assertEqual(restore_test['validators_summary']['error'], 0)
        self.assertEqual(restore_test['validators_summary']['warn'], 0)

    def test_restore_test_rejects_mutating_smoke_query(self):
        code, report = self._run_restore('''
            smoke_queries:
              - DROP TABLE users;
        ''')

        self.assertEqual(code, 2)
        self.assertEqual(report['final_status'], 'ERROR')
        config_errors = [
            check
            for check in self._evidence(report)['checks']
            if check['id'] == 'core.config.required'
        ]
        self.assertTrue(any('read-only SELECT' in check['message'] for check in config_errors))

    def test_restore_test_rejects_mutating_validator_query(self):
        code, report = self._run_restore('''
            validators:
              - id: destructive
                sql: DELETE FROM users;
                expected:
                  rule: zero
                severity: error
        ''')

        self.assertEqual(code, 2)
        self.assertEqual(report['final_status'], 'ERROR')
        config_errors = [
            check
            for check in self._evidence(report)['checks']
            if check['id'] == 'core.config.required'
        ]
        self.assertTrue(any('read-only SELECT' in check['message'] for check in config_errors))

    def test_readonly_sql_guard_accepts_select_and_rejects_prohibited_constructs(self):
        self.assertEqual(validate_readonly_sql('SELECT 1;'), 'SELECT 1')
        self.assertEqual(
            validate_readonly_sql('select count(*) from users'),
            'select count(*) from users',
        )

        prohibited = [
            "SELECT 1 INTO OUTFILE '/tmp/export';",
            "SELECT 1 INTO DUMPFILE '/tmp/export';",
            'SELECT * FROM users FOR UPDATE;',
            'SELECT * FROM users LOCK IN SHARE MODE;',
            'SELECT SLEEP(1);',
            'SELECT BENCHMARK(1, SHA1(1));',
        ]
        for sql in prohibited:
            with self.subTest(sql=sql):
                with self.assertRaisesRegex(
                    ValidatorConfigError,
                    'prohibited SELECT construct',
                ):
                    validate_readonly_sql(sql)

    def test_restore_test_rejects_invalid_validator_config(self):
        code, report = self._run_restore('''
            validators:
              - id: invalid_missing_value
                sql: SELECT COUNT(*) FROM users;
                expected:
                  rule: greater_than
                severity: error
        ''')

        self.assertEqual(code, 2)
        self.assertEqual(report['final_status'], 'ERROR')
        config_errors = [
            check
            for check in self._evidence(report)['checks']
            if check['id'] == 'core.config.required'
        ]
        self.assertTrue(any('restore_test.validators(valid)' in check['message'] for check in config_errors))

    def test_restore_test_validator_warning_degrades_to_warn_not_error(self):
        code, report = self._run_restore('''
            validators:
              - id: users_should_be_zero
                sql: SELECT COUNT(*) FROM users;
                expected:
                  rule: zero
                severity: warning
        ''')

        self.assertEqual(code, 1)
        self.assertEqual(report['final_status'], 'WARN')
        validator_results = report['validators']
        self.assertEqual(len(validator_results), 1)
        self.assertEqual(validator_results[0]['status'], 'WARN')
        validator_checks = [
            check
            for check in self._evidence(report)['checks']
            if check['id'] == 'adapter.mysql.restore.validator'
        ]
        self.assertTrue(any(check['status'] == 'WARN' for check in validator_checks))


if __name__ == '__main__':
    unittest.main()
