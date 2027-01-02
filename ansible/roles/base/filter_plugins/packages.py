"""undeclared_packages: manual packages that match no declared name or fnmatch pattern (#566)."""
from fnmatch import fnmatchcase


def undeclared_packages(manual, declared):
    return sorted(p for p in manual if not any(fnmatchcase(p, d) for d in declared))


class FilterModule:
    def filters(self):
        return {'undeclared_packages': undeclared_packages}
