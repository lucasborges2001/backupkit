import unittest
from unittest.mock import patch

from core.tools import mysql_client_family, mysql_tool_id, mysql_dump_options, resolve_tool


class MySQLClientFamilyTest(unittest.TestCase):
    def test_default_preserves_mysql_contract(self):
        self.assertEqual(mysql_tool_id({}, 'query'), 'mysql_query_client')
        self.assertEqual(mysql_tool_id({}, 'dump'), 'mysql_dump_client')
        self.assertIn('--set-gtid-purged=OFF', mysql_dump_options({}))

    def test_mariadb_uses_native_clients_without_mysql_gtid_flag(self):
        policy = {'resource': {'connection': {'client_family': 'mariadb'}}}
        self.assertEqual(mysql_tool_id(policy, 'query'), 'mariadb_query_client')
        self.assertEqual(mysql_tool_id(policy, 'dump'), 'mariadb_dump_client')
        self.assertNotIn('--set-gtid-purged=OFF', mysql_dump_options(policy))
        self.assertIn('--single-transaction', mysql_dump_options(policy))
        with patch('core.tools.shutil.which', side_effect=lambda name: '/mock/' + name) as which:
            self.assertEqual(resolve_tool(mysql_tool_id(policy, 'query')), '/mock/mariadb')
            self.assertEqual(resolve_tool(mysql_tool_id(policy, 'dump')), '/mock/mariadb-dump')
            self.assertEqual([call.args[0] for call in which.call_args_list], ['mariadb', 'mariadb-dump'])

    def test_unknown_family_is_rejected(self):
        with self.assertRaises(ValueError):
            mysql_client_family({'resource': {'connection': {'client_family': 'unknown'}}})

    def test_missing_native_tool_does_not_fall_back(self):
        with patch('core.tools.shutil.which', return_value=None) as which:
            self.assertIsNone(resolve_tool('mariadb_dump_client'))
            which.assert_called_once_with('mariadb-dump')


if __name__ == '__main__':
    unittest.main()
