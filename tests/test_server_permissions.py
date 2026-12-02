"""Tests for startup directory validation."""

import unittest
from unittest.mock import patch

from app.server import check_directories


class DirectoryPermissionTests(unittest.TestCase):

    @patch("app.server.os.chmod")
    @patch("app.server.os.access", return_value=True)
    @patch("app.server.os.path.isdir", return_value=True)
    def test_restrict_config_permissions(
        self, isdir, access, chmod
    ):
        check_directories()
        chmod.assert_called_once_with("/config", 0o700)

    @patch("app.server.os.chmod")
    @patch("app.server.os.access", return_value=False)
    @patch("app.server.os.path.isdir", return_value=True)
    def test_reject_unwritable_directory(
        self, isdir, access, chmod
    ):
        with self.assertRaisesRegex(
            RuntimeError, "/config is not writable"
        ):
            check_directories()

        chmod.assert_not_called()


if __name__ == "__main__":
    unittest.main()
