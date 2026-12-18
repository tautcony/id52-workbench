"""验证 ID-52 PLUS 与 ID-50 官方 DAT 的 RSA-2048/SHA-256 签名。

只读仓库根目录的 52PLUSE113.dat 与 50J105.dat，不启动模拟器。
公钥存放在 component1 的 ASCII 十六进制串中：512 位十六进制模数，后跟 NUL 和 6 位十六进制指数。
签名格式为 PKCS#1 v1.5（RSASSA-PKCS1-v1_5）+ SHA-256 DigestInfo。
"""
from __future__ import annotations

import argparse
import hashlib
import re
from pathlib import Path

from tools._id52 import dat

ROOT = Path(__file__).resolve().parents[2]
KEY_RE = re.compile(rb"([0-9A-Fa-f]{512})\x00([0-9A-Fa-f]{6})")
SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")


def _find_public_key(component1: bytes) -> tuple[str, str, int]:
    for match in KEY_RE.finditer(component1):
        modulus_hex = match.group(1).decode("ascii")
        exponent_hex = match.group(2).decode("ascii")
        if int(exponent_hex, 16) == 0x10001:
            return modulus_hex, exponent_hex, match.start()
    raise ValueError("component1 中未找到 RSA-2048 公钥十六进制串")


def verify_pkcs1_sha256(modulus_hex: str, exponent_hex: str,
                       signature: bytes, message: bytes) -> tuple[bool, bytes]:
    modulus = int(modulus_hex, 16)
    exponent = int(exponent_hex, 16)
    size = (modulus.bit_length() + 7) // 8
    if len(signature) != size:
        raise ValueError(f"签名长度 {len(signature)} 与模数长度 {size} 不符")
    encoded = pow(int.from_bytes(signature, "big"), exponent, modulus).to_bytes(size, "big")
    digest = hashlib.sha256(message).digest()
    padding_len = size - 3 - len(SHA256_DIGEST_INFO) - len(digest)
    expected = (b"\x00\x01" + b"\xff" * padding_len + b"\x00"
                + SHA256_DIGEST_INFO + digest)
    return encoded == expected, digest


def inspect(path: Path) -> dict:
    raw = dat.read_source(path)
    images, report = dat.unpack(raw, allow_id50=True)
    component1 = dict(images)["component1.bin"]
    modulus_hex, exponent_hex, key_offset = _find_public_key(component1)

    entries = []
    if report["model"] == "ID-50":
        for index, comp in enumerate(report["components"], 1):
            start = comp["offset"]
            end = start + comp["stored_size"]
            signature = bytes.fromhex(comp["signature_hex"])
            entries.append({
                "name": f"component{index}",
                "kind": "组件存储流",
                "message_offset": start,
                "message_size": comp["stored_size"],
                "signature_offset": end,
                "signature": signature,
                "message": raw[start:end],
            })
    if "signature_hex" in report:
        signature = bytes.fromhex(report["signature_hex"])
        entries.append({
            "name": "global",
            "kind": "整个文件（末尾 256 字节签名除外）",
            "message_offset": 0,
            "message_size": len(raw) - len(signature),
            "signature_offset": len(raw) - len(signature),
            "signature": signature,
            "message": raw[:-len(signature)],
        })

    results = []
    for entry in entries:
        verified, digest = verify_pkcs1_sha256(
            modulus_hex, exponent_hex, entry["signature"], entry["message"])
        results.append({
            "name": entry["name"],
            "kind": entry["kind"],
            "message_offset": entry["message_offset"],
            "message_size": entry["message_size"],
            "signature_offset": entry["signature_offset"],
            "sha256": digest.hex(),
            "verified": verified,
        })
    return {
        "file": str(path),
        "model": report["model"],
        "key_offset": key_offset,
        "modulus_hex": modulus_hex,
        "exponent": int(exponent_hex, 16),
        "signatures": results,
    }


def format_report(result: dict) -> list[str]:
    modulus = result["modulus_hex"].upper()
    lines = [
        f"文件    : {result['file']}",
        f"型号    : {result['model']}",
        f"公钥    : component1 偏移 {result['key_offset']:#x}，RSA-{len(modulus) * 4}-bit，e={result['exponent']}",
        f"模数    : {modulus}",
    ]
    for item in result["signatures"]:
        state = "通过" if item["verified"] else "失败"
        lines.append(
            f"签名    : {item['name']}  {item['kind']} "
            f"数据 [{item['message_offset']:#x}, {item['message_offset'] + item['message_size']:#x}) "
            f"签名@{item['signature_offset']:#x}  SHA-256={item['sha256']}  {state}")
    if not result["signatures"]:
        lines.append("签名    : 无（该 DAT 只有标准 2 字节机型 trailer 与各组件 MD5）")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", default=["52PLUSE113.dat", "50J105.dat"])
    args = parser.parse_args(argv)
    ok = True
    for name in args.files:
        path = Path(name)
        if not path.is_absolute() and not path.exists():
            path = ROOT / name
        result = inspect(path)
        for line in format_report(result):
            print(line)
        print()
        ok &= all(item["verified"] for item in result["signatures"])
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
