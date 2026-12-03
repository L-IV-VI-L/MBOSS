# 接收标准输入二进制截图，将中文 OCR 的文本和词框输出为 UTF-8 JSON。
# 图片、文字仅在此短时进程中处理。退出码 2 表示图片问题，3 表示引擎不可用。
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

try {
    $resultType = [Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType=WindowsRuntime]
    $result = Wait-Result ($engine.RecognizeAsync($bitmap)) $resultType
    $wordCount = 0
    $lines = @(foreach ($line in $result.Lines) {
        $words = @(foreach ($word in $line.Words) {
            if (++$wordCount -gt 4000) { exit 2 }
            $box = $word.BoundingRect
            @{text=$word.Text; x=$box.X; y=$box.Y; width=$box.Width; height=$box.Height}
        })
        @{text=$line.Text; words=$words}
    })
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    [Console]::Write((ConvertTo-Json -InputObject $lines -Depth 5 -Compress))
} catch { exit 3 }
