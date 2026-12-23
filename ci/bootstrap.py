"""Download only checksum-pinned standalone CI tools into ignored private storage."""
import hashlib
import io
import tarfile
import urllib.request

from ci.common import ROOT, TOOLCHAIN


def install_tool(name):
    if name not in {"gitleaks", "actionlint"}:
        raise ValueError("Tool not allowlisted")
    spec = TOOLCHAIN[name]
    folder = ROOT / "tools/ci" / (name + "-" + spec["version"])
    binary = folder / name
    folder.mkdir(parents=True, exist_ok=True)
    archive_path = folder / "download.tar.gz"
    if binary.is_symlink() or archive_path.is_symlink():
        raise ValueError("Tool symlink refused")
    if archive_path.exists():
        data = archive_path.read_bytes()
    else:
        with urllib.request.urlopen(spec["url"], timeout=45) as response:
            data = response.read(50 * 1024 * 1024 + 1)
    if len(data) > 50 * 1024 * 1024 or hashlib.sha256(data).hexdigest() != spec["sha256"]:
        raise ValueError("Tool integrity check failed")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        member = archive.getmember(name)
        if not member.isfile():
            raise ValueError("Tool archive entry invalid")
        payload = archive.extractfile(member).read()
    archive_path.write_bytes(data)
    binary.write_bytes(payload)
    binary.chmod(0o700)
    return str(binary)
