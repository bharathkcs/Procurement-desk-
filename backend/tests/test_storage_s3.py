"""S3 / MinIO backend against a local S3-compatible server (moto)."""
import os
import socket
import subprocess
import sys
import tempfile
import time

import pytest


def test_demo_on_s3_storage():
    pytest.importorskip("moto")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = subprocess.Popen([sys.executable, "-m", "moto.server", "-p", str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    tmp = tempfile.mkdtemp()
    env = {**os.environ, "S3_BUCKET": "pdesk-test", "S3_ENDPOINT": f"http://127.0.0.1:{port}", "S3_ACCESS_KEY": "x", "S3_SECRET_KEY": "y",
           "S3_CACHE_DIR": f"{tmp}/cache", "DATABASE_URL": f"sqlite:///{tmp}/s3.db", "STORAGE_DIR": f"{tmp}/unused", "OUTBOX_DIR": f"{tmp}/o"}
    try:
        time.sleep(1.5)
        code = r'''
import boto3, os, shutil
from fastapi.testclient import TestClient
from app.main import app
with TestClient(app) as c:
    c.post("/api/v1/identify", json={"name": "S3 T", "email": "s3@example.com"})
    pid = c.post("/api/v1/projects/demo").json()["id"]
    pk = c.get(f"/api/v1/projects/{pid}/packages").json()[0]
    lev = c.get(f"/api/v1/packages/{pk['id']}/leveling").json()["result"]["recommended"]["vendor"]
    shutil.rmtree(os.environ["S3_CACHE_DIR"])                      # force a re-download from S3
    d = c.get(f"/api/v1/documents/by-name/{pid}/bid_vendor_B.pdf").json()
    png = c.get(f"/api/v1/documents/{d['id']}/page/2.png").status_code
    ready = c.get("/api/v1/readyz").json()
s3 = boto3.client("s3", endpoint_url=os.environ["S3_ENDPOINT"], aws_access_key_id="x", aws_secret_access_key="y", region_name="us-east-1")
n = s3.list_objects_v2(Bucket="pdesk-test")["KeyCount"]
print("RESULT", lev, png, ready["storage"], ready["storage_backend"], n, os.path.exists(os.environ["STORAGE_DIR"]))
'''
        out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=120).stdout
        assert "RESULT Vendor C Power Systems (synthetic) 200 ok s3 9 False" in out, out
    finally:
        srv.kill()
