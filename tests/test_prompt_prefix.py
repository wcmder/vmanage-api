import unittest
from unittest.mock import patch

import get_bfd_session
import get_bgp_routes
import get_ctl_cx
import get_eigrp_routes
import get_omp_routes
from sdwan_api import prompt_prefix


class PrefixPromptTests(unittest.TestCase):
    def test_scripts_share_the_helper(self):
        for module in (get_bfd_session, get_bgp_routes, get_ctl_cx, get_eigrp_routes, get_omp_routes):
            self.assertIs(module.prompt_prefix, prompt_prefix)

    def test_standard_prefixes_and_default_need_one_prompt(self):
        for value, expected in (("", "info"), (" PRE ", "pre"), ("post", "post"), ("info", "info")):
            with self.subTest(value=value), patch("builtins.input", return_value=value) as prompt:
                self.assertEqual(prompt_prefix(), expected)
                self.assertEqual(prompt.call_count, 1)

    def test_custom_prefix_can_be_kept_or_replaced(self):
        for confirmation, expected in (("", "change123"), (" POST ", "post")):
            with patch("builtins.input", side_effect=["change123", confirmation]), patch("builtins.print"):
                self.assertEqual(prompt_prefix(), expected)
