"""A1: email filing >= 95% (AC-A1.1), unsafe ZIP rejected + EICAR blocked (AC-A1.2), token hashing (AC-03.1)."""
import io
import json
import zipfile

import pytest

from app.agents.a1_intake.email_match import match_email
from app.agents.a1_intake.files import EICAR, UploadRejected, check_files
from app.agents.a1_intake.tokens import hash_token, new_token
from app.config import REPO_ROOT

DATA = json.loads((REPO_ROOT / "datasets/holdout/intake_emails_SYNTHETIC.json").read_text())


def test_email_filing_rate():
    pk = {c: {} for c in DATA["open_packages"]}
    ok = 0
    for e in DATA["emails"]:
        m = match_email(e["sender"], e["subject"], e["body"], e["has_attachments"], pk, DATA["invites"])
        got = m.package_code if m.status == "matched" else m.status
        ok += got == e["expected"]
    assert ok / len(DATA["emails"]) >= 0.95, ok


def _zip(entries):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for n, d in entries:
            z.writestr(n, d)
    return b.getvalue()


PDF = (REPO_ROOT / "sample_docs/bid_vendor_A.pdf").read_bytes()


def test_zip_traversal_rejected():
    with pytest.raises(UploadRejected, match="unsafe path"):
        check_files([("bid.zip", _zip([("../../etc/passwd.pdf", PDF)]))])


def test_eicar_blocked():
    with pytest.raises(UploadRejected, match="virus"):
        check_files([("x.pdf", b"%PDF-1.4\n" + EICAR)])
    with pytest.raises(UploadRejected, match="virus"):
        check_files([("bid.zip", _zip([("a.pdf", b"%PDF-1.4 " + EICAR)]))])


def test_type_by_content_and_nesting():
    with pytest.raises(UploadRejected, match="type"):
        check_files([("evil.pdf", b"MZ\x90\x00")])
    ok = check_files([("bid.zip", _zip([("a.pdf", PDF), ("inner.zip", _zip([("b.pdf", PDF)]))]))])
    assert [f.name for f in ok] == ["a.pdf", "b.pdf"]
    with pytest.raises(UploadRejected, match="nested"):
        check_files([("z.zip", _zip([("i.zip", _zip([("j.zip", _zip([("c.pdf", PDF)]))]))]))])


def test_token_stored_as_hash_only():
    tok, h = new_token()
    assert len(tok) >= 43 and h == hash_token(tok) and tok not in h and len(h) == 64
