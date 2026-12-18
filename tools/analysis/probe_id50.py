"""只读检查 50J105.dat 的两段压缩流；RSA 签名见 probe_dat_signatures。"""

from pathlib import Path

from tools._id52 import dat


EXPECTED = (
    "f2ca42604bc6d54084fada880d31cd4e1101fe4fa1a406cec8fcc868535b28c9",
    "bca847efb22a61acd71ce796e1f3e4ddae015e1b164e08f1cd54fb6878074a0f",
)


def main():
    raw = Path("50J105.dat").read_bytes()
    images, report = dat.unpack(raw, allow_id50=True)
    print("DAT", report["input_sha256"])
    for (_, image), comp, expected in zip(images, report["components"], EXPECTED, strict=True):
        pos, size = comp["offset"], comp["stored_size"]
        block = raw[pos:pos + size]
        feedback = comp["autokey_feedback"]
        stream = dat.autokey_decode(block, feedback, 0x59)
        if dat.autokey_encode(stream, feedback, 0x59) != block:
            raise ValueError("回编码不一致")
        if comp["decoded_sha256"] != expected:
            raise ValueError("解码结果与 1.05 样本不一致")
        print(comp["versions"], hex(pos), hex(size), hex(len(image)), expected)
        print(image[:48], image[-16:].hex())
        for label in (b"Display", b"PTT Lock"):
            if label in image:
                offset = image.index(label)
                ptr = (0xFFE08000 + offset).to_bytes(4, "big")
                print(label, hex(offset), "candidate reference", hex(image.find(ptr)))
    print("trailer", report["trailer_hex"], "global_signature", len(report.get("signature_hex", "")) // 2)


if __name__ == "__main__":
    main()
