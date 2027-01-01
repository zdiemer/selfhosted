"""The tailscale stack's DNS block stays in step with AdGuard's own checks."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).parents[1]
REPO = ROOT.parents[1]


class AdGuardNameservers(unittest.TestCase):
    def test_nameservers_are_the_addresses_upgrade_sh_checks(self):
        main = (ROOT / 'tailscale' / 'main.tf').read_text()
        listed = re.search(r'adguard_nameservers\s*=\s*\[([^\]]*)\]', main).group(1)
        nameservers = re.findall(r'"([^"]+)"', listed)
        upgrade = (REPO / 'infra' / 'adguard' / 'upgrade.sh').read_text()
        checked = re.search(r'CHECK_NODES="\$\{CHECK_NODES:-([^}]*)\}"', upgrade).group(1).split()
        self.assertEqual(nameservers, checked)
        self.assertGreaterEqual(len(nameservers), 2)
        # No public resolver: clients spread queries across every entry.
        self.assertTrue(all(a.startswith('100.') for a in nameservers), nameservers)


if __name__ == '__main__':
    unittest.main()
