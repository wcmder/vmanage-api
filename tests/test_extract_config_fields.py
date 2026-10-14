import unittest

from extract_config_fields import extract_config_fields


class TunnelGroupTests(unittest.TestCase):
    def test_ios_multiple_interfaces_and_unrelated_groups(self):
        config = '''hostname edge1
sdwan
 interface GigabitEthernet0/0/0
  tunnel-interface
   group 10
   color biz-internet
  exit
 exit
 interface GigabitEthernet0/0/1
  tunnel-interface
   group 20 30
  !
 !
 interface GigabitEthernet0/0/2
  tunnel-interface
   color public-internet
  exit
 exit
 interface GigabitEthernet0/0/3
  ip address 10.0.0.1/24
 !
!
aaa
 group server radius unrelated
'''
        rows = extract_config_fields(config, 'snapshot')
        self.assertEqual([row['tunnel_group'] for row in rows], ['10', '20 30', ''])
        self.assertEqual([row['interface'] for row in rows], [f'GigabitEthernet0/0/{i}' for i in range(3)])
        self.assertTrue(all(row['hostname'] == 'edge1' for row in rows))

    def test_vedge_vpn_scope(self):
        config = '''system
 host-name edge2
!
vpn 0
 interface ge0/0
  tunnel-interface
   group 7
  !
 !
 interface ge0/1
  tunnel-interface
   color lte
  !
 !
!
vpn 1
 interface ge0/2
  tunnel-interface
   group 99
  !
 !
!
'''
        rows = extract_config_fields(config, 'snapshot')
        self.assertEqual([(r['hostname'], r['interface'], r['tunnel_group']) for r in rows],
                         [('edge2', 'ge0/0', '7'), ('edge2', 'ge0/1', '')])

    def test_filename_fallback_and_no_group(self):
        rows = extract_config_fields('sdwan\n interface Gi0\n  tunnel-interface\n   no group\n',
                                     'edge3_runningconf_20261014_120000')
        self.assertEqual(rows[0]['hostname'], 'edge3')
        self.assertEqual(rows[0]['tunnel_group'], '')
        self.assertEqual(rows[0]['source_file'], 'edge3_runningconf_20261014_120000')
        self.assertEqual(extract_config_fields('hostname controller\n', 'snapshot'), [])


if __name__ == '__main__':
    unittest.main()
