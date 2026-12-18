# 接收标准输入二进制截图，将中文 OCR 的文本和词框输出为 UTF-8 JSON。
# 图片、文字仅在此短时进程中处理。退出码 2 表示图片问题，3 表示引擎不可用。
param([switch]$Registration)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $engineClass = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
    $langClass = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]
    $engine = $engineClass::TryCreateFromLanguage($langClass::new('zh-Hans-CN'))
    if ($null -eq $engine) { exit 3 }

    # .NET Framework 将带返回值的 WinRT 异步操作映射为 Task<T>。
    $asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    } | Select-Object -First 1
    function Wait-Result($operation, $resultType) {
        $task = $asTask.MakeGenericMethod($resultType).Invoke($null, @($operation))
        $task.GetAwaiter().GetResult()
    }
    $memory = [IO.MemoryStream]::new()
    [Console]::OpenStandardInput().CopyTo($memory)
    $memory.Position = 0
    $stream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($memory)
} catch { exit 3 }

try {
    $decoderType = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
    $bitmapType = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
    $decoder = Wait-Result ($decoderType::CreateAsync($stream)) $decoderType
    if ($decoder.PixelWidth -gt $engineClass::MaxImageDimension -or
        $decoder.PixelHeight -gt $engineClass::MaxImageDimension -or
        [long]$decoder.PixelWidth * $decoder.PixelHeight -gt 32000000) { exit 2 }
    $bitmap = Wait-Result ($decoder.GetSoftwareBitmapAsync(
        [Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8,
        [Windows.Graphics.Imaging.BitmapAlphaMode]::Premultiplied)) $bitmapType
} catch { exit 2 }

# 每次复读都换算回原图坐标，后续按标题与数字的位置配对。原始文件不改写。
function ConvertTo-OcrLines($result, $scan=0, $scale=1, $dx=0, $dy=0) {
    foreach ($line in $result.Lines) {
        $words = @(foreach ($word in $line.Words) {
            if (++$script:wordCount -gt 4000) { exit 2 }
            $box = $word.BoundingRect
            @{text=$word.Text; x=$box.X/$scale+$dx; y=$box.Y/$scale+$dy; width=$box.Width/$scale; height=$box.Height/$scale}
        })
        $row = @{text=$line.Text; words=$words}
        if ($scan) { $row.scan = $scan }
        $row
    }
}

function Read-CompassBand($heading) {
    # 以标题字宽定位首排卡片，兼容整屏和局部截图。累计、含异常交易和曲线提示框另行排除。
    $left = ($heading.words | ForEach-Object { $_.x } | Measure-Object -Minimum).Minimum
    $right = ($heading.words | ForEach-Object { $_.x + $_.width } | Measure-Object -Maximum).Maximum
    $top = ($heading.words | ForEach-Object { $_.y } | Measure-Object -Minimum).Minimum
    $span = $right - $left
    if ($span -lt 45 -or $span -gt 450) { return }
    $x = [Math]::Max(0, [int]($left - $span * 0.1))
    $y = [Math]::Max(0, [int]($top - $span * 0.08))
    $w = [Math]::Min([int]$decoder.PixelWidth - $x, [int]($span * 5.5))
    $h = [Math]::Min([int]$decoder.PixelHeight - $y, [int]($span * 0.6))
    $scale = [Math]::Min(4, [Math]::Max(1, [int](360 / $span)))
    if ($w -lt $span -or $h -lt 12 -or $w*$scale+60 -gt $engineClass::MaxImageDimension) { return }

    Add-Type -AssemblyName System.Drawing
    $memory.Position = 0
    $source = [Drawing.Bitmap]::FromStream($memory)
    try {
        $scan = 0
        # 蓝底白字的小数和千分位容易粘连。保留一次彩色标题，再用不同亮度阈值复核数字。
        foreach ($threshold in @(0, 205, 212, 220)) {
            $scan++
            $tile = [Drawing.Bitmap]::new(($w*$scale+60), ($h*$scale+60))
            $graphics = [Drawing.Graphics]::FromImage($tile)
            $attr = [Drawing.Imaging.ImageAttributes]::new()
            $buffer = [IO.MemoryStream]::new()
            $sample = $null
            try {
                $graphics.Clear([Drawing.Color]::White)
                $graphics.InterpolationMode = [Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
                if ($threshold) {
                    $matrix = [Drawing.Imaging.ColorMatrix]::new()
                    $matrix.Matrix00 = $matrix.Matrix22 = 0
                    $matrix.Matrix10 = $matrix.Matrix11 = $matrix.Matrix12 = -24
                    $matrix.Matrix40 = $matrix.Matrix41 = $matrix.Matrix42 = $threshold / 255.0 * 24 + 0.5
                    $attr.SetColorMatrix($matrix)
                }
                $target = [Drawing.Rectangle]::new(30,30,($w*$scale),($h*$scale))
                $graphics.DrawImage($source,$target,$x,$y,$w,$h,[Drawing.GraphicsUnit]::Pixel,$attr)
                $tile.Save($buffer,[Drawing.Imaging.ImageFormat]::Png)
                $buffer.Position = 0
                $inputStream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($buffer)
                $reader = Wait-Result ($decoderType::CreateAsync($inputStream)) $decoderType
                $sample = Wait-Result ($reader.GetSoftwareBitmapAsync()) $bitmapType
                $reading = Wait-Result ($engine.RecognizeAsync($sample)) $resultType
                ConvertTo-OcrLines $reading $scan $scale ($x-30/$scale) ($y-30/$scale)
            } finally {
                if ($sample) { $sample.Dispose() }
                $graphics.Dispose()
                $attr.Dispose()
                $tile.Dispose()
                $buffer.Dispose()
            }
        }
    } finally { $source.Dispose() }
}

try {
    $resultType = [Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType=WindowsRuntime]
    $result = Wait-Result ($engine.RecognizeAsync($bitmap)) $resultType
    $script:wordCount = 0
    $lines = @(ConvertTo-OcrLines $result)
    if ($Registration) {
        $headings = @($lines | Where-Object { ($_.text -replace '\s','') -eq '直播间成交金额' })
        if ($headings.Count -eq 1) {
            # 复读不可用时交给前端手工核对，不影响截图原件及其他登记功能。
            try { $lines += @(Read-CompassBand $headings[0]) } catch { }
        }
    }
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    [Console]::Write((ConvertTo-Json -InputObject $lines -Depth 5 -Compress))
} catch { exit 3 }
