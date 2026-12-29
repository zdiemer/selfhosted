import runpy
import unittest
from pathlib import Path
from unittest.mock import patch

check = runpy.run_path(str(Path(__file__).resolve().parents[1] / "check-release.py"))["check"]


@patch("os.environ", {"DOCKER_CONFIG": "/nonexistent"})
@patch("http.client.HTTPSConnection")
class ReleaseGuard(unittest.TestCase):
    image = "registry.example/team/app:v1"

    def test_only_missing_allows_push(self, connect):
        conn = connect.return_value
        for status in [200, 401, 403, 429, 500]:
            conn.getresponse.return_value.status = status
            with self.subTest(status=status), self.assertRaises(SystemExit):
                check(self.image, "v1", False)
        conn.getresponse.return_value.status = 404
        check(self.image, "v1", False)
        self.assertEqual(conn.request.call_args.args, ("HEAD", "/v2/team/app/manifests/v1"))

    def test_force_only_skips_registry(self, connect):
        check(self.image, "v1", True)
        with self.assertRaises(SystemExit):
            check(self.image, "v2", True)
        connect.assert_not_called()
