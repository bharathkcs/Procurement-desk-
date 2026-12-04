import os
import tempfile

# Isolated DB, storage and outbox per test session, set before the app modules read settings.
_tmp = tempfile.mkdtemp(prefix="pdesk_test_")
os.environ["DATABASE_URL"] = os.getenv("TEST_DATABASE_URL", f"sqlite:///{_tmp}/test.db")
os.environ["STORAGE_DIR"] = f"{_tmp}/storage"
os.environ["OUTBOX_DIR"] = f"{_tmp}/outbox"
os.environ["SESSION_SECRET"] = "test-secret"
os.environ["SCHEDULER"] = "off"
os.environ["LLM_MODE"] = "off"             # tests never call a real model; LLM paths use recorded fixtures
os.environ["ADMIN_URL_TOKEN"] = "test-admin-token-0123456789abcdefghijklmnopqrstu"
os.environ["ADMIN_VIEW_TOKEN"] = "test-view-token-0123456789abcdefghijklmnopqrstuv"
