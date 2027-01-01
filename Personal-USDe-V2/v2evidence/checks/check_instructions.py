from pathlib import Path
from urllib.parse import unquote
import re,sys
base=Path(sys.argv[1]).resolve()
hits=set();issues=[];readme=list(base.glob('*.md'))
for src in readme:
    for link in re.findall(r'\[[^\]\n]+\]\(([^()\n]*)\)',src.read_text(encoding="utf-8")):
        if link.startswith(("https://","#")): continue
        raw=unquote(link.split("#")[0])
        x=(base/raw).resolve()
        if x.is_file() and x.is_relative_to(base) and x.relative_to(base).as_posix()==raw: hits.add(raw)
        else: issues.append((src.name,raw))
print("Muse instructions",len(readme),"links",len(hits),"errors",issues[:10])
if issues: sys.exit(2)
