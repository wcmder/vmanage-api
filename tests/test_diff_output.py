import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import diff_output


class DuplicateConnectionTests(unittest.TestCase):
    def compare(self, pre, post, *flags):
        with tempfile.TemporaryDirectory() as folder:
            pre_file = Path(folder) / 'pre_control_connections_C_20261214_150359.json'
            post_file = Path(folder) / 'post_control_connections_C_20261214_171349.json'
            pre_file.write_text(json.dumps({'vbond-1 (1.1.1.2)': pre}))
            post_file.write_text(json.dumps({'vbond-1 (1.1.1.2)': post}))
            output = io.StringIO()
            with patch('sys.argv', ['diff_output.py', *flags]), \
                 patch.object(diff_output, 'list_json_files', return_value=[str(pre_file)]), \
                 patch.object(diff_output, 'prompt_user_file_selection', return_value=(str(pre_file), str(post_file))), \
                 patch.object(diff_output.os.path, 'join', wraps=diff_output.os.path.join) as join:
                # Keep any generated report inside the temporary directory.
                original_join = join._mock_wraps
                join.side_effect = lambda *parts: original_join(folder, *parts[1:]) if parts[0] == 'output' else original_join(*parts)
                with contextlib.redirect_stdout(output):
                    diff_output.main()
            return output.getvalue()

    def test_uptime_collision_does_not_change_connection_counts(self):
        base = 'State: up from (vmanage-1), System IP: 1.1.1.6, Uptime: '
        result = self.compare([base + '10', base + '11', base + '11'],
                              [base + '20', base + '20', base + '20'])
        self.assertIn('No differences found', result)

    def test_identical_duplicate_loss_is_reported(self):
        row = 'State: up from (vmanage-1), Uptime: 10'
        result = self.compare([row, row, row], [row])
        self.assertIn('in PRE but not in POST', result)
        self.assertEqual(result.count(row), 2)

    def test_no_skip_still_compares_uptime(self):
        result = self.compare(['State: up, Uptime: 10'], ['State: up, Uptime: 20'], '-S')
        self.assertIn('in PRE but not in POST', result)
        self.assertIn('in POST but not in PRE', result)


if __name__ == '__main__':
    unittest.main()
