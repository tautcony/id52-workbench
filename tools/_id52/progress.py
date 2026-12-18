"""命令行进度写入 stderr，重定向时只输出里程碑。"""

import sys
import time


class Progress:
    def __init__(self, enabled=False, stages=0):
        self.enabled = enabled
        self.stages = stages
        self.index = 0
        self.start = time.monotonic()
        self.last = None
        self.live = False
        self.tty = enabled and sys.stderr.isatty()

    def line(self, message):
        if self.enabled:
            sys.stdout.flush()
            if self.live:
                print(file=sys.stderr)
                self.live = False
            print(message, file=sys.stderr, flush=True)

    def stage(self, title):
        self.index += 1
        elapsed = time.monotonic() - self.start
        self.line(f"[{self.index}/{self.stages}] {title}  +{elapsed:.1f}s")

    def count(self, label, done, total):
        if not self.enabled or not total:
            return
        percent = done * 100 // total
        mark = (label, percent if self.tty else percent // 25)
        if mark == self.last:
            return
        self.last = mark
        bar = ""
        if self.tty:
            filled = percent // 5
            bar = "[" + "#" * filled + "-" * (20 - filled) + "] "
        message = f"  {label}  {bar}{percent:3d}%  {done:,}/{total:,}"
        end = "\r" if self.tty and done < total else "\n"
        print(message, end=end, file=sys.stderr, flush=True)
        self.live = end == "\r"

    def finish(self, status):
        self.line(f"{status}，总耗时 {time.monotonic() - self.start:.1f}s")
