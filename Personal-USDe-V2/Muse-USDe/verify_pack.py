"""Verify a portable release. The known SHA of the outer ZIP is the trust anchor."""
import hashlib
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parent
CHECK="SHA256SUMS.json"


def verify():
    records=json.loads((ROOT/CHECK).read_text(encoding="utf-8"))
    failed=[]
    for name,digest in records.items():
        path=(ROOT/name).resolve()
        if not path.is_relative_to(ROOT) or not path.is_file():
            failed.append(name)
            continue
        if hashlib.sha256(path.read_bytes()).hexdigest()!=digest:
            failed.append(name)
    unknown=[]
    for folder in ("muse_watch","tests","examples","vendor"):
        for path in (ROOT/folder).rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts and path.relative_to(ROOT).as_posix() not in records:
                unknown.append(path.relative_to(ROOT).as_posix())
    ok=not failed and not unknown and len(records)>10
    print(json.dumps(dict(verified=ok,manifest=len(records),changed=failed,unexpected=unknown),ensure_ascii=False))
    return 0 if ok else 2


if __name__=="__main__":
    sys.exit(verify())
