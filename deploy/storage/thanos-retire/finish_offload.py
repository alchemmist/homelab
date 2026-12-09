"""Finish the already approved one-shot cleanup after off-host archive readback."""

import json
import subprocess
import sys
import time

from retire import SPOOL, SSH, D, K, output

NAME = "raw-packed-copy-20261121"
original = "raw-cold-copy-20261121"
MIN_RELEASED_FILES = 100
other = ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "socrat-3"]


def _wait_offload_succeeded() -> None:
    """Wait for the off-host copy job, failing closed while the backup is retained.

    The status lookup is read-only: never interpret a lost
    API connection as success.
    """
    deadline = time.monotonic() + 20 * 3600
    while time.monotonic() < deadline:
        try:
            j = json.loads(output([*K, "--request-timeout=20s", "get", "job", NAME, "-o", "json"]))
        except subprocess.CalledProcessError:
            time.sleep(45)
            continue
        s = j["status"]
        if s.get("failed"):
            msg = "offload failed; retain local backup"
            raise RuntimeError(msg)
        if s.get("succeeded") == 1:
            break
        time.sleep(45)
    else:
        msg = "retain local backup"
        raise TimeoutError(msg)


def main() -> None:
    """Run the finishing entry point for the approved offload cleanup.

    At this point the working archive on node 0 is only a
    byte-identical duplicate of the verified copy on node 3.
    """
    if sys.flags.optimize:
        msg = "safety checks need standard Python"
        raise RuntimeError(msg)
    if sys.argv[1:] != ["--after-release"]:
        msg = "explicit --after-release confirmation required"
        raise RuntimeError(msg)
    manifest = output([*SSH, "cat " + SPOOL + "/manifest.json"])
    released = json.loads(output([*SSH, "cat " + SPOOL + "/released.json"]))
    if not released["source_empty"]:
        msg = "released.json still reports a non-empty source; retain local backup"
        raise RuntimeError(msg)
    if released["files"] < MIN_RELEASED_FILES:
        msg = "released.json reports fewer files than the reviewed floor; retain local backup"
        raise RuntimeError(msg)
    write = (
        "import pathlib,sys,json,hashlib,os\n"
        "p=pathlib.Path(sys.argv[1]);os.umask(0o077);obj=json.load(sys.stdin);"
        "d=hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(',',':'))"
        ".encode()).hexdigest();assert d==sys.argv[2];f=p/'manifest.json'\n"
        "if f.exists(): assert json.loads(f.read_bytes())==obj\n"
        "else:\n"
        " with f.open('x') as out:json.dump(obj,out,sort_keys=True);"
        "out.flush();os.fsync(out.fileno())\n"
    )
    import shlex

    output(
        [*other, "python3 -c " + shlex.quote(write) + " " + SPOOL + " " + released["manifest"]],
        manifest,
    )
    _wait_offload_succeeded()
    prog = (
        (D / "tree.py").read_text() + "\nfrom pathlib import Path\n"
        "import subprocess,tarfile,socket\n"
        "assert socket.gethostname().split('.')[0]=='socrat-3';"
        "p=Path('/home/alchemmist/.local/state/socrat-backups/"
        "retired-thanos-raw-20261121');assert p.resolve()==p\n"
        "m=json.loads((p/'manifest.json').read_bytes());"
        "proof=json.loads((p/'offload.json').read_bytes());"
        "assert digest(m)==proof['manifest'] and checksum(p/'raw.tar.zst')==proof['sha256']\n"
        "seen={};dirs=set();proc=subprocess.Popen(['zstd','-qdc',str(p/'raw.tar.zst')],"
        "stdout=subprocess.PIPE)\n"
        "with tarfile.open(fileobj=proc.stdout,mode='r|') as t:\n"
        " for x in t:\n"
        "  k=x.name.removeprefix('./')\n"
        "  if k in ('.',''):assert x.isdir();continue\n"
        "  if x.isdir():assert DIR.fullmatch(k);dirs.add(k);continue\n"
        "  assert FILE.fullmatch(k) and k not in seen and k in m['files']\n"
        "  if x.islnk(): seen[k]=seen[x.linkname.removeprefix('./')]\n"
        "  else:\n"
        "   assert x.isfile();h=hashlib.sha256();n=0\n"
        "   with t.extractfile(x) as f:\n"
        "    while b:=f.read(2**20):n+=len(b);h.update(b)\n"
        "   seen[k]=[n,h.hexdigest()]\n"
        "assert proc.wait()==0 and seen==m['files'] and dirs==set(m['dirs']);"
        "(p/'restore-verified.json').write_text(json.dumps(proof));"
        "print(json.dumps(proof),flush=True)\n"
    )
    proof = json.loads(output([*other, "nice -n 12 ionice -c2 -n7 python3 -I -"], prog))
    if proof["manifest"] != released["manifest"]:
        msg = "off-host readback manifest digest differs from released.json"
        raise RuntimeError(msg)
    if proof["sha256"] != released["archive"]:
        msg = "off-host readback archive digest differs from released.json"
        raise RuntimeError(msg)
    scrub = (
        (D / "tree.py").read_text() + "\nfrom pathlib import Path\n"
        f"p=Path({SPOOL!r});r=json.loads((p/'released.json').read_bytes());"
        f"assert r['source_empty'] and r['archive']=={proof['sha256']!r};"
        "f=p/'raw.tar.zst';assert f.is_file() and not f.is_symlink() and "
        "checksum(f)==r['archive'];f.unlink();"
        f"(p/'offsite-complete.json').write_text({json.dumps(proof)!r});"
        "print('released compressed transit archive on 0')"
    )
    print(output([*SSH, "python3 -I -"], scrub), flush=True)
    for resource in [
        "pod/" + NAME,
        "service/" + original,
        "networkpolicy/" + original,
        "secret/" + original,
        "configmap/" + NAME,
        "configmap/" + original,
    ]:
        output([*K, "delete", resource, "--ignore-not-found", "--wait=false"])
    print(
        "verified independent cold archive on socrat-3:",
        SPOOL,
        proof["sha256"],
        flush=True,
    )


if __name__ == "__main__":
    main()
