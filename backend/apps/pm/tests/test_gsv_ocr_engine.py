"""用离线合成的中文经营截图核验 Windows OCR、词框和缺少能力时的退路。"""

import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from apps.pm.services import gsv_ocr_engine as engine


class OcrEngineTests(unittest.TestCase):
    def test_empty_and_too_large_input(self):
        for data in (b"", b"x" * (4 * 1024 * 1024 + 1)):
            with self.subTest(size=len(data)), self.assertRaises(engine.OcrImageError):
                engine.recognize_lines(data)

    @unittest.skipUnless(os.name == "nt", "需要 Windows 子进程")
    def test_timeout_releases_worker_for_following_request(self):
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("ocr", 15)):
            with self.assertRaises(engine.OcrUnavailable):
                engine.recognize_lines(b"x")
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"[]")):
            self.assertEqual(engine.recognize_lines(b"x"), [])

    def test_other_platforms_support_manual_fallback(self):
        with patch.object(os, "name", "posix"), patch.object(subprocess, "run") as process:
            with self.assertRaises(engine.OcrUnavailable):
                engine.recognize_lines(b"x")
            process.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "真实引擎联验需要 Windows 简体中文 OCR")
    def test_windows_recognizes_chinese_reading_and_returns_positions(self):
        # 用宿主绘图组件在内存绘制两列经营指标，覆盖引擎解码、中文、金额和词框。
        executable = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        drawing = """
            $ErrorActionPreference='Stop'
            Add-Type -AssemblyName System.Drawing
            $image = New-Object Drawing.Bitmap 950,230
            $g = [Drawing.Graphics]::FromImage($image)
            $g.Clear([Drawing.Color]::White)
            $font = New-Object Drawing.Font 'Microsoft YaHei',26
            $g.DrawString('累计 GSV', $font, [Drawing.Brushes]::Black, 40, 22)
            $g.DrawString('支付 GMV', $font, [Drawing.Brushes]::Black, 540, 22)
            $g.DrawString('12,345.67', $font, [Drawing.Brushes]::Black, 40, 108)
            $g.DrawString('98,765.43', $font, [Drawing.Brushes]::Black, 540, 108)
            $memory = [IO.MemoryStream]::new()
            $image.Save($memory,[Drawing.Imaging.ImageFormat]::Png)
            $memory.WriteTo([Console]::OpenStandardOutput())
        """
        image = subprocess.run([str(executable), "-NoProfile", "-NonInteractive", "-Command", drawing],
                               capture_output=True, check=True, timeout=15).stdout
        try:
            lines = engine.recognize_lines(image)
        except engine.OcrUnavailable:
            if os.environ.get("MBOSS_TEST_REQUIRE_WINDOWS_OCR") == "1":
                raise
            self.skipTest("当前宿主未提供可用的 Windows 简体中文 OCR")
        # 中文识别包会用全角逗号或中点返回数值。引擎保留原样，金额候选层负责消歧。
        output = "".join("".join(line["text"].split()) for line in lines).translate(str.maketrans("，·．", ",.."))
        for expected in ("累计", "GSV", "12,345.67"):
            self.assertIn(expected, output)
        words = [word for line in lines for word in line["words"]]
        self.assertTrue(any(word["width"] > 0 and word["x"] < 450 for word in words))
        self.assertTrue(any(word["height"] > 0 and word["x"] > 450 for word in words))
