"""Fresh, offline rebuild. Exact CSV/JSON/dashboard comparison with packaged evidence."""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from lab.demo import demo
from lab.public import save
from lab.replay import replay
from .analyze import ROOT, rebuild
from .dashboard import render
from .verify import require


async def reproduce():
    def offline(*args, **kwargs):
        raise RuntimeError("network not allowed in offline rebuild")

    with TemporaryDirectory(prefix="usde-check-") as td, patch("socket.getaddrinfo", offline), \
            patch("socket.create_connection", offline), patch("socket.socket.connect",offline):
        folder = Path(td)
        rebuild(folder)
        save(folder / "paper.json",await demo())
        save(folder / "replay.json",replay())
        for src in folder.iterdir():
            expected = ROOT / "evidence" / src.name
            require(expected.read_bytes()==src.read_bytes(), "derived mismatch: "+src.name)
        print("Exact match", len(list(folder.iterdir())), "derived outputs")
        render(folder,folder/"report.html")
        require((folder/"report.html").read_bytes()==(ROOT/"先看这里.html").read_bytes(),"HTML drift")
        print("Exact offline HTML match")


if __name__ == "__main__":
    asyncio.run(reproduce())
