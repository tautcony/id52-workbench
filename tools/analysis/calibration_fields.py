"""Render the 1.27 calibration map from the stock ROM and a logical EEPROM dump."""

from collections import Counter
from pathlib import Path
from struct import iter_unpack, unpack_from

BASE, CACHE, SIZE = 0x3FA80, 0x42810, 0x37C

LABEL_NOTES = {
    "REF1": "55.95 MHz 参考频校 (DA5 REF1C)",
    "REF2": "57.6 MHz 参考频校 (DA6 REF2C)",
    "ID5": "5.5 V 驱动级 Q18 静流 (DA1 ISET1, 20 mA)",
    "IP5": "5.5 V 功放级 Q22 静流 (DA2 ISET2, 100 mA)",
    "ID7": "7.4 V 驱动级 Q18 静流 (DA1 ISET1; 副=供电采样)",
    "IP7": "7.4 V 功放级 Q22 静流 (DA2 ISET2; 副=供电采样)",
    "PO5": "5.5 V 发射功率 0.1 W (DA3 PSET)",
    "PO7": "7.4 V 发射功率 (DA3 PSET; 副=供电, 采=TXI-V 功放电流)",
    "MFM": "FM 调制频偏 (4.2 kHz)",
    "MDV": "DV 调制频偏 (1.05 kHz)",
    "MDT": "DTCS 亚音频偏 (0.75 kHz)",
    "MCT": "CTCSS 亚音频偏 (0.75 kHz)",
    "MDM": "DTMF 频偏 (3.5 kHz)",
    "MET": "欧洲 1750 Hz 呼叫音频偏 (3.5 kHz)",
    "SC0": "S 表零刻度",
    "SC3": "S 表 S3 刻度",
    "SCF": "S 表满刻度",
    "S3": "S 表 S3 刻度 (−113 dBm)",
    "WSQ": "WFM 广播静噪门限 (−133 dBm)",
    "NSQL": "噪声静噪门限 (FM −133 / AM −130 dBm)",
    "PT": "PA 过温回退退出阈值 (TTEMP >> 2)",
    "PT2": "PA 过温降功阈值 (TTEMP >> 2, DA3 −5)",
    "PT3": "PA 过温禁发阈值 (TTEMP >> 2)",
    "PIV": "VHF 发射过流保护裕量 (叠加工流基准)",
    "PIU": "UHF 发射过流保护裕量 (叠加工流基准)",
    "PPVL": "VHF 低于带下沿功率偏移 (^0x80)",
    "PPVH": "VHF 高于带上沿功率偏移 (^0x80)",
    "PPUL": "UHF 低于带下沿功率偏移 (^0x80)",
    "PPUH": "UHF 高于带上沿功率偏移 (^0x80)",
    "DTL": "频偏低温补偿 (TEMP<=172, ^0x80)",
    "DTH": "频偏高温补偿 (TEMP>172, ^0x80)",
    "VOL": "机身/有线麦 VOX 1 级门限 (IC2.PC1)",
    "VOM": "机身/有线麦 VOX 5 级门限 (IC2.PC1)",
    "VOH": "机身/有线麦 VOX 10 级门限 (IC2.PC1)",
    "VBL": "蓝牙麦 VOX 1 级门限 (IC2.PC1)",
    "VBM": "蓝牙麦 VOX 5 级门限 (IC2.PC1)",
    "VBH": "蓝牙麦 VOX 10 级门限 (IC2.PC1)",
    "NOFF": "窄带静噪偏移 (FM-N/AM-N, ^0x80)",
    "TL": "温补低温拐点 (TEMP >> 2)",
    "TM": "温补常温零点 (TEMP >> 2)",
    "TH": "温补高温拐点 (TEMP >> 2)",
    "STL": "S 表低温补偿 (^0x80)",
    "STH": "S 表高温补偿 (^0x80)",
    "NTL": "噪声静噪低温补偿 (^0x80)",
    "NTH": "噪声静噪高温补偿 (^0x80)",
    "SFL": "S 表低端频补 (^0x80)",
    "SFH": "S 表高端频补 (^0x80)",
    "NFL": "噪声静噪低端频补 (^0x80)",
    "NFH": "噪声静噪高端频补 (^0x80)",
    "PFL": "LMX2571 PLL 参数 (Sub-CPU TX+29)",
    "PFH": "LMX2571 PLL 参数 (Sub-CPU TX+30)",
    "LR4": "LMX2571 PLL 参数 (Sub-CPU TX+31)",
    "LR3": "LMX2571 PLL 参数 (Sub-CPU TX+32)",
    "TXOP": "LMX2571 TX 本振输出功率 (Sub-CPU TX+33)",
    "RXOP": "LMX2571 RX 本振输出功率 (Sub-CPU TX+34)",
    "AGG1": "中频 IC101/102 (AK2365AM) AGC 增益 1 (6-bit)",
    "AGG2": "中频 IC101/102 (AK2365AM) AGC 增益 2 (5-bit)",
    "MSVR": "IC311 (BQ25703A) 接收 MinSystemVoltage (256 mV/LSB)",
    "MSVT": "IC311 (BQ25703A) 发射 MinSystemVoltage (256 mV/LSB)",
    "MSVD": "IC311 (BQ25703A) 待机 MinSystemVoltage (256 mV/LSB)",
    "SQL": "静噪关闭附加滞回/计数裕量",
}


def describe_item(name, config):
    if name in ("BPL", "BPM", "BPH"):
        band = "B 路 (主=DA3 BBPF1, 副=DA4 BBPF2)" if config[5] == 1 else "A 路 (主=DA1 ABPF1, 副=DA2 ABPF2)"
        pos = {"BPL": "低端", "BPM": "中心", "BPH": "高端"}[name]
        return f"接收两级 BPF {pos}调谐，{band}"
    return LABEL_NOTES[name]


def fields(rom, i):
    p, q, hz, _ = unpack_from(">4I", rom, 0x391E8 + 16 * i)
    if 62 <= i <= 78:
        assert not (p or q or hz)
        p, q, hz = unpack_from(">3I", rom, 0x39094 + 12 * (i - 62))
    yield "主", p, 1
    if q:
        yield "副", q, 1
    if 30 <= i <= 33:
        yield "采", unpack_from(">I", rom, 0x39D98 + 4 * (i - 30))[0], 1
    if hz:
        yield "频", hz, 4


def render(rom, eeprom):
    stock = rom[0x38D18 : 0x38D18 + SIZE]
    actual = eeprom[BASE : BASE + SIZE]
    assert len(stock) == len(actual) == SIZE
    names = []
    for (ptr,) in iter_unpack(">I", rom[0x2398C:0x23C78]):
        start = ptr - 0xFFE00000
        names.append(rom[start : rom.index(0, start)].decode("ascii").strip())
    groups = [g for g, limit in enumerate(rom[0x6D94:0x6DAC]) for _ in range(limit + 1)]
    assert len(groups) == len(names) == 187
    lines = [
        "# ID-52 1.27 校准字段逐项对照",
        "",
        "由 `uv run --locked python -m tools.analysis.calibration_fields` 生成。输入对应[实机转储分析](real-hardware-dump-analysis.md)中的 EEPROM 与 1.27 原厂 component1。调整项和组号从零开始。",
        "",
        "单元格依次给出 EEPROM 逻辑地址（十六进制）和数值（十进制）。箭头从 ROM 默认值指向实机，单值表示相同。频率按大端 32 位 Hz 读取，其余均为原始字节。共享地址在各项重复显示，合计只计一次。BP 项的主、副值分别控制前级 BPF1（`DA1`/`DA3`）与级间 BPF2（`DA2`/`DA4`）；`ID7`/`IP7`/`PO7` 副值为校准时供电电压采样，附加采样为 `TXI-V` 功放供电电流（约 `19.34 mA/LSB`）。",
        "",
        "条件码按 ROM 记录的 +0/+4/+5/+6 四字节列出（十进制：+0 模式 1=AM/2=AM-N/3=FM/4=FM-N/5=DV，+4 功率档 1..5，+5 接收支路 0=A/1=B/3=WFM）。预设列来自 ROM 三个频率索引，相同的三值合并为一个。表内频率是 EEPROM 单独存储的频率，详见主文 §3.3.6。",
        "",
        "| 项 | 组 | ROM 标签 | 条件码 | ROM 预设 MHz | 主值 | 副值 | 附加采样 | 表内频率 Hz | 用途与硬件通路 |",
        "| ---: | ---: | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    covered = {}
    changed = Counter()
    pointers = set()
    changed_items = 0
    for i, (name, g) in enumerate(zip(names, groups)):
        config = unpack_from(">7B", rom, 0x6DBD + 7 * i)
        codes = "/".join(str(config[j]) for j in (0, 4, 5, 6))
        freqs = [unpack_from(">I", rom, 0x39DA8 + 4 * index)[0] for index in config[1:4]]
        if len(set(freqs)) == 1:
            freqs = freqs[:1]
        mhz = "/".join(f"{f / 1e6:.3f}".rstrip("0").rstrip(".") for f in freqs)
        cells = {}
        different = False
        for key, ptr, width in fields(rom, i):
            off = ptr - CACHE
            assert 0 <= off <= SIZE - width
            before, after = (int.from_bytes(buf[off : off + width], "big") for buf in (stock, actual))
            if before != after:
                different = True
                if ptr not in pointers:
                    changed[key] += 1
            pointers.add(ptr)
            for j in range(off, off + width):
                if covered.setdefault(j, (key, off)) != (key, off):
                    raise ValueError(f"Conflicting fields at {j:#x}")
            value = str(before) if before == after else f"{before} → {after}"
            cells[key] = f"`{BASE + off:05X}` {value}"
        changed_items += different
        note = describe_item(name, config)
        lines.append(
            f"| {i} | {g} | {name} | {codes} | {mhz} | "
            + " | ".join(cells.get(k, "—") for k in "主副采频")
            + f" | {note} |"
        )
    diff = {j for j in range(SIZE) if stock[j] != actual[j]}
    if diff - covered.keys():
        raise ValueError(f"Unmapped differences: {sorted(diff - covered.keys())}")
    counts = Counter(covered[j][0] for j in diff)
    lines.extend(
        [
            "",
            f"共 {changed_items} 项有变化。去重后有 {len(pointers)} 个字段，覆盖 {len(covered)} B。其余 {SIZE - len(covered)} B 在两份输入中完全相同。",
            "",
            "| 类型 | 不同字段数 | 不同字节数 |",
            "| --- | ---: | ---: |",
        ]
    )
    for k, title in zip("主副采频", ["主值", "副值", "附加采样", "频率"]):
        lines.append(f"| {title} | {changed[k]} | {counts[k]} |")
    lines.append(f"| 合计 | {sum(changed.values())} | {len(diff)} |")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    print(
        render(Path("build/tests/fixtures/127/component1.bin").read_bytes(), Path("Dump/EEPROM.BIN").read_bytes()),
        end="",
    )
