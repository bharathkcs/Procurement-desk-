"""`make eval-offline` (spec 11.7): run the full evaluation with outbound network blocked and prove no call left the machine.
Loopback is allowed (local DB/Redis). There is no local-LLM profile because no LLM is used in this release."""
from __future__ import annotations

import runpy
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
attempts: list[str] = []
_orig = socket.socket.connect


def guarded(self, addr):
    host = addr[0] if isinstance(addr, tuple) else str(addr)
    if isinstance(addr, tuple) and host not in ("127.0.0.1", "::1", "localhost"):
        attempts.append(f"{host}:{addr[1]}")
        raise ConnectionRefusedError(f"offline mode: blocked {host}")
    return _orig(self, addr)


socket.socket.connect = guarded
_getaddr = socket.getaddrinfo
socket.getaddrinfo = lambda host, *a, **k: (_getaddr(host, *a, **k) if host in ("localhost", "127.0.0.1", "::1", None)
                                            else (attempts.append(f"dns:{host}") or (_ for _ in ()).throw(socket.gaierror("offline mode"))))
code = 0
try:
    runpy.run_path(str(ROOT / "scripts/eval_agents.py"), run_name="__main__")
except SystemExit as e:
    code = e.code or 0
report = ["# Offline evaluation", "", "Same harness as `make eval`, with every non-loopback connection and DNS lookup blocked.", "",
          f"- Evaluation exit code: {code}", f"- Outbound connection attempts: {len(attempts)}" + (f" ({', '.join(attempts[:5])})" if attempts else ""),
          "- Cloud vs local comparison: not applicable (no LLM in this release; every model is local scikit-learn/NumPy)."]
(ROOT / "reports/offline_vs_cloud.md").write_text("\n".join(report) + "\n")
print("\n".join(report))
sys.exit(1 if attempts or code else 0)
