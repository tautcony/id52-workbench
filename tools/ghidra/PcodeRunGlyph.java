// 用 Ghidra 的 PCode 解释器执行固件自己的 pixel_writer(0xfff11063)。
// 目的：拿到"固件算出来的像素"，而不是按模型重画。
//
// 用法:
//   -postScript PcodeRunGlyph.java <bitmapOff> <width> <height> <stride> <top> <x> <ramp> <out.bin>
//   bitmapOff 为 component4 内偏移（字形首个像素字节）。
//
// 说明：c4 未做字节翻转，按 0x05000000 基址原样铺入；c1 已在 0xffe00000，
//       由 program 内存提供。运行时结构 {u16 x; u16 top;} 放在栈上。
import ghidra.app.script.GhidraScript;
import ghidra.app.emulator.EmulatorHelper;
import ghidra.program.model.address.Address;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;

public class PcodeRunGlyph extends GhidraScript {
    private static final long C4_BASE = 0x05000000L;
    private static final long RAM_GLOBALS = 0xFFA7C3L;   // theme 索引所在
    private static final long FB_BASE = 0x0000B8DCL;     // 帧缓冲
    private static final int FB_STRIDE = 0x280;          // 640 B = 320 px * 2B
    private static final long STACK_TOP = 0x00038000L;
    private static final long SENTINEL = 0x0000B000L;

    private static byte[] slice(byte[] src, int off, int len) {
        byte[] out = new byte[len];
        System.arraycopy(src, off, out, 0, Math.min(len, src.length - off));
        return out;
    }

    @Override
    public void run() throws Exception {
        String[] a = getScriptArgs();
        int bitmapOff = Integer.decode(a[0]);
        int width = Integer.decode(a[1]);
        int height = Integer.decode(a[2]);
        int stride = Integer.decode(a[3]);
        int top = Integer.decode(a[4]);
        int x = Integer.decode(a[5]);
        int ramp = Integer.decode(a[6]);
        String outPath = a[7];

        Path c4Path = Paths.get(System.getProperty("user.dir"), "build", "127", "component4.bin");
        byte[] c4 = Files.readAllBytes(c4Path);

        EmulatorHelper emu = new EmulatorHelper(currentProgram);
        try {
            // 字形像素：按 64 KiB 页对齐铺入，避免整块 16 MiB
            int pageBase = bitmapOff & ~0xFFFF;
            emu.writeMemory(toAddr(C4_BASE + pageBase), slice(c4, pageBase, 0x10000));

            // 运行时全局：theme 索引
            emu.writeMemory(toAddr(RAM_GLOBALS), new byte[] {0});

            long sp = STACK_TOP;
            emu.writeRegister("SP", sp);
            emu.writeRegister("R1", C4_BASE + bitmapOff);   // 位图指针
            emu.writeRegister("R2", ramp);                  // 调色板 ramp
            emu.writeRegister("R3", 1);                     // 1 = 4bpp
            emu.writeRegister("R4", sp + 0x40);             // &{x, top}
            // 结构
            emu.writeMemory(toAddr(sp + 0x40), new byte[] {
                (byte) (x & 0xff), (byte) ((x >> 8) & 0xff),
                (byte) (top & 0xff), (byte) ((top >> 8) & 0xff),
            });
            // 栈参数: width, height, stride
            emu.writeMemory(toAddr(sp), new byte[] {
                (byte) (width & 0xff), (byte) ((width >> 8) & 0xff),
                (byte) (height & 0xff), (byte) ((height >> 8) & 0xff),
                (byte) (stride & 0xff), (byte) ((stride >> 8) & 0xff),
            });
            // 返回地址
            emu.writeMemory(toAddr(sp - 4), new byte[] {
                (byte) (SENTINEL & 0xff), (byte) ((SENTINEL >> 8) & 0xff),
                (byte) ((SENTINEL >> 16) & 0xff), (byte) ((SENTINEL >> 24) & 0xff),
            });
            emu.writeRegister("SP", sp - 4);

            // 哨兵处放自旋，防止断点失效时跑飞
            emu.writeMemory(toAddr(SENTINEL), new byte[] {0x2e, (byte) 0xfe});

            emu.setBreakpoint(toAddr(SENTINEL));
            emu.writeRegister(emu.getPCRegister(), 0xFFF11063L);

            boolean ok = emu.run(monitor);
            println("run ok=" + ok + " pc=" + emu.getExecutionAddress()
                    + " err=" + emu.getLastError());

            // dump 整屏
            byte[] fb = emu.readMemory(toAddr(FB_BASE), FB_STRIDE * 280);
            Files.write(Paths.get(outPath), fb);
            int nonzero = 0;
            for (byte b : fb) if (b != 0) nonzero++;
            println("framebuffer non-zero bytes = " + nonzero);
        } finally {
            emu.dispose();
        }
    }
}
