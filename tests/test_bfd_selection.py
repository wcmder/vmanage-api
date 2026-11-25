import argparse
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from get_bfd_session import (
    all_peers_in_cidr, all_up_peers_in_site_ids, load_system_ips_csv,
    parse_peer_cidr, parse_peer_site_ids, prompt_prefix,
)


class BfdSelectionTests(unittest.TestCase):
    def test_site_id_filter_ignores_down_peers(self):
        allowed = parse_peer_site_ids("100, 200,0100")
        self.assertEqual(allowed, {"100", "200"})
        peers = [{"state": "up", "site-id": 100}, {"state": " UP ", "site-id": "200"}]
        self.assertTrue(all_up_peers_in_site_ids(peers, allowed))
        self.assertTrue(all_up_peers_in_site_ids(peers + [{"state": "down", "site-id": "999"}], allowed))
        self.assertTrue(all_up_peers_in_site_ids(peers + [{"state": "down"}], allowed))
        for extra in ({"state": "up", "site-id": "999"}, {"state": "up"}, {"state": "up", "site-id": "bad"}):
            self.assertFalse(all_up_peers_in_site_ids(peers + [extra], allowed))
        self.assertFalse(all_up_peers_in_site_ids([], allowed))
        self.assertFalse(all_up_peers_in_site_ids([{"state": "down", "site-id": 100}], allowed))

    def test_site_id_list_validation(self):
        for value in ("", "100,", "-1", "abc", "1.5", "4294967296"):
            with self.subTest(value=value):
                with self.assertRaises(argparse.ArgumentTypeError):
                    parse_peer_site_ids(value)

    def test_only_up_peers_must_be_in_network(self):
        network = parse_peer_cidr("10.1.2.3/8")
        inside = [{"dst-ip": "10.0.0.1", "state": "up"}, {"dst-ip": "10.255.255.255", "state": " UP "}]
        self.assertTrue(all_peers_in_cidr(inside, network))
        self.assertTrue(all_peers_in_cidr(inside + [{"dst-ip": "192.0.2.1", "state": "down"}], network))
        self.assertFalse(all_peers_in_cidr(inside + [{"dst-ip": "192.0.2.1", "state": "up"}], network))
        self.assertTrue(all_peers_in_cidr(inside + [{"dst-ip": "invalid", "state": "down"}], network))
        for peers in ([], [{}], [{"dst-ip": "10.0.0.1", "state": "down"}], [{"state": "up"}], [{"dst-ip": "invalid", "state": "up"}], [{"dst-ip": "::1", "state": "up"}], [{"dst-ip": "0.0.0.0", "state": "up"}]):
            with self.subTest(peers=peers):
                self.assertFalse(all_peers_in_cidr(peers, network))

    def test_peer_cidr_validation_and_ipv6(self):
        for value in ("bad/8", "10.0.0.1", "10.0.0.0/33"):
            with self.assertRaises(argparse.ArgumentTypeError):
                parse_peer_cidr(value)
        self.assertTrue(all_peers_in_cidr([{"dst-ip": "2001:db8::1", "state": "up"}], parse_peer_cidr("2001:db8::/32")))

    def load_csv(self, content):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "devices.csv"
            path.write_text(content, encoding="utf-8")
            return load_system_ips_csv(path)

    def test_reads_bom_blanks_and_deduplicates(self):
        self.assertEqual(
            self.load_csv("\ufeffhostname,system_ip\na,10.0.0.1\nb, 10.0.0.2 \nc,10.0.0.1\nd,\n"),
            {"10.0.0.1", "10.0.0.2"},
        )

    def test_bad_selection_never_becomes_all_devices(self):
        for content in ("wrong\n10.0.0.1\n", "system_ip\n", "system_ip\ninvalid\n"):
            with self.subTest(content=content):
                with self.assertRaises(argparse.ArgumentTypeError):
                    self.load_csv(content)

    def test_blank_prefix_defaults_to_info_without_confirmation(self):
        with patch("builtins.input", return_value="") as prompt:
            self.assertEqual(prompt_prefix(), "info")
            self.assertEqual(prompt.call_count, 1)


if __name__ == "__main__":
    unittest.main()
