"""Extract the reviewed Traefik catalog zip without network access."""
from hashlib import sha256
from pathlib import Path
import sys
from zipfile import ZipFile

archive = Path(sys.argv[1])
if sha256(archive.read_bytes()).hexdigest() != "1f541b3dc69366a975eab18ca1b0cfd0d2a2401aaf900d2e9dbac1b55530fe82":
    sys.exit("Unexpected v1.8.2 catalog archive")
dest = Path(__file__).parent / 'files/bouncer/v1.8.2'
dest.mkdir(parents=True, exist_ok=False)
with ZipFile(archive) as z:
    for name in z.namelist():
        rel = name.split('/', 1)[1]
        if not rel or rel.startswith('tests/') or name.endswith('/') or rel.endswith('_test.go'):
            continue
        if rel not in ('LICENSE', 'go.mod', 'go.sum', 'vendor/modules.txt', '.traefik.yml') and not (
            rel.endswith('.go') or Path(rel).name.lower() in ('license', 'license.md')
        ):
            continue
        path = dest / rel
        path.parent.mkdir(exist_ok=True, parents=True)
        data = z.read(name)
        if rel == ".traefik.yml":
            data = b"\n".join(line.rstrip() for line in data.rstrip().splitlines()) + b"\n"
        path.write_bytes(data)
