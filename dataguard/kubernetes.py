"""Run the DataGuard recovery Job in a disposable kind cluster."""

import argparse
import hashlib
import json
import os
import platform
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
KIND_VERSION = "v0.32.0"
KUBE_VERSION = "v1.36.1"
NODE_IMAGE = (
    "kindest/node:v1.36.1@sha256:3489c7674813ba5d8b1a9977baea8a6e553784dab7b84759d1014dbd78f7ebd5"
)
CHECKSUMS = {
    "windows": (
        "0bcb2d1cfedc1912d664014db716937e8a0e843e91c6807b4db2025dbc8989fa",
        "538f4229eee91a17b34724da7daade7687393d6988e33b723c6c306572c13900",
    ),
    "linux": (
        "50030de23cf40a18505f20426f6a8506bedf13c6e509244bd1fa9463721b0f54",
        "629d3f410e09bf49b64ae7079f7f0bda1191efed311f7d37fdbab0ad5b0ec2b7",
    ),
}


def pinned_tool(cache, name, url, expected):
    binary = cache / name
    if binary.is_file():
        with binary.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() == expected:
                return str(binary)
    with TemporaryDirectory(dir=cache) as staging:
        candidate = Path(staging) / name
        digest = hashlib.sha256()
        with urlopen(url, timeout=45) as response, candidate.open("wb") as output:
            while chunk := response.read(1024 * 1024):
                digest.update(chunk)
                output.write(chunk)
        if digest.hexdigest() != expected:
            raise RuntimeError(f"SHA-256 mismatch for {name}")
        candidate.chmod(0o755)
        candidate.replace(binary)
    return str(binary)


def download_tools():
    system = platform.system().lower()
    if system not in CHECKSUMS or platform.machine().lower() not in {"amd64", "x86_64"}:
        raise ValueError("The kind demo supports Windows and Linux on x86-64")
    suffix = ".exe" if system == "windows" else ""
    cache = PROJECT / "artifacts" / "kube-tools"
    cache.mkdir(parents=True, exist_ok=True)
    kind_sha, kube_sha = CHECKSUMS[system]
    return (
        pinned_tool(
            cache,
            f"kind-{KIND_VERSION}{suffix}",
            f"https://github.com/kubernetes-sigs/kind/releases/download/{KIND_VERSION}/kind-{system}-amd64",
            kind_sha,
        ),
        pinned_tool(
            cache,
            f"kubectl-{KUBE_VERSION}{suffix}",
            f"https://dl.k8s.io/release/{KUBE_VERSION}/bin/{system}/amd64/kubectl{suffix}",
            kube_sha,
        ),
    )


def run(*args, env=None, stdin=None, timeout=60, sensitive=False):
    result = subprocess.run(
        args,
        cwd=PROJECT,
        env=env,
        input=stdin,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    if result.returncode:
        details = "" if sensitive else f"\n{result.stdout[-3000:]}\n{result.stderr[-3000:]}"
        raise RuntimeError(f"{Path(args[0]).stem} {args[1]} exited {result.returncode}{details}")
    return result.stdout


def deploy(kube, env, image):
    def kubectl(*args, **kwargs):
        return run(kube, *args, env=env, **kwargs)

    version = json.loads(kubectl("version", "-o", "json"))
    if version["serverVersion"]["gitVersion"] != KUBE_VERSION:
        raise RuntimeError("Unexpected Kubernetes server version")
    kubectl("create", "namespace", "dataguard")
    password = uuid4().hex
    secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "dataguard-postgres"},
        "stringData": {
            "password": password,
            "dsn": f"host=postgres dbname=dataguard user=dataguard password={password}",
        },
    }

    def in_namespace(*args, **kwargs):
        return kubectl(*args, "--namespace", "dataguard", **kwargs)

    in_namespace("apply", "-f", "-", stdin=json.dumps(secret), sensitive=True)
    in_namespace("apply", "-f", "kubernetes/postgres.yaml")
    in_namespace("rollout", "status", "deployment/postgres", "--timeout=180s", timeout=195)
    job = kubectl(
        "set", "image", "--local", "-f", "kubernetes/job.yaml", f"dataguard={image}", "-o", "json"
    )
    in_namespace("apply", "-f", "-", stdin=job)
    in_namespace(
        "wait", "--for=condition=complete", "job/dataguard-recovery", "--timeout=100s", timeout=115
    )
    report = json.loads(in_namespace("logs", "job/dataguard-recovery"))
    service = json.loads(in_namespace("get", "service/postgres", "-o", "json"))["spec"]
    if (
        service["type"] != "ClusterIP"
        or service.get("externalIPs")
        or report["counts"]["orders"] != 2
        or report["alert"]["quarantined_count"] != 2
        or report["counts"]["recovered"] != 1
        or report["accepted_amount_minor"] != 850
        or not report["rollback_verified"]
        or not report["replay_verified"]
    ):
        raise RuntimeError("Kubernetes recovery output did not match the local contract")
    return {
        "scope": "one disposable local kind cluster and a synthetic recovery Job",
        "kind": KIND_VERSION,
        "kubernetes": version["serverVersion"]["gitVersion"],
        "postgres_service": service["type"],
        "job_completed": True,
        "recovery": report,
    }


def verify():
    kind, kube = download_tools()
    cluster = f"dataguard-{uuid4().hex[:10]}"
    image = f"dataguard:{cluster}"
    with TemporaryDirectory(prefix="dataguard-kind-") as scratch:
        kubeconfig = str(Path(scratch) / "kubeconfig")
        env = {**os.environ, "KUBECONFIG": kubeconfig}
        if cluster in run(kind, "get", "clusters", env=env).splitlines():
            raise RuntimeError("Generated cluster name already exists")
        run("docker", "build", "-t", image, ".", timeout=360)
        try:
            run(
                kind,
                "create",
                "cluster",
                "--name",
                cluster,
                "--image",
                NODE_IMAGE,
                "--kubeconfig",
                kubeconfig,
                "--wait",
                "180s",
                env=env,
                timeout=260,
            )
            run(kind, "load", "docker-image", "--name", cluster, image, env=env, timeout=160)
            report = deploy(kube, env, image)
        finally:
            try:
                run(kind, "delete", "cluster", "--name", cluster, env=env, timeout=120)
                if cluster in run(kind, "get", "clusters", env=env).splitlines():
                    raise RuntimeError("Temporary kind cluster still exists")
            finally:
                run("docker", "image", "rm", image)
    return {**report, "cluster_removed": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        report = verify()
        payload = json.dumps(report, indent=2) + "\n"
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(payload, encoding="utf-8")
        print(payload, end="")
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
