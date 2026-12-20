"""ID-52 info 命令的终端表格格式。"""
import subprocess
import sys
import unicodedata
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from _id52 import dat as core


def terminal_width(text):
    return sum(0 if unicodedata.combining(char) else
               2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
               for char in text)


class InfoTableTests(unittest.TestCase):
    def test_cli_table_columns_align_by_terminal_width(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools/id52.py"), "dat", "info", str(ROOT / "52E127.dat")],
            check=True, capture_output=True, text=True,
        )
        lines = result.stdout.splitlines()
        detail_colons = [terminal_width(line[:line.index(":")]) for line in lines[:4]]
        self.assertEqual(len(set(detail_colons)), 1)
        self.assertIn("尾部剩余 : 2 字节 (trailer)", lines[-1])
        self.assertTrue(all(not line.endswith(" ") for line in lines))
        self.assertEqual(lines[4], "组件      偏移  存储字节  解码字节  Feedback  硬件               用途")
        self.assertIn("Renesas RX 主控", lines[5])
        self.assertIn("菜单、语言选择、文本与字库目录", lines[5])
        self.assertIn("外部 NOR 资源", lines[8])

    def test_table_numeric_right_edges_and_text_left_edges(self):
        headers = ("组件", "偏移", "存储字节", "解码字节", "Feedback", "硬件", "用途")
        rows = [("1", "0x5c", "12", "345", "67", "RX 主控", "菜单文字"),
                ("12", "0x1234", "1234", "5", "890", "NOR 资源", "图像资源")]
        lines = core._format_info_table(headers, rows)
        widths = [max(terminal_width(headers[i]), *(terminal_width(row[i]) for row in rows))
                  for i in range(len(headers))]
        starts = []
        cursor = 0
        for width in widths:
            starts.append(cursor)
            cursor += width + 2

        def cell_at(line, start, width):
            cells = []
            position = 0
            for char in line:
                char_width = terminal_width(char)
                if position >= start and position < start + width:
                    cells.append(char)
                position += char_width
            return "".join(cells)

        for row_index, row in enumerate(rows, start=1):
            line = lines[row_index]
            for column in range(5):
                value = row[column]
                self.assertTrue(cell_at(line, starts[column], widths[column]).endswith(value))
            for column in (5, 6):
                value = row[column]
                self.assertTrue(cell_at(line, starts[column], widths[column]).startswith(value))


if __name__ == "__main__":
    unittest.main()
