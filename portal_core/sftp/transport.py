"""Pluggable file delivery transports (local staging, SFTP, S3/R2)."""
from __future__ import annotations

import base64
import hashlib
import io
import os
import posixpath
import shutil
import stat
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from portal_core.constants import ARCHIVE_DIRECTORY
from portal_core.utils.logger import app_logger as log


class TransferError(RuntimeError):
    """Raised when a transport fails to deliver or verify a file."""


@dataclass(frozen=True)
class TransferResult:
    """Outcome of a single file delivery."""

    backend: str
    local_path: str
    remote_path: str
    size_bytes: int
    sha256: str
    endpoint: Optional[str] = None
    etag: Optional[str] = None
    metadata: dict[str, Any] = field(default_factory=dict)


def compute_sha256_and_size(local_path: Path) -> tuple[str, int]:
    """Stream a local file and return (sha256_hex, size_bytes)."""
    if not local_path.is_file():
        raise TransferError(f"Local file does not exist: {local_path}")

    digest = hashlib.sha256()
    size_bytes = 0
    with local_path.open("rb") as fh:
        while chunk := fh.read(128 * 1024):
            digest.update(chunk)
            size_bytes += len(chunk)
    return digest.hexdigest(), size_bytes


def _sanitize_relative_remote_path(remote_path: str) -> str:
    clean = str(remote_path).strip().lstrip("/")
    if not clean:
        raise ValueError("remote_path cannot be empty.")
    norm = posixpath.normpath(clean)
    if norm in (".", "..") or ".." in norm.split("/"):
        raise ValueError(f"Refusing path traversal in remote_path: {remote_path}")
    return norm


class StorageTransport(ABC):
    """Abstract interface for delivering verified clean artifacts."""

    backend_name: str

    @abstractmethod
    def upload(
        self,
        local_path: Path | str,
        remote_path: str,
        *,
        expected_sha256: Optional[str] = None,
        metadata: Optional[dict[str, str]] = None,
    ) -> TransferResult:
        """Deliver local_path to remote_path and return a TransferResult."""

    @abstractmethod
    def exists(self, remote_path: str) -> bool:
        """Return True if remote_path exists on the target storage."""

    def close(self) -> None:
        """Release any open network connections."""

    def __enter__(self) -> "StorageTransport":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()


class LocalDirectoryTransport(StorageTransport):
    """
    Safe staging/dev transport that delivers bundles into ARCHIVE_DIRECTORY
    using atomic .part -> os.replace writes.
    """

    backend_name = "local"

    def __init__(self, base_dir: Path | str) -> None:
        self.base_dir = Path(base_dir).resolve()

    def _resolve_target(self, remote_path: str) -> Path:
        rel = _sanitize_relative_remote_path(remote_path)
        target = (self.base_dir / rel).resolve()
        try:
            target.relative_to(self.base_dir)
        except ValueError as exc:
            raise TransferError(f"Target escaped local archive base_dir: {target}") from exc
        return target

    def upload(
        self,
        local_path: Path | str,
        remote_path: str,
        *,
        expected_sha256: Optional[str] = None,
        metadata: Optional[dict[str, str]] = None,
    ) -> TransferResult:
        src = Path(local_path)
        sha256_hex, size_bytes = compute_sha256_and_size(src)
        if expected_sha256 and sha256_hex.lower() != expected_sha256.lower():
            raise TransferError(
                f"SHA-256 mismatch for {src.name}: expected {expected_sha256}, got {sha256_hex}"
            )

        target = self._resolve_target(remote_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_target = target.with_name(f"{target.name}.part")
        try:
            shutil.copy2(src, tmp_target)
            os.replace(tmp_target, target)
        except Exception as exc:
            tmp_target.unlink(missing_ok=True)
            raise TransferError(f"Local staging copy failed for {target}: {exc}") from exc

        return TransferResult(
            backend=self.backend_name,
            local_path=str(src),
            remote_path=str(target.relative_to(self.base_dir)),
            size_bytes=size_bytes,
            sha256=sha256_hex,
            endpoint=f"file://{self.base_dir}",
            metadata=dict(metadata or {}),
        )

    def exists(self, remote_path: str) -> bool:
        return self._resolve_target(remote_path).is_file()


class SFTPTransport(StorageTransport):
    """SFTP adapter backed by paramiko with atomic .part -> posix_rename."""

    backend_name = "sftp"

    def __init__(
        self,
        host: str,
        username: str,
        *,
        port: int = 22,
        password: Optional[str] = None,
        private_key: Optional[str] = None,
        key_filename: Optional[str] = None,
        passphrase: Optional[str] = None,
        host_key: Optional[str] = None,
        known_hosts_path: Optional[str] = None,
        base_dir: str = "",
        timeout: float = 30.0,
        atomic_rename: bool = True,
        disabled_pubkeys: Optional[list[str]] = None,
    ) -> None:
        if not host or not username:
            raise TransferError("SFTPTransport requires both 'host' and 'username'.")
        self.host = host
        self.port = int(port)
        self.username = username
        self.password = password
        self.private_key = private_key
        self.key_filename = key_filename
        self.passphrase = passphrase
        self.host_key = host_key
        self.known_hosts_path = known_hosts_path
        self.base_dir = str(base_dir or "").rstrip("/")
        self.timeout = float(timeout)
        self.atomic_rename = bool(atomic_rename)
        self.disabled_pubkeys = disabled_pubkeys
        self._ssh = None
        self._sftp = None

    @staticmethod
    def _load_inline_pkey(paramiko_mod, raw_key: str, passphrase: Optional[str]):
        text = raw_key.strip()
        if "BEGIN " not in text:
            text = (
                "-----BEGIN OPENSSH PRIVATE KEY-----\n"
                f"{text}\n"
                "-----END OPENSSH PRIVATE KEY-----\n"
            )
        last_err = None
        for cls_name in ("Ed25519Key", "RSAKey", "ECDSAKey"):
            key_cls = getattr(paramiko_mod, cls_name, None)
            if key_cls is None:
                continue
            try:
                return key_cls.from_private_key(io.StringIO(text), password=passphrase)
            except Exception as exc:
                last_err = exc
        raise TransferError(f"Could not parse inline SSH private key: {last_err}")

    def _connect(self):
        if self._sftp is not None:
            return self._sftp

        import paramiko

        ssh = paramiko.SSHClient()
        if self.host_key:
            parts = self.host_key.strip().split()
            if len(parts) < 2:
                raise TransferError("Invalid SFTP host_key format; expected '<key_type> <base64>'.")
            key_type, key_b64 = parts[0], parts[1]
            key_obj = paramiko.PKey.from_type_string(key_type, base64.decodebytes(key_b64.encode()))
            ssh.get_host_keys().add(hostname=self.host, keytype=key_type, key=key_obj)
            if self.port != 22:
                ssh.get_host_keys().add(
                    hostname=f"[{self.host}]:{self.port}", keytype=key_type, key=key_obj
                )
            ssh.set_missing_host_key_policy(paramiko.RejectPolicy())
        elif self.known_hosts_path:
            ssh.load_host_keys(self.known_hosts_path)
            ssh.set_missing_host_key_policy(paramiko.RejectPolicy())
        else:
            log.warning(
                "SFTPTransport connecting to %s without host_key/known_hosts_path; "
                "configure <PREFIX>_SFTP_HOST_KEY in production.",
                self.host,
            )
            ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        pkey = (
            self._load_inline_pkey(paramiko, self.private_key, self.passphrase)
            if self.private_key
            else None
        )
        connect_kwargs: dict[str, Any] = {
            "hostname": self.host,
            "port": self.port,
            "username": self.username,
            "password": self.password,
            "pkey": pkey,
            "key_filename": self.key_filename,
            "passphrase": self.passphrase,
            "timeout": self.timeout,
            "allow_agent": False,
            "look_for_keys": False,
        }
        if self.disabled_pubkeys:
            connect_kwargs["disabled_algorithms"] = {"pubkeys": list(self.disabled_pubkeys)}

        try:
            ssh.connect(**connect_kwargs)
            self._ssh = ssh
            self._sftp = ssh.open_sftp()
            return self._sftp
        except Exception as exc:
            ssh.close()
            raise TransferError(f"SFTP connection to {self.host}:{self.port} failed: {exc}") from exc

    def _resolve_remote_path(self, remote_path: str) -> str:
        rel = _sanitize_relative_remote_path(remote_path)
        if self.base_dir:
            return posixpath.join(self.base_dir, rel)
        return rel

    def _ensure_remote_dir(self, sftp, remote_dir: str) -> None:
        if not remote_dir or remote_dir in (".", "/"):
            return
        current = "/" if remote_dir.startswith("/") else ""
        for part in remote_dir.split("/"):
            if not part:
                continue
            current = posixpath.join(current, part) if current else part
            try:
                st = sftp.stat(current)
                if not stat.S_ISDIR(st.st_mode):
                    raise TransferError(f"Remote path exists and is not a directory: {current}")
            except FileNotFoundError:
                sftp.mkdir(current)

    def upload(
        self,
        local_path: Path | str,
        remote_path: str,
        *,
        expected_sha256: Optional[str] = None,
        metadata: Optional[dict[str, str]] = None,
    ) -> TransferResult:
        src = Path(local_path)
        sha256_hex, size_bytes = compute_sha256_and_size(src)
        if expected_sha256 and sha256_hex.lower() != expected_sha256.lower():
            raise TransferError(
                f"SHA-256 mismatch for {src.name}: expected {expected_sha256}, got {sha256_hex}"
            )

        target = self._resolve_remote_path(remote_path)
        remote_dir = posixpath.dirname(target)
        sftp = self._connect()
        try:
            self._ensure_remote_dir(sftp, remote_dir)
            if self.atomic_rename:
                tmp_target = f"{target}.part"
                sftp.put(str(src), tmp_target, confirm=True)
                try:
                    sftp.posix_rename(tmp_target, target)
                except IOError:
                    try:
                        sftp.remove(target)
                    except FileNotFoundError:
                        pass
                    sftp.rename(tmp_target, target)
            else:
                sftp.put(str(src), target, confirm=True)
        except Exception as exc:
            raise TransferError(f"SFTP upload failed for {target}: {exc}") from exc

        return TransferResult(
            backend=self.backend_name,
            local_path=str(src),
            remote_path=target,
            size_bytes=size_bytes,
            sha256=sha256_hex,
            endpoint=f"sftp://{self.host}:{self.port}",
            metadata=dict(metadata or {}),
        )

    def exists(self, remote_path: str) -> bool:
        target = self._resolve_remote_path(remote_path)
        sftp = self._connect()
        try:
            sftp.stat(target)
            return True
        except FileNotFoundError:
            return False

    def close(self) -> None:
        if self._sftp is not None:
            try:
                self._sftp.close()
            finally:
                self._sftp = None
        if self._ssh is not None:
            try:
                self._ssh.close()
            finally:
                self._ssh = None


class S3CompatibleTransport(StorageTransport):
    """S3-compatible object storage adapter (AWS S3, Cloudflare R2, MinIO)."""

    backend_name = "s3"

    def __init__(
        self,
        bucket: str,
        *,
        prefix: str = "",
        endpoint_url: Optional[str] = None,
        region_name: Optional[str] = None,
        access_key_id: Optional[str] = None,
        secret_access_key: Optional[str] = None,
    ) -> None:
        if not bucket:
            raise TransferError("S3CompatibleTransport requires a 'bucket' name.")
        self.bucket = bucket
        self.prefix = str(prefix or "").strip("/")
        self.endpoint_url = endpoint_url
        self.region_name = region_name
        self.access_key_id = access_key_id
        self.secret_access_key = secret_access_key
        self._client = None

    def _get_client(self):
        if self._client is not None:
            return self._client
        import boto3

        kwargs: dict[str, Any] = {}
        if self.endpoint_url:
            kwargs["endpoint_url"] = self.endpoint_url
        if self.region_name:
            kwargs["region_name"] = self.region_name
        if self.access_key_id and self.secret_access_key:
            kwargs["aws_access_key_id"] = self.access_key_id
            kwargs["aws_secret_access_key"] = self.secret_access_key

        self._client = boto3.client("s3", **kwargs)
        return self._client

    def _resolve_key(self, remote_path: str) -> str:
        rel = _sanitize_relative_remote_path(remote_path)
        return f"{self.prefix}/{rel}" if self.prefix else rel

    def upload(
        self,
        local_path: Path | str,
        remote_path: str,
        *,
        expected_sha256: Optional[str] = None,
        metadata: Optional[dict[str, str]] = None,
    ) -> TransferResult:
        src = Path(local_path)
        sha256_hex, size_bytes = compute_sha256_and_size(src)
        if expected_sha256 and sha256_hex.lower() != expected_sha256.lower():
            raise TransferError(
                f"SHA-256 mismatch for {src.name}: expected {expected_sha256}, got {sha256_hex}"
            )

        key = self._resolve_key(remote_path)
        obj_metadata = {str(k): str(v) for k, v in (metadata or {}).items()}
        obj_metadata["sha256"] = sha256_hex

        client = self._get_client()
        try:
            with src.open("rb") as fh:
                resp = client.put_object(
                    Bucket=self.bucket,
                    Key=key,
                    Body=fh,
                    Metadata=obj_metadata,
                )
        except Exception as exc:
            raise TransferError(f"S3 upload failed for s3://{self.bucket}/{key}: {exc}") from exc

        return TransferResult(
            backend=self.backend_name,
            local_path=str(src),
            remote_path=key,
            size_bytes=size_bytes,
            sha256=sha256_hex,
            endpoint=self.endpoint_url or f"s3://{self.bucket}",
            etag=resp.get("ETag"),
            metadata=obj_metadata,
        )

    def exists(self, remote_path: str) -> bool:
        key = self._resolve_key(remote_path)
        client = self._get_client()
        try:
            client.head_object(Bucket=self.bucket, Key=key)
            return True
        except Exception as exc:
            code = getattr(exc, "response", {}).get("Error", {}).get("Code")
            if code in ("404", "NoSuchKey", "NotFound"):
                return False
            raise TransferError(f"S3 head_object failed for s3://{self.bucket}/{key}: {exc}") from exc

    def close(self) -> None:
        self._client = None


def resolve_transport_settings(
    archive_key: str,
    archive_config: Optional[dict[str, Any]] = None,
) -> tuple[str, dict[str, Any]]:
    """
    Merge config.yaml archive.transport settings with <ENV_PREFIX>_* environment
    variables so secrets never live in config.yaml.
    """
    cfg = dict((archive_config or {}).get("transport") or {})
    prefix = str(cfg.get("env_prefix") or archive_key).strip().upper()

    def _env(suffix: str, fallback_env: Optional[str] = None, default: Any = None) -> Any:
        val = os.environ.get(f"{prefix}_{suffix}")
        if val not in (None, ""):
            return val
        if fallback_env:
            fb = os.environ.get(fallback_env)
            if fb not in (None, ""):
                return fb
        return default

    backend = (
        str(_env("BACKEND", default=cfg.get("backend") or "local"))
        .strip()
        .lower()
    )

    resolved: dict[str, Any] = {
        "archive_key": archive_key,
        "local_dir": _env(
            "LOCAL_DIR",
            default=cfg.get("local_dir") or str(Path(ARCHIVE_DIRECTORY) / archive_key),
        ),
        "host": _env("SFTP_HOST", default=cfg.get("host", "")),
        "port": int(_env("SFTP_PORT", default=cfg.get("port", 22))),
        "username": _env("SFTP_USER", default=cfg.get("username", "")),
        "password": _env("SFTP_PASSWORD", default=cfg.get("password")),
        "private_key": _env("SFTP_KEY", default=cfg.get("private_key")),
        "key_filename": _env("SFTP_KEY_PATH", default=cfg.get("key_filename")),
        "passphrase": _env("SFTP_KEY_PASSPHRASE", default=cfg.get("passphrase")),
        "host_key": _env("SFTP_HOST_KEY", fallback_env="SFTP_HOST_KEY", default=cfg.get("host_key")),
        "known_hosts_path": _env("SFTP_KNOWN_HOSTS_PATH", default=cfg.get("known_hosts_path")),
        "base_dir": _env("SFTP_BASE_DIR", default=cfg.get("base_dir", "")),
        "atomic_rename": str(_env("ATOMIC_RENAME", default=cfg.get("atomic_rename", True))).strip().lower()
        in ("true", "1", "yes"),
        "disabled_pubkeys": cfg.get("disabled_pubkeys"),
        "bucket": _env("S3_BUCKET", default=cfg.get("bucket", "")),
        "prefix": _env("S3_PREFIX", default=cfg.get("prefix", "")),
        "endpoint_url": _env("S3_ENDPOINT_URL", default=cfg.get("endpoint_url")),
        "region_name": _env("S3_REGION", fallback_env="AWS_REGION", default=cfg.get("region_name")),
        "access_key_id": _env("S3_ACCESS_KEY_ID", fallback_env="AWS_ACCESS_KEY_ID"),
        "secret_access_key": _env("S3_SECRET_ACCESS_KEY", fallback_env="AWS_SECRET_ACCESS_KEY"),
    }
    return backend, resolved


def get_storage_transport(
    backend: str,
    settings: Optional[dict[str, Any]] = None,
) -> StorageTransport:
    """Instantiate the requested StorageTransport adapter."""
    cfg = settings or {}
    chosen = str(backend or "local").strip().lower()

    if chosen == "local":
        base_dir = cfg.get("local_dir") or str(
            Path(ARCHIVE_DIRECTORY) / str(cfg.get("archive_key") or "default")
        )
        return LocalDirectoryTransport(base_dir=base_dir)

    if chosen == "sftp":
        return SFTPTransport(
            host=cfg.get("host", ""),
            port=int(cfg.get("port", 22)),
            username=cfg.get("username", ""),
            password=cfg.get("password"),
            private_key=cfg.get("private_key"),
            key_filename=cfg.get("key_filename"),
            passphrase=cfg.get("passphrase"),
            host_key=cfg.get("host_key"),
            known_hosts_path=cfg.get("known_hosts_path"),
            base_dir=cfg.get("base_dir", ""),
            atomic_rename=bool(cfg.get("atomic_rename", True)),
            disabled_pubkeys=cfg.get("disabled_pubkeys"),
        )

    if chosen in ("s3", "r2"):
        return S3CompatibleTransport(
            bucket=cfg.get("bucket", ""),
            prefix=cfg.get("prefix", ""),
            endpoint_url=cfg.get("endpoint_url"),
            region_name=cfg.get("region_name"),
            access_key_id=cfg.get("access_key_id"),
            secret_access_key=cfg.get("secret_access_key"),
        )

    raise ValueError(
        f"Unknown transport backend '{chosen}'. Expected one of: 'local', 'sftp', 's3', 'r2'."
    )