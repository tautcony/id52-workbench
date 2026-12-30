"""Generate per-beat Chinese TTS narration WAVs and manifest.json for ID-52 intro video.

Usage:
    build/video/.venv/bin/python video/generate_tts.py
    build/video/.venv/bin/python video/generate_tts.py --voice zh-CN-YunyangNeural --rate -4%
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
from pathlib import Path

import edge_tts

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = REPO_ROOT / "build" / "video" / "tts"

# (beat_id, subtitle_text, tts_text_override_or_None)
# Keep exact visual terms in subtitle_text; normalize acronyms/model numbers only for TTS.
BEATS: list[tuple[str, str, str | None]] = [
    (
        "1a",
        "这是一台 Icom ID-52E 的简体中文界面，菜单、设置项和弹窗都跑在同一份固件里。",
        "这是一台 Icom I D 五 二 E 的简体中文界面，菜单、设置项和弹窗都跑在同一份固件里。",
    ),
    (
        "1b",
        "往后翻一页，不只能玩原生 2048，还能插卡运行文件浏览器、全机存储转储，甚至跑起 NES 模拟器。这一切，都从拆解官方固件开始。",
        "往后翻一页，不只能玩原生二零四八，还能插卡运行文件浏览器、全机存储转储，甚至跑起 N E S 模拟器。这一切，都从拆解官方固件开始。",
    ),
    (
        "2a",
        "官方升级包是个四组件容器，用自反馈异或与 LZSS 压缩。按原格式解开，也能原样逐字节装回。",
        "官方升级包是个四组件容器，用自反馈异或，以及 L Z S S 压缩。按原格式解开，也能原样逐字节装回。",
    ),
    (
        "2b",
        "里面分别装着主控、副控、DSP 和外部 Flash。要改界面、做扩展，真正要动的是主控和外部 Flash 这两块。",
        "里面分别装着主控、副控、D S P 和外部 Flash。要改界面、做扩展，真正要动的是主控和外部 Flash 这两块。",
    ),
    (
        "3a",
        "动文案之前，先要确认双字节中文怎么解出来。固件里「显示语言」只换文案指针，真正的双字节解码开关在「系统语言」那一边。",
        "动文案之前，先要确认双字节中文怎么解出来。固件里，显示语言只换文案指针，真正的双字节解码开关，在系统语言那一边。",
    ),
    (
        "3b",
        "外部 Flash 里放着九套彼此独立的日文字库，其中五套包含同一组 Shift-JIS 码位。",
        None,
    ),
    (
        "3c",
        "拿 GB2312 一比，有一半常用简体字直接缺席。原厂点阵之间没有空隙，但描述符用的是绝对指针，所以我把新字库直接追加到 Bank 1 末尾的连续空闲区。",
        "拿 G B 二三一二一比，有一半常用简体字直接缺席。原厂点阵之间没有空隙，但描述符用的是绝对指针，所以我把新字库直接追加到 Bank 一末尾的连续空闲区。",
    ),
    (
        "3d",
        "我没有只补缺的字，而是把用到的汉字全部用 Noto Sans SC 重新生成，避免日文字形和简体字混排时笔画、重心打架。",
        "我没有只补缺的字，而是把用到的汉字全部用 Noto Sans S C 重新生成，避免日文字形和简体字混排时，笔画和重心打架。",
    ),
    (
        "3e",
        "加上分离语言选项表、还原主菜单图标倒影，界面就能完整切到中文。",
        None,
    ),
    (
        "4a",
        "汉化做完，两块存储还留着不少连续空位。但如果每次新增应用都直接注入原厂固件，不只地址容易撞车，一旦哪次写错，就有整机变砖的可能。",
        None,
    ),
    (
        "4b",
        "所以我设计了一套 App Hub：把代码池、数据池、外部 NOR 资源池，以及重划后的片内 RAM 和 EEPROM 统一管起来。原厂固件只 Hook 一次，应用以插件身份注册，还能在菜单里直接查看空间占用。",
        "所以我设计了一套 App Hub：把代码池、数据池、外部 NOR 资源池，以及重新划分的片内内存和 E E P R O M 统一管起来。原厂固件只 Hook 一次，应用以插件身份注册，还能在菜单里直接查看空间占用。",
    ),
    (
        "4c",
        "内置应用里，2048 代码只有一点六 K，双主题图集全放在外部 NOR 里；而 sd_loader 则把可扩展边界进一步搬到了 microSD 卡上。",
        "内置应用里，二零四八代码只有一点六 K，双主题图集全放在外部 NOR 里；而 S D loader 则把可扩展边界进一步搬到了 micro S D 卡上。",
    ),
    (
        "5a",
        "刷一次 sd_loader，后续新增应用都不用再刷机，也不占 Flash。它划出 32 K 独立 SRAM 执行区，和草稿区物理隔离；加载前校验魔数、能力掩码和 CRC，宿主接口支持按位平滑扩展，目前已扩到 40 槽，配合四个生命周期回调托管运行。",
        "刷一次 S D loader，后续新增应用都不用再刷机，也不占 Flash。它划出三十二 K 独立 S RAM 执行区，和草稿区物理隔离；加载前校验魔数、能力掩码和 C R C，宿主接口支持按位平滑扩展，目前已扩到四十槽，配合四个生命周期回调托管运行。",
    ),
    (
        "5b",
        "这些应用都由本仓库提供。除了用来验证加载流程的 HELLO.APP，还有文件浏览器 SD_FILES.APP。它用 6×12 紧凑字体一屏显示 14 行，支持长文件名、本地时间戳和卡容量读取，能用十六进制或文本双模式翻页看文件，也支持确认删除。",
        "这些应用都由本仓库提供。除了用来验证加载流程的 Hello 点 app，还有文件浏览器 S D files 点 app。它用六乘十二紧凑字体一屏显示十四行，支持长文件名、本地 时间戳和卡容量读取，能用十六进制或文本双模式翻页看文件，也支持确认删除。",
    ),
    (
        "5c",
        "另一个应用是底层硬件工具 SD_DUMP.APP，可以自由勾选导出主控 Flash、外部 NOR、EEPROM、SPI Flash 等 10 项非易失存储，还能加上三块 RAM，总计近 40 兆镜像；遇超时自动记日志跳过，中途退出也会通过 on_exit 回收句柄和外设。",
        "另一个应用是底层硬件工具 S D dump 点 app，可以自由勾选导出主控 Flash、外部 NOR、E E P R O M、S P I Flash 等十项非易失存储，还能加上三块内存，总计近四十兆镜像；遇超时自动记日志跳过，中途退出也会通过 on exit 回收句柄和外设。",
    ),
    (
        "5d",
        "用这套架构还能做一个 NES 模拟器。看，马里奥已经在这台对讲机上跑起来了。",
        "用这套架构还能做一个 N E S 模拟器。看，马里奥已经在这台对讲机上跑起来了。",
    ),
    (
        "6a",
        "为了省去反复刷写实机的麻烦，也避免把机器刷成砖，我做了一套硬件级虚拟机。从刷写固件、开机到操作菜单，整个流程都能在虚拟机里测试。",
        None,
    ),
    (
        "6b",
        "它还原生暴露了 MCP 接口，和浏览器共用同一个虚拟机时钟，AI 可以直接读屏、按键、查内存来做回归测试。",
        "它还原生暴露了 M C P 接口，和浏览器共用同一个虚拟机时钟，A I 可以直接读屏、按键、查内存来做回归测试。",
    ),
    (
        "6c",
        "把机型配置抽出来之后，这套虚拟机也不止跑 ID-52——彩屏的 ID-52 PLUS 和单色屏的 ID-50，现在都已经点亮了。不过，这两款机型的固件都有签名校验，暂时还无法适配汉化和扩展功能。",
        "把机型配置抽出来之后，这套虚拟机也不止跑 I D 五 二。彩屏的 I D 五 二 Plus 和单色屏的 I D 五 零，现在都已经点亮了。不过，这两款机型的固件都有签名校验，暂时还无法适配汉化和扩展功能。",
    ),
    (
        "6d",
        "项目代码已开源在 GitHub，地址就在画面上，欢迎大家一起折腾。",
        "项目代码已开源在 GitHub，地址就在画面上，欢迎大家一起折腾。",
    ),
]


def ffprobe_duration(path: Path) -> float:
    out = subprocess.check_output(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        text=True,
    ).strip()
    return float(out)


def normalize_to_wav(src_mp3: Path, dst_wav: Path) -> float:
    # Trim leading/trailing silence, normalize loudness to -16 LUFS, 48 kHz mono PCM
    af = (
        "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.05,"
        "areverse,silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.08,areverse,"
        "loudnorm=I=-16:TP=-1.5:LRA=11"
    )
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-i", str(src_mp3),
            "-af", af,
            "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le",
            str(dst_wav),
        ],
        check=True,
    )
    return ffprobe_duration(dst_wav)


async def synth_all(voice: str, rate: str, force: bool = False) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, dict] = {}
    manifest_path = OUT_DIR / "manifest.json"
    previous = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    same_voice = previous.get("voice") == voice and previous.get("rate") == rate
    total = 0.0
    for beat_id, subtitle, tts_override in BEATS:
        spoken = tts_override or subtitle
        mp3_path = OUT_DIR / f"{beat_id}.mp3"
        wav_path = OUT_DIR / f"{beat_id}.wav"
        cached = previous.get("beats", {}).get(beat_id, {})
        if not force and same_voice and cached.get("spoken") == spoken and wav_path.exists():
            dur = ffprobe_duration(wav_path)
            print(f"  [{beat_id}] {dur:5.2f}s (cached)  {subtitle}", flush=True)
        else:
            for attempt in range(1, 5):
                try:
                    comm = edge_tts.Communicate(spoken, voice=voice, rate=rate)
                    await comm.save(str(mp3_path))
                    break
                except Exception as exc:
                    if attempt == 4:
                        raise
                    print(f"  [{beat_id}] retry {attempt} after {type(exc).__name__}", flush=True)
                    await asyncio.sleep(1.5 * attempt)
            dur = normalize_to_wav(mp3_path, wav_path)
            mp3_path.unlink(missing_ok=True)
            print(f"  [{beat_id}] {dur:5.2f}s  {subtitle}", flush=True)
        total += dur
        manifest[beat_id] = {
            "id": beat_id,
            "subtitle": subtitle,
            "spoken": spoken,
            "audio": str(wav_path.relative_to(REPO_ROOT)),
            "duration": round(dur, 3),
        }
        await asyncio.sleep(0.35)

    (OUT_DIR / "manifest.json").write_text(
        json.dumps({"voice": voice, "rate": rate, "total_speech": round(total, 3), "beats": manifest}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"\nDone! {len(BEATS)} beats generated, total speech = {total:.2f}s -> {OUT_DIR / 'manifest.json'}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--voice", default="zh-CN-YunxiNeural")
    parser.add_argument("--rate", default="+0%")
    parser.add_argument("--force", action="store_true", help="Re-synthesize existing cached WAV files")
    args = parser.parse_args()
    asyncio.run(synth_all(args.voice, args.rate, force=args.force))


if __name__ == "__main__":
    main()
