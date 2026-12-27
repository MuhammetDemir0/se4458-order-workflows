"""Helpers shared by the scripts: Terraform outputs and boto3 clients."""

import json
import subprocess
import threading
from functools import cache
from pathlib import Path

import boto3

ROOT = Path(__file__).resolve().parent.parent
INFRA = ROOT / "infra"
_LOCK = threading.RLock()  # creating boto3 clients from one session is not thread safe


@cache
def outputs() -> dict:
    """Read `terraform output -json` once (the deployed resource names)."""
    raw = subprocess.run(["terraform", f"-chdir={INFRA}", "output", "-json"], check=True, capture_output=True, text=True).stdout
    data = {k: v["value"] for k, v in json.loads(raw).items()}
    if not data:
        raise SystemExit("No Terraform outputs found. Run `terraform -chdir=infra apply` first.")
    return data


@cache
def session():
    return boto3.session.Session(region_name=outputs()["region"])


def client(name: str):
    with _LOCK:
        return session().client(name)


def table(output_name: str):
    with _LOCK:
        return session().resource("dynamodb").Table(outputs()[output_name])
