"""Server-only feed key provisioning and public-key wrapping for the publisher."""
import argparse
import base64
import json
import os
from pathlib import Path
import secrets
import stat
import tempfile
import threading

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

PRIVATE_FILE = "feed-private.pem"
KEY_SIZE = 3072
_env_lock = threading.Lock()


def _oaep():
    return padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None)


def _private(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or (os.name == "posix" and info.st_mode & 0o077):
        raise ValueError("服务器私钥必须为仅属主可读的普通文件，请检查权限。")
    key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size != KEY_SIZE:
        raise ValueError("服务器私钥格式不正确。")
    return key


def provision(home: Path) -> bytes:
    """Install a complete new private key only if the destination does not exist."""
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = home / PRIVATE_FILE
    if not path.exists() and not path.is_symlink():
        key = rsa.generate_private_key(public_exponent=65537, key_size=KEY_SIZE)
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
        with tempfile.TemporaryDirectory(dir=home) as temp:
            pending = Path(temp) / PRIVATE_FILE
            with os.fdopen(os.open(pending, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as output:
                output.write(pem)
                output.flush()
                os.fsync(output.fileno())
            try:
                # Windows rename and POSIX link both refuse to replace an existing file.
                if os.name == "nt":
                    os.rename(pending, path)
                else:
                    os.link(pending, path)
            except FileExistsError:
                pass
    return _private(path).public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)


def publish(public_key: Path, out: Path, *, offline=False) -> int:
    """Build the normal encrypted studio catalog and wrap its one-use password for the server."""
    from . import studio_publish, vault

    key = serialization.load_pem_public_key(public_key.read_bytes())
    if not isinstance(key, rsa.RSAPublicKey) or key.key_size != KEY_SIZE or key.public_numbers().e != 65537:
        raise ValueError("请使用 provision 输出的 RSA 公钥。")
    if (out.suffix.lower() != ".json" or out.resolve() == public_key.resolve()
            or out.resolve().is_relative_to(vault.DATA.resolve())):
        raise ValueError("请将加密目录输出到 web/data 以外的 JSON 文件。")
    prepare = None
    if not offline:
        from .studio_bundle import embed_previews
        prepare = embed_previews

    password = secrets.token_urlsafe(32)
    wrapped = key.encrypt(password.encode("ascii"), _oaep())
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as folder:
        temp = Path(folder) / "feed.json"
        with _env_lock:
            original = os.environ.get("STUDIO_ACCESS_KEY")
            try:
                os.environ["STUDIO_ACCESS_KEY"] = password
                count = studio_publish.publish(temp, prepare_papers=prepare)
            finally:
                if original is None:
                    os.environ.pop("STUDIO_ACCESS_KEY", None)
                else:
                    os.environ["STUDIO_ACCESS_KEY"] = original
        blob = json.loads(temp.read_bytes())
        blob["wrapped"] = base64.b64encode(wrapped).decode("ascii")
        temp.write_text(json.dumps(blob, separators=(",", ":")), encoding="utf-8")
        temp.replace(out)
    return count


def unwrap(home: Path, raw: bytes) -> str:
    try:
        wrapped = base64.b64decode(json.loads(raw)["wrapped"], validate=True)
        key = _private(home / PRIVATE_FILE)
        return key.decrypt(wrapped, _oaep()).decode("ascii")
    except (OSError, ValueError, KeyError, TypeError, UnsupportedAlgorithm, RecursionError):
        raise ValueError("无法解封服务器论文库，请检查服务器密钥及目录版本。") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description="配置服务器论文库密钥或构建加密目录。")
    commands = parser.add_subparsers(dest="action", required=True)
    init = commands.add_parser("provision")
    init.add_argument("--home", type=Path, required=True)
    send = commands.add_parser("publish", help="生成供服务器读取的密文文件，不上传。")
    send.add_argument("--public-key", type=Path, required=True)
    send.add_argument("--out", type=Path, required=True)
    send.add_argument("--offline", action="store_true", help="跳过下载和内嵌预览图。")
    args = parser.parse_args(argv)
    try:
        if args.action == "provision":
            print(provision(args.home).decode("ascii"), end="")
        else:
            count = publish(args.public_key, args.out, offline=args.offline)
            print(f"已生成服务器加密目录，共 {count} 篇论文。")
    except (OSError, TypeError, ValueError, UnsupportedAlgorithm):
        if args.action == "provision":
            parser.error("无法配置服务器密钥，请检查目录权限及已有私钥格式。")
        parser.error("无法生成加密目录，请检查公钥、日报数据、访问配置及输出路径。")


if __name__ == "__main__":
    main()
